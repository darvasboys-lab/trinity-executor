"""Durable order lifecycle and Dhan v2 contract; operator-reviewed CNC release."""
from datetime import time, timedelta
from concurrent.futures import ThreadPoolExecutor, wait
from decimal import Decimal
from threading import Event
import os
import fcntl
from hashlib import sha256
import json

from .tickets import (TicketJournal, TicketConflict, paise, ticket_version, prepare_tickets,
                      TRINITY_PRICE_SOURCES, TRINITY_REFERENCE_MAX_AGE_SECONDS)
from .instruments import validate_tick_price

OPEN = ('CLAIMED', 'UNKNOWN', 'ACK', 'PARTIAL', 'CANCEL_PENDING')
FINAL = ('FILLED', 'CANCELLED', 'EXPIRED', 'REJECTED')


def phase10_authorization(store):
    """Per-account operator authorization evidence; Phase 09 is hard locked.

    The file is never created by this release and cannot enable transmission.
    A later reviewed Phase 10 release must bind approval to its exact release.
    """
    from .account_store import _check_file
    from .dhan import credentials,account_route
    path=store.db.parent/'phase10.authorization.local.json'
    evidence='ABSENT'
    if path.exists() or path.is_symlink():
        evidence='INVALID'
        try:
            _check_file(path)
            if path.stat().st_size>4096:raise ValueError('Invalid authorization')
            data=json.loads(path.read_text())
            cfg=credentials(store);route=account_route(store);route.check_identity(cfg)
            if (set(data)=={'phase','user','client_id','release_sha','approved'}
                    and data['phase']==10 and data['user']==store.db.parent.name
                    and data['client_id']==cfg['client_id'] and data['approved'] is True
                    and isinstance(data['release_sha'],str) and len(data['release_sha']) in (40,64)
                    and all(c in '0123456789abcdef' for c in data['release_sha'])):
                evidence='PRESENT_UNREVIEWED'
        except Exception:
            pass  # no secrets or operator paths in status
    result=cnc_authorization(store)
    if result['authorization_evidence']!='ABSENT':return result
    return {'enabled':False,'phase':9,'authorization_evidence':evidence,'reason':'PHASE_09_HARD_LOCK'}


# Operator-reviewed deployment identity, supplied consistently to the WebUI
# and scheduler processes by systemd. An unset or malformed value fails closed.
# It is not account authorization: the private marker and explicit LIVE choice
# still bind each user's account, route, product and execution mode.
def configured_cnc_release():
    value = os.environ.get('TRINITY_EXECUTOR_CNC_RELEASE', '')
    if len(value) in (40, 64) and all(c in '0123456789abcdef' for c in value):
        return value
    return None


LIVE_CNC_RELEASE = configured_cnc_release()
LIVE_MTF_RELEASE = None  # no live MTF adapter in this release


def route_fingerprint(store):
    from .dhan import account_route, credentials, routed
    cfg=credentials(store);route=account_route(store);route.check_identity(cfg)
    routed(store,cfg,None)  # validate private proxy authentication, never hash secrets
    body=[route.user,route.client_id,route.mode,route.expected_ip,route.local_address,route.proxy]
    return sha256(json.dumps(body,separators=(',',':')).encode()).hexdigest()


def cnc_authorization(store, *, fixture_release=None):
    """Account/route/release-bound marker. Fixture approval is never live approval."""
    from .account_store import _check_file
    from .dhan import credentials
    root=store.db.parent.parent.parent
    path=store.db.parent/'LIVE_CNC_APPROVED.local.json'
    evidence='ABSENT';enabled=False;available=False
    if path.exists() or path.is_symlink():
        evidence='INVALID'
        try:
            _check_file(path)
            if path.stat().st_size>4096:raise ValueError('Invalid authorization')
            data=json.loads(path.read_text());cfg=credentials(store)
            required={'phase','user','client_id','route_sha256','release_sha','approved'}
            # Legacy single-mode markers retain their exact meaning. A reviewed
            # list can explicitly authorize both modes without replacing the marker.
            if set(data) not in (required,required|{'mode'},required|{'modes'}):
                raise ValueError('Invalid authorization')
            allowed_modes=data.get('modes',[data.get('mode','Manual Approval')])
            if (not isinstance(allowed_modes,list) or not allowed_modes or
                any(mode not in ('Manual Approval','Automatic') for mode in allowed_modes) or
                len(set(allowed_modes))!=len(allowed_modes) or
                data['phase']!=10 or data['user']!=store.db.parent.name or data['client_id']!=cfg['client_id'] or
                data['route_sha256']!=route_fingerprint(store) or data['approved'] is not True or
                not isinstance(data['release_sha'],str) or len(data['release_sha']) not in (40,64) or
                any(c not in '0123456789abcdef' for c in data['release_sha'])):raise ValueError('Invalid authorization')
            evidence='PRESENT_UNREVIEWED'
            rehearsal=(root/'DRY_RUN').exists() or root.parent.name=='rehearsal'
            if fixture_release is not None:
                marker=root/'DRY_RUN';_check_file(marker)
                enabled=(root.parent.name=='rehearsal' and marker.read_text()=='trinity-isolated-verification-v1\n' and data['release_sha']==fixture_release)
            else:
                available=bool(not rehearsal and LIVE_CNC_RELEASE and store.product_mode()=='CNC'
                               and store.settings()['mode'] in allowed_modes
                               and data['release_sha']==LIVE_CNC_RELEASE)
                enabled=available and store.selected_live_release()==LIVE_CNC_RELEASE
                if available:evidence='APPROVED' if enabled else 'REVIEWED_TEST_MODE'
            if enabled and fixture_release is not None:evidence='FIXTURE_APPROVED'
        except Exception:
            available=enabled=False
    return {'enabled':enabled,'available':available,'phase':10 if enabled else 9,'authorization_evidence':evidence,
            'reason':'FIXTURE_ONLY' if enabled and fixture_release else 'APPROVED' if enabled else 'TEST_MODE' if available else 'PHASE_09_HARD_LOCK'}


def cleanup_authorized(store):
    """Future live-capable release only: clean up route-bound open CNC orders."""
    root=store.db.parent.parent.parent
    if not LIVE_CNC_RELEASE or (root/'DRY_RUN').exists() or root.parent.name=='rehearsal':
        return False
    try:
        from .dhan import credentials
        cid=credentials(store)['client_id'];fingerprint=route_fingerprint(store)
        return any(r['client_id']==cid and r['product']=='CNC' and r['state'] in OPEN
                   and r['route_sha256']==fingerprint for r in ExecutionJournal(store).orders())
    except Exception:return False


def mtf_authorization(store, *, fixture_release=None):
    """Separate per-account route-bound authorization; offline fixture only."""
    if store.product_mode()!='MTF' or not fixture_release:
        return {'enabled':False,'reason':'PHASE_11_HARD_LOCK'}
    from .account_store import _check_file
    from .dhan import credentials
    root=store.db.parent.parent.parent
    try:
        path=store.db.parent/'LIVE_MTF_APPROVED.local.json'
        marker=root/'DRY_RUN'
        _check_file(marker);_check_file(path)
        if path.stat().st_size>4096:raise ValueError('Invalid authorization')
        data=json.loads(path.read_text())
        cfg=credentials(store)
        valid=(root.parent.name=='rehearsal' and marker.read_text()=='trinity-isolated-verification-v1\n'
            and set(data)=={'phase','user','client_id','route_sha256','release_sha','approved'}
            and data['phase']==11 and data['user']==store.db.parent.name and data['client_id']==cfg['client_id']
            and data['route_sha256']==route_fingerprint(store) and data['release_sha']==fixture_release
            and data['approved'] is True)
        return {'enabled':bool(valid),'reason':'FIXTURE_ONLY' if valid else 'PHASE_11_HARD_LOCK'}
    except Exception:
        return {'enabled':False,'reason':'PHASE_11_HARD_LOCK'}


def mtf_payload(store,ticket,correlation,client_id,tick,*,transport=None,fixture_release=None):
    """Pure offline wire-format exercise; never transmits an order."""
    import httpx
    from .dhan import credentials
    if not isinstance(transport,httpx.MockTransport) or not mtf_authorization(store,fixture_release=fixture_release)['enabled']:
        raise PermissionError('PHASE_11_HARD_LOCK')
    if ticket.get('product')!='MTF' or ticket.get('user')!=store.db.parent.name or client_id!=credentials(store)['client_id']:
        raise ValueError('Foreign or invalid MTF ticket')
    return {**payload(dict(ticket,product='CNC'),correlation,client_id,tick),'productType':'MTF'}


def payload(ticket, correlation, client_id, tick):
    if ticket['product'] != 'CNC' or ticket['side'] not in ('BUY','SELL'):
        raise ValueError('CNC only')
    q=ticket['quantity']
    if type(q) is not int or q<=0 or not client_id:
        raise ValueError('Invalid order terms')
    kind='LIMIT' if ticket['side']=='BUY' else 'MARKET'
    if ticket.get('order_type',kind)!=kind:raise ValueError('Unexpected order type')
    price=validate_tick_price(ticket['limit_price'],tick) if kind=='LIMIT' else 0
    return dict(dhanClientId=client_id,correlationId=correlation,transactionType=ticket['side'],
                exchangeSegment='NSE_EQ',productType='CNC',orderType=kind,validity='DAY',
                securityId=str(ticket['security_id']),quantity=q,price=price,afterMarketOrder=False)


class ExecutionJournal(TicketJournal):
    def __init__(self, store):
        super().__init__(store)
        with store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS broker_orders (
                user TEXT NOT NULL, version TEXT PRIMARY KEY, correlation TEXT NOT NULL UNIQUE,
                client_id TEXT NOT NULL, order_id TEXT, filled INTEGER NOT NULL DEFAULT 0,
                cancel_state TEXT NOT NULL DEFAULT 'NONE', alert_sent INTEGER NOT NULL DEFAULT 0,
                alert_error INTEGER NOT NULL DEFAULT 0, reason TEXT,
                UNIQUE(user,order_id))''')
            columns={r[1] for r in db.execute('PRAGMA table_info(broker_orders)')}
            for name in ('alert_body','submitted_at','route_sha256'):
                if name not in columns:db.execute('ALTER TABLE broker_orders ADD COLUMN '+name+' TEXT')
            db.execute('''CREATE TABLE IF NOT EXISTS fills (
                user TEXT NOT NULL, trade_ref TEXT NOT NULL, version TEXT NOT NULL,
                quantity INTEGER NOT NULL, price_paise INTEGER NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY(user,trade_ref))''')
            # Repair old terminal zero-fill BUY reservations, without touching
            # unresolved orders or any accounted/unaccounted partial fill.
            db.execute("""UPDATE order_intents SET reserved_paise=0
                WHERE user=? AND side='BUY' AND state IN ('CANCELLED','EXPIRED')
                AND EXISTS(SELECT 1 FROM broker_orders b WHERE b.user=order_intents.user
                    AND b.version=order_intents.version AND b.filled=0)
                AND NOT EXISTS(SELECT 1 FROM fills f WHERE f.user=order_intents.user
                    AND f.version=order_intents.version)""",(self.user,))

    def claim(self, version, fresh, now, *, client_id, tick, eligible_cash, sellable, reprice=False, fee_reserve=None, deadline=None, clock=None, route_sha256=None):
        """Trusted fresh ticket + eligibility from Phase 05/07; never browser input.

        eligible_cash is the current eligible CNC cash BEFORE journal commitments.
        fresh is an exact ticket recomputed from current verified signals and quotes.
        No network call is performed inside this transaction.
        """
        now=self._clock(now)
        if self.store.product_mode()!='CNC':raise TicketConflict('MTF offline preview only')
        if not time(15,20)<=now.time()<time(15,25):
            raise TicketConflict('Outside submission window')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            mode,generation=self._settings(db)
            row=db.execute('SELECT body,state,settings_generation,reserved_paise FROM order_intents WHERE user=? AND session_date=? AND version=?',
                           (self.user,now.date().isoformat(),version)).fetchone()
            if not row or mode=='Paused' or row[2]!=generation:
                raise TicketConflict('Expired or paused ticket')
            body,state,_,cost=row; ticket=json.loads(body)
            if state not in ('PREVIEW','APPROVED') or (mode=='Manual Approval' and state!='APPROVED'):
                raise TicketConflict('Not approved or already claimed')
            if mode not in ('Manual Approval','Automatic') or ticket['mode']!=mode:
                raise TicketConflict('Mode changed')
            changed=fresh.get('ledger_revision')!=ticket['ledger_revision'] or ticket_version(fresh)!=ticket['terms_version']
            if changed:
                if not reprice:
                    raise TicketConflict('Material terms changed; refresh approval')
                fixed=('user','strategy','signal_date','trade_date','symbol','sector','security_id','side','product','order_type','mode')
                if any(fresh.get(k)!=ticket.get(k) for k in fixed):
                    raise TicketConflict('Material identity changed; refresh approval')
                original=dict(ticket)
                ticket=dict(fresh)
                ticket.pop('version',None)
                if mode=='Manual Approval':
                    if ticket['side']=='BUY' and abs(Decimal(ticket['limit_price'])/Decimal(original['limit_price'])-1)>Decimal('0.02'):
                        raise TicketConflict('Price moved more than 2%; refresh approval')
                    q=min(ticket['quantity'],original['quantity'])
                    if fee_reserve is None:
                        raise TicketConflict('Fee evidence unavailable')
                    price=paise(ticket['limit_price'] if ticket['side']=='BUY' else ticket['reference_cmp'])
                    if ticket['side']=='BUY':
                        from .tickets import affordable
                        q=min(q,affordable(cost,price,lambda n:fee_reserve('BUY',ticket['security_id'],n,price)))
                    if q<=0:
                        raise TicketConflict('Approved spending cap insufficient')
                    ticket['quantity']=q
                    ticket['fee_reserve_paise']=fee_reserve(ticket['side'],ticket['security_id'],q,price)
                ticket['terms_version']=ticket_version(ticket)
                ticket['approved_terms']=original if mode=='Manual Approval' else None
                cost=ticket['quantity']*paise(ticket['limit_price'])+ticket['fee_reserve_paise'] if ticket['side']=='BUY' else 0
                if mode=='Manual Approval' and ticket['side']=='BUY' and cost>row[3]:
                    raise TicketConflict('Approved spending cap exceeded')
                db.execute('UPDATE order_intents SET body=?,reserved_paise=? WHERE user=? AND version=?',
                           (json.dumps(ticket,sort_keys=True),cost,self.user,version))
            if db.execute("SELECT 1 FROM order_intents WHERE user=? AND symbol=? AND (state IN ('CLAIMED','UNKNOWN','ACK','PARTIAL','CANCEL_PENDING') OR (side='BUY' AND state IN ('FILLED','CANCELLED','EXPIRED') AND reserved_paise>0))",(self.user,ticket['symbol'])).fetchone():
                raise TicketConflict('Outstanding order for symbol')
            if ticket['side']=='SELL':
                if type(sellable) is not int or sellable<ticket['quantity']:
                    raise TicketConflict('Verified sellable ownership changed')
            else:
                committed=db.execute("SELECT COALESCE(SUM(reserved_paise),0) FROM order_intents WHERE user=? AND state IN ('CLAIMED','UNKNOWN','ACK','PARTIAL','CANCEL_PENDING','FILLED','CANCELLED','EXPIRED')",(self.user,)).fetchone()[0]
                if type(eligible_cash) is not int or committed+cost>eligible_cash:
                    raise TicketConflict('Eligible cash insufficient')
            if clock is not None:
                at=self._clock(clock())
                if at.date()!=now.date() or not time(15,20)<=at.time()<time(15,25) or (deadline is not None and at>deadline):
                    raise TicketConflict('Quote fetch or submission window expired before claim')
            correlation='tm'+sha256(f"{self.user}:{ticket['trade_date']}:{ticket['side']}:{ticket['symbol']}".encode()).hexdigest()[:28]
            request=payload(ticket,correlation,client_id,tick)
            db.execute('INSERT INTO broker_orders(user,version,correlation,client_id,route_sha256) VALUES (?,?,?,?,?)',(self.user,version,correlation,client_id,route_sha256))
            db.execute("UPDATE order_intents SET state='CLAIMED' WHERE user=? AND version=?",(self.user,version))
            return request

    def orders(self):
        with self.store._connection() as db:
            rows=db.execute('''SELECT i.version,i.body,i.state,b.correlation,b.client_id,b.order_id,b.filled,b.cancel_state,b.alert_sent,b.alert_error,b.reason,b.alert_body,b.submitted_at,b.route_sha256
                FROM order_intents i JOIN broker_orders b ON i.version=b.version WHERE i.user=? AND b.user=?''',(self.user,self.user)).fetchall()
        return [{**json.loads(body),'version':v,'state':s,'correlation':c,'client_id':cid,'order_id':oid,
                 'filled':n,'cancel_state':cs,'alert_sent':bool(a),'alert_error':bool(e),'reason':r,'alert_body':json.loads(ab) if ab else None,'submitted_at':sent,'route_sha256':route_hash}
                for v,body,s,c,cid,oid,n,cs,a,e,r,ab,sent,route_hash in rows]

    def acknowledge(self, version, order_id):
        if not isinstance(order_id,str) or not order_id:
            raise ValueError('Invalid acknowledgement')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT order_id FROM broker_orders WHERE user=? AND version=?',(self.user,version)).fetchone()
            if not row or row[0] not in (None,order_id):
                raise ValueError('Conflicting acknowledgement')
            db.execute('UPDATE broker_orders SET order_id=? WHERE user=? AND version=?',(order_id,self.user,version))
            db.execute("UPDATE order_intents SET state='ACK' WHERE user=? AND version=? AND state IN ('CLAIMED','UNKNOWN')",(self.user,version))

    def preflight(self,version,now):
        now=self._clock(now)
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            mode,generation=self._settings(db)
            row=db.execute('SELECT body,state,settings_generation,session_date FROM order_intents WHERE user=? AND version=?',(self.user,version)).fetchone()
            if not row or row[1]!='CLAIMED':return False
            valid=(mode!='Paused' and json.loads(row[0])['mode']==mode and row[2]==generation and row[3]==now.date().isoformat() and time(15,20)<=now.time()<time(15,25))
            if not valid:
                db.execute("UPDATE order_intents SET state='NOT_SENT',reserved_paise=0 WHERE version=? AND user=?",(version,self.user))
                db.execute("UPDATE broker_orders SET reason='Settings or window changed before send',cancel_state='NOT_NEEDED' WHERE version=? AND user=?",(version,self.user))
            return valid

    def note(self, version, reason):
        with self.store._connection() as db:
            db.execute('UPDATE broker_orders SET reason=? WHERE user=? AND version=?',(reason,self.user,version))

    def reject(self, version):
        # Only the adapter's definitive rejection evidence can take this path.
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE order_intents SET state='REJECTED',reserved_paise=0 WHERE user=? AND version=? AND state='CLAIMED'",(self.user,version))
            db.execute("UPDATE broker_orders SET reason='Definite broker rejection',cancel_state='NOT_NEEDED' WHERE user=? AND version=?",(self.user,version))

    def unknown(self, version):
        with self.store._connection() as db:
            db.execute("UPDATE order_intents SET state='UNKNOWN' WHERE user=? AND version=? AND state='CLAIMED'",(self.user,version))

    def reconcile(self, version, report):
        """Complete account-bound normalized order/trade observation; absence is inconclusive."""
        if report is None:
            self.unknown(version); self.note(version,'Order not found; prior state retained'); return
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('''SELECT i.body,i.state,b.correlation,b.client_id,b.order_id,b.filled,b.cancel_state
                FROM order_intents i JOIN broker_orders b ON i.version=b.version WHERE i.user=? AND b.user=? AND i.version=?''',
                (self.user,self.user,version)).fetchone()
            if row is None: raise ValueError('Unknown order')
            raw,state,corr,cid,oid,oldfilled,cancel=row; t=json.loads(raw)
            expected=dict(client_id=cid,correlation=corr,security_id=t['security_id'],side=t['side'],quantity=t['quantity'])
            if any(report.get(k)!=v for k,v in expected.items()) or not report.get('order_id') or oid not in (None,report['order_id']):
                raise ValueError('Broker identity or order mismatch')
            status=report['status']; filled=report['filled']; trades=report['trades']
            if status not in ('OPEN','UNKNOWN',*FINAL) or type(filled) is not int or not oldfilled<=filled<=t['quantity'] or not isinstance(trades,list):
                raise ValueError('Inconsistent broker observation')
            if state in FINAL and status!=state:
                raise ValueError('Terminal status cannot regress')
            if (status!='UNKNOWN' and (status=='FILLED')!=(filled==t['quantity'])) or (status=='REJECTED' and filled):
                raise ValueError('Inconsistent terminal quantity')
            seen=set(); total=0
            for trade in trades:
                ref,q,p=trade['ref'],trade['quantity'],trade['price_paise']
                if not isinstance(ref,str) or not ref or ref in seen or type(q) is not int or q<=0 or type(p) is not int or p<=0:
                    raise ValueError('Invalid trade evidence')
                if (t['side']=='BUY' and p>paise(t['limit_price'])) or (t['side']=='SELL' and t.get('order_type','LIMIT')=='LIMIT' and p<paise(t['limit_price'])):
                    raise ValueError('Trade outside limit')
                seen.add(ref);total+=q
                body=json.dumps(trade,sort_keys=True,allow_nan=False)
                prior=db.execute('SELECT version,body FROM fills WHERE user=? AND trade_ref=?',(self.user,ref)).fetchone()
                if prior and prior!=(version,body):raise ValueError('Conflicting execution reference')
                db.execute('INSERT OR IGNORE INTO fills VALUES (?,?,?,?,?,?)',(self.user,ref,version,q,p,body))
            if total!=filled or db.execute('SELECT COALESCE(SUM(quantity),0) FROM fills WHERE user=? AND version=?',(self.user,version)).fetchone()[0]!=filled:
                raise ValueError('Incomplete trade evidence')
            new=status if status in FINAL else ('CANCEL_PENDING' if cancel!='NONE' else ('UNKNOWN' if status=='UNKNOWN' else ('PARTIAL' if filled else 'ACK')))
            cs='CONFIRMED' if status=='CANCELLED' else ('EXPIRED' if status=='EXPIRED' else ('NOT_NEEDED' if status in ('FILLED','REJECTED') else cancel))
            db.execute('UPDATE broker_orders SET order_id=?,filled=?,cancel_state=?,reason=? WHERE user=? AND version=?',(report['order_id'],filled,cs,'Unrecognized broker order status' if status=='UNKNOWN' else None,self.user,version))
            reserve=0 if new=='REJECTED' or (new in ('CANCELLED','EXPIRED') and not filled) or t['side']=='SELL' else filled*paise(t['limit_price'])+t['fee_reserve_paise'] if new in ('CANCELLED','EXPIRED') else None
            db.execute('UPDATE order_intents SET state=?,reserved_paise=COALESCE(?,reserved_paise) WHERE user=? AND version=?',(new,reserve,self.user,version))

    def cancel_claim(self, version, *, recovered=False):
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            changed=db.execute("UPDATE broker_orders SET cancel_state='REQUESTED' WHERE user=? AND version=? AND order_id IS NOT NULL AND (cancel_state='NONE' OR (? AND cancel_state IN ('REQUESTED'))) AND EXISTS(SELECT 1 FROM order_intents WHERE version=? AND user=? AND state IN ('ACK','PARTIAL','UNKNOWN','CLAIMED','CANCEL_PENDING'))",(self.user,version,int(recovered),version,self.user)).rowcount
            if changed:db.execute("UPDATE order_intents SET state='CANCEL_PENDING' WHERE version=? AND user=?",(version,self.user))
            return bool(changed)

    def cancel_result(self,version,result):
        if result not in ('ACKNOWLEDGED','UNKNOWN','REJECTED'):raise ValueError('Invalid cancellation result')
        with self.store._connection() as db:
            db.execute("UPDATE broker_orders SET cancel_state=? WHERE user=? AND version=? AND cancel_state='REQUESTED'",(result,self.user,version))

    def remember_alert(self,version,event):
        with self.store._connection() as db:
            db.execute('UPDATE broker_orders SET alert_body=COALESCE(alert_body,?) WHERE user=? AND version=?',
                       (json.dumps(event,sort_keys=True),self.user,version))

    def alert_result(self,version,success):
        with self.store._connection() as db:
            db.execute('UPDATE broker_orders SET alert_sent=MAX(alert_sent,?),alert_error=? WHERE user=? AND version=?',(int(success),int(not success),self.user,version))


class DefiniteRejection(Exception):
    """Adapter reports an explicit rejection, not a transport error or timeout."""


class OfflineExecutor:
    """Injected fake-broker lifecycle for development; never wired to HTTP or jobs.

    Broker contract: client_id, place(payload)->order ID, lookup(correlation)->
    normalized complete report or None, cancel(order_id)->bool acknowledgement.
    The fake transport must be explicitly injected. No live Dhan mutation adapter.
    """
    def __init__(self,journal,broker,notify,clock,*,on_reapproval=None):
        if broker.user != journal.user:
            raise ValueError('Foreign account broker')
        self.journal=journal;self.broker=broker;self.notify=notify;self.clock=clock;self.on_reapproval=on_reapproval

    def submit(self,version,fresh,*,tick,eligible_cash=None,sellable=None,deadline=None,reprice=False,fee_reserve=None):
        j=self.journal
        request=j.claim(version,fresh,self.clock(),client_id=self.broker.client_id,tick=tick,eligible_cash=eligible_cash,sellable=sellable,reprice=reprice,fee_reserve=fee_reserve,deadline=deadline,clock=self.clock,route_sha256=getattr(self.broker,'route_fingerprint',None))
        # A crash after claim is ambiguous; reconcile only, never re-place.
        if not j.preflight(version,self.clock()):return
        at=j._clock(self.clock())
        if not time(15,20)<=at.time()<time(15,25) or at.date().isoformat()!=fresh['trade_date'] or (deadline is not None and at>deadline):
            # No transmission has occurred. Preserve intent, explicitly NOT_SENT.
            with j.store._connection() as db:
                db.execute("UPDATE order_intents SET state='NOT_SENT',reserved_paise=0 WHERE user=? AND version=? AND state='CLAIMED'",(j.user,version))
                db.execute("UPDATE broker_orders SET reason='Quote fetch expired before send',cancel_state='NOT_NEEDED' WHERE user=? AND version=?",(j.user,version))
            return
        try:
            oid=self.broker.place(request);j.acknowledge(version,oid)
        except DefiniteRejection:j.reject(version)
        except Exception:j.unknown(version);j.note(version,'Submission acceptance uncertain')
        # Persist the actual attempt time after network I/O, never introduce an
        # additional database wait between the final freshness check and send.
        with j.store._connection() as db:
            db.execute('UPDATE broker_orders SET submitted_at=? WHERE user=? AND version=?',(at.isoformat(),j.user,version))

    def poll(self):
        j=self.journal
        for row in j.orders():
            if row['client_id']!=self.broker.client_id or row['state'] not in OPEN:continue
            try:j.reconcile(row['version'],self.broker.lookup(row['correlation']))
            except Exception:j.note(row['version'],'Broker observation unavailable or inconsistent')

    def cutoff(self):
        # Per-account cutoff serialization only. A dead process releases flock;
        # no HTTP call under SQLite transaction and no global account governor.
        j=self.journal
        fd=os.open(j.store.db.parent/'cutoff.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return
            self._cutoff()
        finally:os.close(fd)

    def _cutoff(self):
        j=self.journal;now=j._clock(self.clock())
        def due(row):
            return row['client_id']==self.broker.client_id and (row['trade_date']<now.date().isoformat() or (row['trade_date']==now.date().isoformat() and now.time()>=time(15,25)))
        # Brief opportunistic refresh in parallel. Slow lookup cannot hold the
        # alert or cancellation hostage. All transport calls must be bounded.
        initial=[r for r in j.orders() if due(r) and r['state'] in OPEN]
        def refresh(row):
            try:
                report=self.broker.lookup(row['correlation'])
                j.reconcile(row['version'],report)
                return bool(report and report['status']=='OPEN')
            except Exception:return False
        pool=ThreadPoolExecutor(max_workers=max(1,len(initial)))
        reads={r['version']:pool.submit(refresh,r) for r in initial}
        wait(reads.values(),timeout=0.15)
        tasks=[]
        def alert(row,started):
            prior=row['alert_body']
            event=prior or dict(user=j.user,symbol=row['symbol'],order_ref=row['order_id'] or row['correlation'],filled=row['filled'],remaining=row['quantity']-row['filled'],timestamp=now.isoformat(),cancel_state='NOT_REQUESTED' if row['cancel_state']=='NONE' else row['cancel_state'],status=row['state'],warning='Last confirmed fills; do not overlap while cancellation unconfirmed.')
            j.remember_alert(row['version'],event)
            if prior and (row['filled']!=prior['filled'] or row['state']!=prior['status'] or row['cancel_state']!=prior['cancel_state']):
                event={**event,'latest_filled':row['filled'],'latest_status':row['state'],'latest_cancel_state':row['cancel_state']}
            started.set()
            try:self.notify(j.user,event);j.alert_result(row['version'],True)
            except Exception:j.alert_result(row['version'],False)
        def cancel(row,started):
            started.wait(timeout=0.15)
            read=reads.get(row['version'])
            # Only a fresh verified still-open observation permits resuming a
            # previously requested/uncertain cancellation after a crash.
            recovered=bool(read and read.done() and read.result())
            if not j.cancel_claim(row['version'],recovered=recovered):return
            try:result='ACKNOWLEDGED' if self.broker.cancel(row['order_id']) else 'REJECTED'
            except Exception:result='UNKNOWN'
            j.cancel_result(row['version'],result)
        rows=[r for r in j.orders() if due(r)]
        with ThreadPoolExecutor(max_workers=max(1,2*len(rows))) as actions:
            for row in rows:
                started=Event()
                if row['side']=='SELL' and not row['alert_sent'] and row['state']!='NOT_SENT' and (row['filled']<row['quantity'] or row['alert_body']):
                    tasks.append(actions.submit(alert,row,started))
                else:started.set()
                if row['state'] in OPEN and row['order_id']:
                    tasks.append(actions.submit(cancel,row,started))
            for f in tasks:f.result()
        # Finish bounded reads and cancel newly discovered open orders during
        # this one-shot cutoff, without repeating first-pass cancellations.
        pool.shutdown(wait=True)
        first_ids={r['version'] for r in rows if r['order_id']}
        late=[r for r in j.orders() if due(r) and r['state'] in OPEN and r['order_id']
              and r['version'] not in first_ids]
        with ThreadPoolExecutor(max_workers=max(1,len(late))) as actions:
            follow=[]
            for row in late:
                started=Event();started.set()
                follow.append(actions.submit(cancel,row,started))
            for task in follow:task.result()

    def submit_current(self,version,*,load_current,collect_inputs):
        """Recompute approved terms from current trusted read-only evidence.

        load_current(user, session) reuses the Phase 04 source. collect_inputs
        has the Phase 05 signature and must exclude other orders' commitments.
        A changed quote/quantity/ledger revision requires a fresh ticket.
        """
        j=self.journal;before=j._clock(self.clock());session=before.date().isoformat()
        if not time(15,20)<=before.time()<time(15,25):
            raise TicketConflict('Outside submission window')
        saved=next((t for t in j.view(before)['tickets'] if t['version']==version),None)
        if saved is None:raise TicketConflict('Ticket unavailable')
        plan=load_current(j.user,session);inputs=dict(collect_inputs(j.user,plan))
        observed=j._clock(inputs.pop('observed_at'));now=j._clock(self.clock())
        if now.date()!=before.date() or observed.date()!=now.date() or not 0<=(now-observed).total_seconds()<=inputs['max_quote_age_seconds']:
            raise TicketConflict('Execution evidence expired')
        if load_current(j.user,session)!=plan:raise TicketConflict('Actual portfolio or signal changed')
        now=j._clock(self.clock())
        if now>observed+timedelta(seconds=min(5,inputs['max_quote_age_seconds'])):
            raise TicketConflict('Execution quote fetch expired')
        # Keep external cash cap separate from journal reservations, to avoid double subtraction.
        # Real execution may only spend cash already recorded in the actual
        # ledger. A locked preview's proposed allocation is never spendable.
        inputs.pop('proposed_allocation_paise',None)
        a,b=inputs['eligible_strategy_cash_paise'],inputs['eligible_broker_cash_paise']
        external=inputs.get('external_reserved_paise',0)
        reserved=inputs['reserved_buy_paise']
        if not 0<=external<=reserved:raise TicketConflict('Invalid reservation evidence')
        eligible=max(0,min(plan['cash_paise'],a,max(0,b-external))-(reserved-external)) if a is not None and b is not None else None
        original_plan,original_inputs=plan,inputs
        plan,inputs=j.execution_commitments(plan,inputs)
        result=prepare_tickets(plan,user=j.user,mode=j.context()['mode'],now=now,
                               allocated_capital_paise=j.store.settings()['capital_paise'],**inputs)
        fresh=next((t for t in result['tickets'] if (t['symbol'],t['side'])==(saved['symbol'],saved['side'])),None)
        if fresh is None:raise TicketConflict('Current ticket no longer eligible')
        used={fresh['symbol']}|({h['symbol'] for h in plan['holdings']} if fresh['side']=='BUY' else set())
        # Bound the time between fresh account/plan collection and submission
        # independently of provider reference age. Do not reintroduce the
        # broker-tick age gate for cached Trinity prices at the send boundary.
        deadline=observed+timedelta(seconds=min(5,inputs['max_quote_age_seconds']))
        for symbol in used:
            q=inputs['quotes'][symbol]
            cap=min(TRINITY_REFERENCE_MAX_AGE_SECONDS if q.source in TRINITY_PRICE_SOURCES else 5,
                    inputs['max_quote_age_seconds'])
            deadline=min(deadline,q.received_at+timedelta(seconds=cap))
            if q.reference_at is not None:
                deadline=min(deadline,q.reference_at+timedelta(seconds=cap))
        if j._clock(self.clock())>deadline:raise TicketConflict('Execution quote fetch expired')
        if saved['mode']=='Manual Approval' and saved['side']=='BUY' and abs(Decimal(fresh['limit_price'])/Decimal(saved['limit_price'])-1)>Decimal('0.02'):
            # Replace the preview, not the claimed business intent; old approval is invalid.
            updated=j.prepare(original_plan,now=j._clock(self.clock()),observed_at=observed,settings_generation=j.context()['settings_generation'],**original_inputs)
            replacement=next((t for t in updated['tickets'] if t['symbol']==saved['symbol'] and t['side']=='BUY'),None)
            if self.on_reapproval and replacement:
                try:self.on_reapproval(saved,replacement,j._clock(self.clock()))
                except Exception:pass
            raise TicketConflict('Price moved more than 2%; refresh approval')
        self.submit(version,fresh,tick=inputs['instruments'][fresh['symbol']].tick_size,
                    eligible_cash=eligible,sellable=inputs['verified_sellable'].get(fresh['symbol']),deadline=deadline,reprice=True,fee_reserve=inputs['fee_reserve'])


def order_json(request):
    """Serialize the validated price as an exact JSON number, not a binary float."""
    from decimal import Decimal
    price=Decimal(request['price'])
    if not price.is_finite() or (request.get('orderType')=='MARKET' and price!=0) or (request.get('orderType')!='MARKET' and price<=0):
        raise ValueError('Invalid order price')
    body=json.dumps({k:v for k,v in request.items() if k!='price'},separators=(',',':'),allow_nan=False)
    return body[:-1]+',"price":'+format(price,'f')+'}'


class DhanOrderFixtureAdapter:
    """Dhan HTTP contract via MockTransport only. Never contacts a real broker.

    Normalizes documented v2 order/trade responses. Phase 09/10 must verify
    real response schemas, clock and route before enabling a live adapter.
    """
    def __init__(self,user,client_id,transport):
        import httpx
        if not isinstance(transport,httpx.MockTransport) or user not in ('udit','aman'):
            raise ValueError('Offline MockTransport required')
        self.user=user;self.client_id=client_id;self.transport=transport

    def _call(self,method,path,body=None):
        import httpx
        with httpx.Client(transport=self.transport,trust_env=False,follow_redirects=False,timeout=5) as c:
            return c.request(method,'https://api.dhan.co/v2'+path,headers={'access-token':'fixture-only','client-id':self.client_id,'Content-Type':'application/json'},content=body)

    def place(self,request):
        if request['dhanClientId']!=self.client_id:raise ValueError('Foreign account')
        response=self._call('POST','/orders',order_json(request))
        response.raise_for_status();data=response.json()
        if data.get('orderStatus')=='REJECTED' and not data.get('orderId'):raise DefiniteRejection()
        # An order ID, even when status says TRADED, is only acknowledgement.
        return data['orderId']

    @staticmethod
    def _key(value):
        import re
        if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',value):raise ValueError('Invalid broker reference')
        return value

    def lookup(self,correlation):
        corr=self._key(correlation);r=self._call('GET','/orders/external/'+corr)
        if r.status_code==404:return None
        r.raise_for_status();rows=r.json()
        if isinstance(rows,dict):rows=[rows]
        if rows==[]:return None
        if not isinstance(rows,list) or len(rows)!=1:raise ValueError('Ambiguous correlation evidence')
        row=rows[0];oid=self._key(row['orderId'])
        if row['dhanClientId']!=self.client_id or row['correlationId']!=corr or row['exchangeSegment']!='NSE_EQ' or row['productType']!='CNC' or row.get('transactionType') not in ('BUY','SELL') or row['orderType']!=('LIMIT' if row['transactionType']=='BUY' else 'MARKET') or row['validity']!='DAY':
            raise ValueError('Foreign or inconsistent order')
        status={'TRANSIT':'OPEN','PENDING':'OPEN','PART_TRADED':'OPEN','TRADED':'FILLED','CANCELLED':'CANCELLED','EXPIRED':'EXPIRED','REJECTED':'REJECTED'}.get(row.get('orderStatus'),'UNKNOWN')
        response=self._call('GET','/trades/'+oid);response.raise_for_status();trades=response.json()
        if not isinstance(trades,list):raise ValueError('Unavailable trade list')
        clean=[]
        for t in trades:
            if any(t[k]!=row[k] for k in ('dhanClientId','orderId','securityId','transactionType','exchangeSegment','productType','orderType')):
                raise ValueError('Foreign trade evidence')
            ref=self._key(t['exchangeTradeId']);exchange_order=self._key(t['exchangeOrderId'])
            # Stable exchange execution identity; retain raw timestamp for Phase 07 validation.
            clean.append(dict(ref=oid+':'+exchange_order+':'+ref,quantity=t['tradedQuantity'],price_paise=paise(t['tradedPrice']),exchange_time=t['exchangeTime']))
        return dict(client_id=self.client_id,correlation=corr,order_id=oid,security_id=int(row['securityId']),side=row['transactionType'],quantity=row['quantity'],filled=row['filledQty'],status=status,trades=clean)

    def cancel(self,order_id):
        r=self._call('DELETE','/orders/'+self._key(order_id))
        if r.status_code in (200,202):
            # A successful HTTP response is only a cancellation acknowledgement.
            # An explicit broker rejection in a 200 response is not an ACK.
            try:data=r.json()
            except ValueError:data=None
            if isinstance(data,dict) and (data.get('errorCode') or str(data.get('status','')).lower() in ('failure','failed','error') or data.get('orderStatus')=='REJECTED'):
                return False
            return True
        # Explicit non-success is not proof of order cancellation.
        r.raise_for_status();return False


def broker_error_body(data):
    return isinstance(data,dict) and bool(data.get('errorCode') or data.get('errorType') or
        str(data.get('status','')).lower() in ('failure','failed','error') or data.get('orderStatus')=='REJECTED')


def normalize_order_report(row, trades, client_id, correlation):
    """Normalize account-bound v2 evidence shared by lookup and daybook replay."""
    from .dhan import whole
    key=DhanOrderFixtureAdapter._key
    oid=key(row['orderId']);corr=key(correlation);side=row.get('transactionType')
    kind='LIMIT' if side=='BUY' else 'MARKET'
    if (str(row.get('dhanClientId'))!=client_id or row.get('correlationId')!=corr or
        row.get('exchangeSegment')!='NSE_EQ' or row.get('productType')!='CNC' or
        side not in ('BUY','SELL') or row.get('orderType')!=kind or row.get('validity')!='DAY' or
        row.get('afterMarketOrder') not in (None,False)):
        raise ValueError('Foreign or inconsistent order')
    qty,filled,sid=(whole(row[k]) for k in ('quantity','filledQty','securityId'))
    if not qty or not sid or filled>qty:raise ValueError('Invalid order quantities')
    status={'TRANSIT':'OPEN','PENDING':'OPEN','PART_TRADED':'OPEN','TRADED':'FILLED','CANCELLED':'CANCELLED','EXPIRED':'EXPIRED','REJECTED':'REJECTED'}.get(row.get('orderStatus'),'UNKNOWN')
    if not isinstance(trades,list):raise ValueError('Unavailable trade book')
    clean=[];seen=set()
    for t in trades:
        if (str(t.get('dhanClientId'))!=client_id or t.get('orderId')!=oid or
            str(t.get('securityId'))!=str(sid) or t.get('transactionType')!=side or
            t.get('exchangeSegment')!='NSE_EQ' or t.get('productType')!='CNC' or t.get('orderType')!=kind or
            ('correlationId' in t and t['correlationId']!=corr)):
            raise ValueError('Foreign trade evidence')
        ref=oid+':'+key(t['exchangeOrderId'])+':'+key(t['exchangeTradeId'])
        n=whole(t['tradedQuantity']);stamp=t['exchangeTime']
        if not n or ref in seen or not isinstance(stamp,str) or not stamp:raise ValueError('Invalid trade evidence')
        seen.add(ref)
        clean.append(dict(ref=ref,quantity=n,price_paise=paise(t['tradedPrice']),exchange_time=stamp))
    if sum(t['quantity'] for t in clean)!=filled:raise ValueError('Incomplete trade evidence')
    return dict(client_id=client_id,correlation=corr,order_id=oid,security_id=sid,side=side,quantity=qty,filled=filled,status=status,trades=clean)


class DhanLiveOrderAdapter(DhanOrderFixtureAdapter):
    """V2 wire contract. Phase 09 real transport is strictly GET-only.

    The mutation contract is executable only through explicit MockTransport,
    an isolated rehearsal marker and a route-bound fixture authorization file.
    Real mutations require a separately reviewed source release and matching
    operator authorization; this source snapshot leaves the release unset.
    """
    def __init__(self,store,transport=None,*,fixture_release=None):
        import httpx
        from .dhan import credentials,routed
        self.store=store;self.user=store.db.parent.name;cfg=credentials(store)
        self.client_id=cfg['client_id'];self.token=cfg.get('access_token')
        if not isinstance(self.token,str) or not self.token:raise ValueError('Missing account token')
        self.transport=routed(store,cfg,transport)
        self.route_fingerprint=route_fingerprint(store)
        self.fixture_release=fixture_release
        self._observed=set()
        self._egress_verified=False
        if fixture_release is not None and not isinstance(transport,httpx.MockTransport):
            raise ValueError('Fixture authorization requires mock transport')

    def verify_egress(self):
        """One routed public-IP observation per authorized job."""
        from .dhan import AccountRoute
        self._egress_verified=False
        if isinstance(self.transport,AccountRoute):
            self.transport.observation()
        self._egress_verified=True

    def _cleanup_allowed(self, oid=None):
        import httpx
        from .account_store import _check_file
        from .dhan import AccountRoute,credentials,routed
        try:
            if route_fingerprint(self.store)!=self.route_fingerprint:return False
            cfg=credentials(self.store)
            if cfg['client_id']!=self.client_id:return False
            if isinstance(self.transport,httpx.MockTransport):
                root=self.store.db.parent.parent.parent;marker=root/'DRY_RUN'
                _check_file(marker)
                if not (self.fixture_release and root.parent.name=='rehearsal' and
                        marker.read_text()=='trinity-isolated-verification-v1\n'):return False
            elif not (LIVE_CNC_RELEASE and isinstance(self.transport,AccountRoute)
                      and routed(self.store,cfg,None)==self.transport
                      and cleanup_authorized(self.store)):return False
            return any(r['client_id']==self.client_id and r['product']=='CNC' and r['state'] in OPEN
                       and r['route_sha256']==self.route_fingerprint
                       and (oid is None or r['order_id']==oid)
                       for r in ExecutionJournal(self.store).orders())
        except Exception:return False

    def _mutation_allowed(self):
        import httpx
        from .account_store import _check_file
        # Never permit an AccountRoute or arbitrary real transport to mutate
        # in Phase 09, even if a correct authorization file is present.
        try:
            if route_fingerprint(self.store)!=self.route_fingerprint:return False
        except Exception:return False
        if not isinstance(self.transport,httpx.MockTransport):
            # No live transport unless the separately reviewed source release
            # AND the exact account/route-bound approval both permit it.
            from .dhan import AccountRoute
            from .dhan import credentials,routed
            try:
                return (isinstance(self.transport,AccountRoute) and cnc_authorization(self.store)['enabled']
                        and routed(self.store,credentials(self.store),None)==self.transport)
            except Exception:return False
        return bool(self.fixture_release and cnc_authorization(self.store,fixture_release=self.fixture_release)['enabled'])

    def _call(self,method,path,body=None):
        import httpx
        import re
        from .dhan import API,AccountRoute
        read=method=='GET' and (path in ('/orders','/trades') or re.fullmatch(r'/(?:orders/(?:correlation|external)|trades)/[A-Za-z0-9_-]{1,80}',path))
        place=method=='POST' and path=='/orders'
        cancel=method=='DELETE' and re.fullmatch(r'/orders/[A-Za-z0-9_-]{1,80}',path)
        fixture=isinstance(self.transport,httpx.MockTransport)
        allowed=(place and self._mutation_allowed()) or (cancel and
                 (self._cleanup_allowed(path.rsplit('/',1)[1]) or (fixture and self._mutation_allowed())))
        if not read and not (allowed and (fixture or self._egress_verified)):
            raise PermissionError('PHASE_09_HARD_LOCK')
        selected=self.transport.transport() if isinstance(self.transport,AccountRoute) else self.transport
        if selected is None:raise ValueError('Account route required')
        try:
            with httpx.Client(transport=selected,trust_env=False,follow_redirects=False,timeout=5) as c:
                return c.request(method,API+path,headers={'access-token':self.token,'client-id':self.client_id,'Content-Type':'application/json'},content=body)
        except httpx.HTTPError:raise RuntimeError('Broker response unavailable') from None

    def place(self,request):
        if not self._mutation_allowed():raise PermissionError('PHASE_09_HARD_LOCK')
        side=request.get('transactionType')
        if (request.get('dhanClientId')!=self.client_id or side not in ('BUY','SELL') or
            request.get('exchangeSegment')!='NSE_EQ' or request.get('productType')!='CNC' or
            request.get('orderType')!=('LIMIT' if side=='BUY' else 'MARKET') or
            request.get('validity')!='DAY' or request.get('afterMarketOrder') is not False or
            type(request.get('quantity')) is not int or request['quantity']<=0):raise ValueError('Invalid order terms')
        self._key(request['correlationId'])
        r=self._call('POST','/orders',order_json(request))
        try:data=r.json()
        except ValueError:raise RuntimeError('Submission acceptance uncertain') from None
        if not isinstance(data,dict):raise RuntimeError('Submission acceptance uncertain')
        if r.status_code in (200,201,400,401,403,422) and data.get('orderStatus')=='REJECTED' and not data.get('orderId'):
            raise DefiniteRejection()
        if r.status_code not in (200,201,202) or broker_error_body(data):raise RuntimeError('Submission acceptance uncertain')
        if ('dhanClientId' in data and str(data['dhanClientId'])!=self.client_id) or ('correlationId' in data and data['correlationId']!=request['correlationId']):raise ValueError('Foreign acknowledgement')
        return self._key(data['orderId'])

    @staticmethod
    def _rows(response, *, single=False):
        if response.status_code!=200:raise RuntimeError('Broker observation unavailable')
        try:data=response.json()
        except ValueError:raise RuntimeError('Broker observation unavailable') from None
        if broker_error_body(data):raise RuntimeError('Broker observation unavailable')
        if single and isinstance(data,dict):data=[data]
        if not isinstance(data,list) or any(not isinstance(x,dict) for x in data):raise ValueError('Unexpected broker observation')
        return data

    def lookup(self,correlation):
        corr=self._key(correlation)
        rows=[]
        # Dhan's documented v2 route is /external; also support the requested
        # /correlation spelling. Fallback is a read only, never a repeat send.
        for prefix in ('/orders/correlation/','/orders/external/'):
            r=self._call('GET',prefix+corr)
            if r.status_code in (404,405):continue
            rows=self._rows(r,single=True)
            if rows:break
        if not rows:
            book=self._rows(self._call('GET','/orders'))
            if any(str(x.get('dhanClientId'))!=self.client_id for x in book):raise ValueError('Foreign order book')
            rows=[x for x in book if x.get('correlationId')==corr]
        if not rows:return None
        if len(rows)!=1:raise ValueError('Ambiguous correlation evidence')
        row=rows[0];oid=self._key(row['orderId'])
        # Validate the order identity before requesting any trade details.
        if str(row.get('dhanClientId'))!=self.client_id or row.get('correlationId')!=corr:raise ValueError('Foreign order evidence')
        report=normalize_order_report(row,self._rows(self._call('GET','/trades/'+oid)),self.client_id,corr)
        self._observed.add(oid)
        return report

    def cancel(self,order_id):
        import httpx
        oid=self._key(order_id)
        fixture=isinstance(self.transport,httpx.MockTransport)
        if not (self._cleanup_allowed(oid) or (fixture and self._mutation_allowed())):
            raise PermissionError('PHASE_09_HARD_LOCK')
        if oid not in self._observed and not any(r['order_id']==oid and r['client_id']==self.client_id and r['state'] in OPEN for r in ExecutionJournal(self.store).orders()):raise ValueError('Unbound cancellation')
        r=self._call('DELETE','/orders/'+oid)
        if r.status_code not in (200,202):raise RuntimeError('Cancellation acceptance uncertain')
        if not r.content:return True
        try:data=r.json()
        except ValueError:raise RuntimeError('Cancellation acceptance uncertain') from None
        if not isinstance(data,dict):raise RuntimeError('Cancellation acceptance uncertain')
        if ('dhanClientId' in data and str(data['dhanClientId'])!=self.client_id) or ('orderId' in data and data['orderId']!=oid):raise ValueError('Foreign cancellation acknowledgement')
        return not broker_error_body(data)
