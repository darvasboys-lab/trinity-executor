"""Maintenance, private observations and pre-live locked scheduled commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .account_store import AccountStore
from .dhan import refresh_token,DhanError
from .instruments import refresh_master


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job',choices=('refresh-tokens','refresh-master','prepare','execute','cutoff','reconcile','maintenance'))
    parser.add_argument('--root',type=Path,default=Path.home()/'Trinity'/'executor')
    parser.add_argument('--active-app',type=Path,default=Path.home()/'Trinity/v2/current/app')
    parser.add_argument('--accounts',type=Path,default=Path.home()/'Trinity/v2/accounts')
    parser.add_argument('--auth-dir',type=Path,default=Path.home()/'Trinity/v2/auth')
    parser.add_argument('--calendar',type=Path,action='append',default=[])
    parser.add_argument('--calendar-sha256',action='append',default=[])
    parser.add_argument('--master-sha256')
    parser.add_argument('--evidence-dir',type=Path,help='Private operator-reviewed current normalized account evidence')
    parser.add_argument('--trade-timezone',choices=('Asia/Kolkata','UTC'))
    parser.add_argument('--send-private',action='store_true',help='Explicitly use existing paired private Telegram destination')
    args=parser.parse_args()
    if (args.root/'DRY_RUN').exists() or args.root.parent.name=='rehearsal':
        parser.error('Production jobs disabled in verification runtime')
    if args.job in ('prepare','execute','cutoff','reconcile','maintenance'):
        return production_cli(args)
    if args.job=='refresh-master':
        from .paths import private_directory
        private_directory(args.root)
        private_directory(args.root/'data')
        count=refresh_master(args.root/'data'/'scrip_master.csv')
        print(f'Instrument master updated: {count} symbols')
        return
    def refresh(user):
        try:
            store=AccountStore(args.root,user)
            if not store.has_credentials():
                print(f'{user}: not configured')
                return True
            refresh_token(store)
            print(f'{user}: token refreshed and connection verified')
            return True
        except DhanError as exc:
            print(f'{user}: {exc.code}' + (f' ({exc.broker_code})' if exc.broker_code else ''))
        except Exception:
            print(f'{user}: private settings or token maintenance failed')
        return False
    # Same maintenance job, two bounded independent account tasks.
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(refresh,('udit','aman')))
    if not all(results):
        raise SystemExit(1)

# Phase 08: local operational observations and private delivery records in the
# existing per-account journal. The scheduler will call these in Phase 09.
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from hashlib import sha256

from .account_store import _check_file
from .paths import private_directory
from .tickets import IST, aware


def pairing(auth_dir, user):
    """Read the existing registered private pairing, never a browser chat ID."""
    if user not in ('udit', 'aman'):
        raise ValueError('Unknown account')
    path = Path(auth_dir).absolute() / 'users.sqlite3'
    private_directory(path.parent)
    _check_file(path)
    for suffix in ('-journal', '-wal', '-shm'):
        try:
            _check_file(Path(str(path)+suffix))
        except FileNotFoundError:
            pass
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=3)) as db:
        db.execute('PRAGMA query_only=ON')
        row = db.execute('SELECT chat FROM users WHERE id=? AND pw IS NOT NULL', (user,)).fetchone()
    chat = row[0] if row else None
    return chat if isinstance(chat,str) and re.fullmatch(r'[1-9][0-9]{0,19}',chat) else None


def stamp(now):
    if not aware(now):
        raise ValueError('Explicit timezone required')
    return now.astimezone(IST).isoformat(timespec='microseconds')


class DeliveryRejected(Exception):
    """A definite non-delivery: retry only the notification."""


class DeliveryUnknown(Exception):
    """The message may have been delivered; do not blindly replay."""


class TelegramSender:
    """Outgoing-only fixed Telegram API; no commands or destination fallback."""
    def __init__(self, token, transport=None):
        if not isinstance(token,str) or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+',token):
            raise ValueError('Invalid private bot configuration')
        self._token = token
        self._transport = transport

    def __call__(self, chat, text):
        import httpx
        if not isinstance(chat,str) or not re.fullmatch(r'[1-9][0-9]{0,19}',chat):
            raise DeliveryRejected('Private pairing required')
        try:
            with httpx.Client(timeout=3,trust_env=False,follow_redirects=False,transport=self._transport) as client:
                response=client.post('https://api.telegram.org/bot'+self._token+'/sendMessage',json={'chat_id':chat,'text':text,'link_preview_options':{'is_disabled':True}})
            data=response.json()
            if response.status_code in (400,401,403,429) and data.get('ok') is False:
                raise DeliveryRejected('Telegram rejected delivery')
            if response.status_code!=200 or data.get('ok') is not True or str(data['result']['chat']['id'])!=chat or data['result']['chat']['type']!='private':
                raise DeliveryUnknown('Telegram delivery unconfirmed')
        except DeliveryRejected:
            raise
        except Exception:
            raise DeliveryUnknown('Telegram delivery unconfirmed') from None


class Operations:
    """Small per-account job/delivery records, no runner or broker mutation."""
    def __init__(self, store):
        self.store=store; self.user=store.db.parent.name
        if self.user not in ('udit','aman'):
            raise ValueError('Unknown account')
        with store._connection() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS job_runs (
                user TEXT NOT NULL, key TEXT NOT NULL, kind TEXT NOT NULL,
                body TEXT NOT NULL, state TEXT NOT NULL, updated TEXT NOT NULL,
                target TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(user,key))''')

    def heartbeat(self, now, next_due, *, job, outcome):
        """Only the actual runner calls this; HTTP reads never refresh it."""
        if job not in ('prepare','execute','cutoff','reconcile','maintenance','verification') or outcome not in ('RUNNING','OK','FAILED'):
            raise ValueError('Invalid runner observation')
        if not aware(next_due) or next_due<=now:
            raise ValueError('Expected next check required')
        self._record('heartbeat','heartbeat',dict(job=job,outcome=outcome,next_due=stamp(next_due)),outcome,now)

    def _record(self,key,kind,body,state,now):
        encoded=json.dumps(body,sort_keys=True,allow_nan=False)
        at=stamp(now)
        with self.store._connection() as db:
            db.execute('''INSERT INTO job_runs(user,key,kind,body,state,updated) VALUES(?,?,?,?,?,?)
                ON CONFLICT(user,key) DO UPDATE SET body=excluded.body,state=excluded.state,updated=excluded.updated
                WHERE excluded.updated>=job_runs.updated''',(self.user,key,kind,encoded,state,at))

    def observe(self, now, *, signal_date, broker_checked_at, connected, funds, holdings, history, reason=None, personal_holdings=None):
        """Trusted job input; explicitly select display fields, never raw secrets.

        Holdings and history come from the actual ledger, personal quantities
        from separately verified ownership; unknown values stay null.
        """
        if type(connected) not in (bool,type(None)):
            raise ValueError('Invalid observation')
        def selected(row,keys):
            return {k:row.get(k) for k in keys}
        data=dict(signal_date=signal_date,broker_checked_at=stamp(broker_checked_at) if broker_checked_at else None,
                  connected=connected,funds=selected(funds or {},('eligible_strategy_cash_paise','eligible_broker_cash_paise','equity_paise')),
                  holdings=[selected(r,('symbol','sector','quantity','personal_quantity','basis','bought','active_ema','action')) for r in holdings] if holdings is not None else None,
                  history=[selected(r,('date','type','symbol','quantity','price','fees','realized')) for r in history] if history is not None else None,
                  personal_holdings=[selected(r,('symbol','quantity')) for r in personal_holdings] if personal_holdings is not None else None,
                  reason=reason)
        self._record('observation','observation',data,'RECORDED',now)

    def observe_account(self, portfolio, now, *, signal_plan, broker_checked_at,
                        connected, funds, personal_quantities, reason=None):
        """Capture the existing actual ledger, not a model or a browser payload."""
        if portfolio.user!=self.user:
            raise ValueError('Foreign portfolio')
        snapshot=portfolio.ledger.snapshot()
        personal=dict(personal_quantities) if personal_quantities is not None else {}
        decisions={h['symbol']:h for h in (signal_plan or {}).get('holdings',[])}
        positions=[]
        for h in snapshot['positions']:
            symbol=h['symbol'];d=decisions.get(symbol,{})
            positions.append({**h,'personal_quantity':personal.get(symbol),'active_ema':d.get('active_ema'),'action':d.get('action')})
        self.observe(now,signal_date=(signal_plan or {}).get('signal_date'),broker_checked_at=broker_checked_at,
                     connected=connected,funds=funds,holdings=positions,history=snapshot['transactions'],reason=reason,
                     personal_holdings=[{'symbol':s,'quantity':q} for s,q in sorted(personal.items()) if q>0] if personal_quantities is not None else None)

    def connection(self,now,*,connected,evidence,generation):
        # Store only approved scalar diagnostics, not raw broker replies or secrets.
        fields=('reason','broker_code','observed_egress','intended_egress','egress_checked_at','egress_warning','funds_identity_verified','broker_ip_registration_verified')
        self._record('connection','connection',dict(connected=connected,settings_generation=generation,
            **{k:evidence[k] for k in fields if k in evidence}), 'RECORDED',now)

    def view(self,now,paired=None):
        at=stamp(now)
        with self.store._connection() as db:
            rows=db.execute('SELECT key,kind,body,state,updated,attempts FROM job_runs WHERE user=?',(self.user,)).fetchall()
            generation=db.execute('SELECT settings_generation FROM preferences WHERE id=1').fetchone()[0]
        data={'runner':{'state':'NOT_OBSERVED'},'observation':None,'telegram':{'paired':paired,'deliveries':[]}}
        for key,kind,body,state,updated,attempts in rows:
            if kind=='heartbeat':
                x=json.loads(body);data['runner']={**x,'observed_at':updated,'state':'STALE' if at>x['next_due'] else state}
            elif kind=='observation':data['observation']={**json.loads(body),'observed_at':updated}
            elif kind=='connection':data['connection']={**json.loads(body),'observed_at':updated}
            elif kind=='delivery':data['telegram']['deliveries'].append(dict(key=key,state='UNKNOWN' if state=='SENDING' else state,updated=updated,attempts=attempts))
        check=data.get('connection')
        obs=data['observation'] or {}
        if check and (not obs.get('broker_checked_at') or check['observed_at']>=obs['broker_checked_at']):
            valid=check['settings_generation']==generation
            data['observation']={**obs,'connected':check['connected'] if valid else None,'broker_checked_at':check['observed_at'],'reason':check.get('reason') if valid else 'Settings changed after broker check'}
        data['telegram']['deliveries'].sort(key=lambda r:r['updated'],reverse=True)
        data['telegram']['deliveries']=data['telegram']['deliveries'][:20]
        return data

    def deliver(self,key,text,now,*,resolve,send,refresh_failed=False):
        """Stable notification key, private pairing and no database lock during HTTP.

        Definite rejection may retry; ambiguous send or crash remains UNKNOWN.
        A pending delivery cannot follow a changed pairing to another recipient.
        """
        if not re.fullmatch(r'[A-Za-z0-9:_.-]{1,160}',key) or not isinstance(text,str) or not 0<len(text)<=4000:
            raise ValueError('Invalid notification')
        at=stamp(now);body=json.dumps({'text':text},sort_keys=True)
        pairing_error=False
        try:chat=resolve(self.user)
        except (OSError,ValueError,sqlite3.Error):chat=None;pairing_error=True
        if chat is not None and (not isinstance(chat,str) or not re.fullmatch(r'[1-9][0-9]{0,19}',chat)):
            raise ValueError('Invalid private pairing')
        target=sha256(chat.encode()).hexdigest() if chat else None
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT body,state,target,updated FROM job_runs WHERE user=? AND key=?',(self.user,key)).fetchone()
            if row:
                if row[1]=='SENT':return True
                if row[1]=='SENDING':
                    if (datetime.fromisoformat(at)-datetime.fromisoformat(row[3])).total_seconds()>30:
                        db.execute("UPDATE job_runs SET state='UNKNOWN',updated=? WHERE user=? AND key=? AND state='SENDING'",(at,self.user,key))
                    return False
                if row[1]=='UNKNOWN':return False
                if not pairing_error and row[2] is not None and row[2]!=target:
                    db.execute("UPDATE job_runs SET state='PAIRING_CHANGED',updated=? WHERE user=? AND key=?",(at,self.user,key));return False
                # A retry retains the original message rather than changing its meaning.
                if not (refresh_failed and row[1]=='FAILED'):
                    body=row[0];text=json.loads(body)['text']
            if not chat:
                state='PAIRING_UNAVAILABLE' if pairing_error else 'UNPAIRED'
            else:
                state='SENDING'
            db.execute('''INSERT INTO job_runs(user,key,kind,body,state,updated,target,attempts) VALUES(?,?,'delivery',?,?,?,?,?)
                ON CONFLICT(user,key) DO UPDATE SET body=excluded.body,state=excluded.state,updated=excluded.updated,target=COALESCE(job_runs.target,excluded.target),attempts=job_runs.attempts+excluded.attempts''',
                (self.user,key,body,state,at,target,int(bool(chat))))
        if not chat:return False
        try:
            # Recheck pairing just before the network call.
            if resolve(self.user)!=chat:state='PAIRING_CHANGED'
            else:send(chat,text);state='SENT'
        except DeliveryRejected:state='FAILED'
        except Exception:state='UNKNOWN'
        with self.store._connection() as db:
            db.execute('UPDATE job_runs SET state=?,updated=? WHERE user=? AND key=? AND state=\'SENDING\'',(state,at,self.user,key))
        return state=='SENT'

    def resolve_delivery(self,key,now,*,delivered):
        """Operator-reviewed evidence only. Do not replay ambiguous Telegram sends."""
        if type(delivered) is not bool:raise ValueError('Explicit delivery outcome required')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT state,updated FROM job_runs WHERE user=? AND key=? AND kind='delivery'",(self.user,key)).fetchone()
            if row and row[0]=='SENDING' and (datetime.fromisoformat(stamp(now))-datetime.fromisoformat(row[1])).total_seconds()>30:
                db.execute("UPDATE job_runs SET state='UNKNOWN' WHERE user=? AND key=?",(self.user,key))
            changed=db.execute("UPDATE job_runs SET state=?,updated=? WHERE user=? AND key=? AND kind='delivery' AND state='UNKNOWN'",
                ('SENT' if delivered else 'FAILED',stamp(now),self.user,key)).rowcount
        if not changed:raise ValueError('No uncertain delivery to resolve')

    def ticket_message(self,plan,now,*,resolve,send,dry_run=False):
        if plan['user']!=self.user or plan['trade_date']!=stamp(now)[:10]:
            raise ValueError('Foreign or stale ticket plan')
        lines=[f"{self.user.capitalize()} · {'DRY RUN · ' if dry_run else ''}{now.astimezone(IST).strftime('%H:%M')} ticket preview",f"Session {plan['trade_date']} · {plan['mode']}"]
        lines += [f"{t['side']} {t['symbol']} × {t['quantity']} · limit ₹{t['limit_price']} · {t['state']}" for t in plan['tickets']]
        if not plan['tickets']:lines.append('No eligible tickets')
        lines.append('Verification only — no approval or order.' if dry_run else 'Review current version in Royal Gold. No order submitted by this message.')
        batch=sha256(json.dumps({'mode':plan['mode'],'tickets':[{k:t.get(k) for k in ('version','side','symbol','quantity','limit_price','state')} for t in plan['tickets']]},sort_keys=True).encode()).hexdigest()[:24]
        return self.deliver(('dry:' if dry_run else '')+'ticket:'+plan['trade_date']+':'+batch,'\n'.join(lines),now,resolve=resolve,send=send)

    def incomplete_sell(self,event,now,*,resolve,send,dry_run=False):
        if event['user']!=self.user or event['remaining']<=0:
            raise ValueError('Invalid incomplete SELL event')
        text=(f"{self.user.capitalize()} · {'DRY RUN · ' if dry_run else ''}SELL incomplete · {event['timestamp']}\n"
              f"{event['symbol']} · {event['order_ref']}\nFilled {event['filled']}/{event['filled']+event['remaining']} · Remaining {event['remaining']}\n"
              f"Status {event['status']} · Cancellation {event['cancel_state']}\n"
              "Cutoff snapshot: later fills may change this status. Check current broker status before any manual action. Do not overlap while cancellation is unconfirmed.")
        if 'latest_status' in event:
            text+=f"\nLatest confirmed: filled {event['latest_filled']} · {event['latest_status']} · cancellation {event['latest_cancel_state']}"
        key=('dry:' if dry_run else '')+'sell:'+sha256(str(event['order_ref']).encode()).hexdigest()
        if not self.deliver(key,text,now,resolve=resolve,send=send,refresh_failed=True):raise DeliveryUnknown('Private alert not confirmed')

    def closing_message(self,plan,now,*,resolve,send,dry_run=False):
        if plan['user']!=self.user or plan['trade_date']!=stamp(now)[:10]:raise ValueError('Foreign or stale report')
        lines=[f"{self.user.capitalize()} · {'DRY RUN · ' if dry_run else ''}15:30 execution report · {plan['trade_date']}"]
        for r in plan.get('orders',[]):
            lines.append(f"{r['side']} {r['symbol']} · filled {r['filled']}/{r['quantity']} · {r['state']} · cancel {r['cancel_state']}")
        if not plan.get('orders'):lines.append('No recorded orders')
        a=plan.get('accounting');lines.append(f"Accounting pending: {a['pending_count']}" if a else 'Accounting status not observed')
        if a and a.get('provisional_fee_symbols'):lines.append('Provisional charges: '+', '.join(a['provisional_fee_symbols']))
        return self.deliver(('dry:' if dry_run else '')+'close:'+plan['trade_date'],'\n'.join(lines),now,resolve=resolve,send=send)


# Phase 09: isolated verification path, deliberately no live broker or ledger.
from datetime import date, time, timedelta, timezone
from decimal import Decimal
from copy import deepcopy


def reviewed_sessions(path, year, expected_hash):
    """Read a reviewed regular-session list; never infer weekdays as trading days."""
    path=Path(path)
    raw=path.read_bytes()
    if not re.fullmatch(r'[a-f0-9]{64}',expected_hash) or sha256(raw).hexdigest()!=expected_hash:
        raise ValueError('Calendar hash mismatch')
    days=json.loads(raw)
    if not isinstance(days,list) or not days or days!=sorted(set(days)):
        raise ValueError('Invalid reviewed calendar')
    for d in days:
        parsed=date.fromisoformat(d)
        if parsed.isoformat()!=d or parsed.year!=year or parsed.weekday()>=5:
            raise ValueError('Invalid regular session')
    return frozenset(days)


def rehearsal_root(root, *, create=False):
    """Explicit isolated location; a marker can only be created in an empty root."""
    from .paths import initialize
    root=Path(root).expanduser().absolute()
    if root.name!='executor' or root.parent.name!='rehearsal' or root.parent.is_symlink() or root.is_symlink():
        raise ValueError('Use a separate rehearsal/executor directory')
    private_directory(root.parent)
    marker=root/'DRY_RUN'
    if create:
        if root.exists() and any(root.iterdir()):raise ValueError('Rehearsal root must be empty')
        initialize(root,('udit','aman'))
        fd=__import__('os').open(marker,__import__('os').O_CREAT|__import__('os').O_EXCL|__import__('os').O_WRONLY,0o600)
        with __import__('os').fdopen(fd,'w') as f:f.write('trinity-isolated-verification-v1\n')
    private_directory(root);_check_file(marker)
    if marker.read_text()!='trinity-isolated-verification-v1\n':raise ValueError('Invalid rehearsal marker')
    return root


class RehearsalBroker:
    """Fake broker with restart-persistent receipts in the existing job_runs table.

    No transport, credentials, broker URL or actual portfolio interface exists here.
    """
    def __init__(self, operations, clock):
        self.ops=operations;self.user=operations.user;self.client_id='101' if self.user=='udit' else '202';self.clock=clock
        rehearsal_root(operations.store.db.parent.parent.parent)

    def _row(self,db,correlation):
        row=db.execute("SELECT body FROM job_runs WHERE user=? AND key=? AND kind='fixture'",(self.user,'dry:broker:'+correlation)).fetchone()
        return json.loads(row[0]) if row else None

    def place(self, request):
        if request['dhanClientId']!=self.client_id:raise ValueError('Foreign fake broker')
        c=request['correlationId']; oid='FIXTURE-'+c
        report=dict(client_id=self.client_id,correlation=c,order_id=oid,security_id=int(request['securityId']),side=request['transactionType'],quantity=request['quantity'],filled=0,status='OPEN',trades=[],limit=request['price'],cancel_calls=0,place_calls=1)
        with self.ops.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._row(db,c):raise ValueError('Duplicate fixture placement')
            db.execute("INSERT INTO job_runs(user,key,kind,body,state,updated) VALUES(?,?,'fixture',?,'RECORDED',?)",(self.user,'dry:broker:'+c,json.dumps(report,sort_keys=True),stamp(self.clock())))
        return oid

    def lookup(self, correlation):
        with self.ops.store._connection() as db:r=self._row(db,correlation)
        if r is None:return None
        # Fixture scenario: 60% SELL execution before cutoff, then another 10%
        # after cutoff, with remainder confirmed cancelled at 15:30. BUY unfilled.
        now=self.clock().astimezone(IST);current=now.time()
        original=self.ops.store
        with original._connection() as db:
            row=db.execute('SELECT i.session_date FROM order_intents i JOIN broker_orders b ON i.version=b.version WHERE b.user=? AND b.correlation=?',(self.user,correlation)).fetchone()
        if not row:raise ValueError('Missing fixture intent')
        old=row[0]<now.date().isoformat()
        price=int(Decimal(r['limit'])*100)
        if r['side']=='SELL' and (old or current>=time(15,24)):
            q=r['quantity']*60//100
            late=r['quantity']*10//100 if old or current>=time(15,30) else 0
            for qty,suffix in [(q,'1'),(late,'2')]:
                if qty:r['trades'].append(dict(ref=correlation+'-'+suffix,quantity=qty,price_paise=price))
            r['filled']=q+late
        if r['filled']==r['quantity']:r['status']='FILLED'
        elif r['cancel_calls'] and (old or current>=time(15,30)):r['status']='CANCELLED'
        return {k:v for k,v in r.items() if k not in ('limit','cancel_calls','place_calls')}

    def cancel(self, order_id):
        c=order_id.removeprefix('FIXTURE-')
        with self.ops.store._connection() as db:
            db.execute('BEGIN IMMEDIATE');r=self._row(db,c)
            if not r or r['order_id']!=order_id:raise ValueError('Unknown fixture order')
            r['cancel_calls']+=1
            db.execute('UPDATE job_runs SET body=? WHERE user=? AND key=?',(json.dumps(r,sort_keys=True),self.user,'dry:broker:'+c))
        return True


def fixture_inputs(user, session, prior, now, scenario):
    """Synthetic sanitized fixture, NOT actual or recorded Dhan data."""
    from .strategy import STRATEGY
    from .tickets import Quote
    from .instruments import Instrument
    if scenario not in ('partial-sell','buy','no-signal'):raise ValueError('Unknown fixture')
    held=[dict(symbol='FIXTUREA',sector='Fixture sector A',quantity=100,action='SELL')] if scenario=='partial-sell' else []
    candidates=[dict(symbol='FIXTUREB',sector='Fixture sector B')] if scenario=='buy' else []
    plan=dict(strategy=STRATEGY,signal_date=prior,trade_date=session,ledger_revision=1,cash_paise=70000000,funded=True,risk=dict(known=True,denominator=3),vacancies=3-len(held),holdings=held,buy_candidates=candidates)
    instruments={s:Instrument(s,i,Decimal('0.10')) for i,s in enumerate(('FIXTUREA','FIXTUREB'),1)}
    quotes={s:Quote(i,'NSE_EQ','Dhan','1000',now-timedelta(seconds=2),now-timedelta(seconds=1)) for i,s in enumerate(instruments,1)}
    inputs=dict(instruments=instruments,quotes=quotes,max_quote_age_seconds=5,eligible_strategy_cash_paise=70000000,eligible_broker_cash_paise=60000000,reserved_buy_paise=0,open_buys={},open_sells=set(),verified_sellable={'FIXTUREA':100},fee_reserve=lambda side,sid,q,p:1000+q*10,observed_at=now)
    return plan,inputs



def recorded_provider(root, path, expected_hash, sessions):
    """Read a private reviewed, sanitized capture; never contact Dhan or a live ledger.

    Version 1 captures normalized per-account ledger snapshots, verified sealed
    EOD inputs and timestamped quote/cash/ownership samples. The SHA-256 pins
    the exact reviewed file; it is not a claim about broker provenance. No clock
    rebasing: replay at the recorded timestamp or supply a current-day capture.
    """
    from .strategy import build_plan
    from .tickets import normalize_dhan_quotes, amount
    from .instruments import parse_master, resolve
    root=rehearsal_root(root);path=Path(path).absolute()
    if not path.resolve().is_relative_to(root.parent.resolve()):
        raise ValueError('Capture must be inside the isolated rehearsal directory')
    _check_file(path)
    raw=path.read_bytes()
    if not isinstance(expected_hash,str) or sha256(raw).hexdigest()!=expected_hash:
        raise ValueError('Recorded capture hash mismatch')
    data=json.loads(raw)
    if set(data)!= {'version','master_csv','sessions'} or data['version']!=1:
        raise ValueError('Invalid recorded capture format')
    master=parse_master(data['master_csv'])
    fields={'observed_at','quote_snapshot','trade_timezone','eligible_strategy_cash_paise',
            'eligible_broker_cash_paise','reserved_buy_paise','open_buys','open_sells',
            'verified_sellable','fee_fixed_paise','fee_per_share_paise'}
    def provider(user,day,prior,now,scenario):
        record=data['sessions'][day][user]
        if set(record)!= {'snapshot','panel','status','archive','samples'}:
            raise ValueError('Invalid reviewed account capture')
        plan=build_plan(record['snapshot'],record['panel'],record['status'],record['archive'],day,lambda d:d.isoformat() in sessions)
        if plan['signal_date']!=prior:
            raise ValueError('Recorded session mismatch')
        candidates=[]
        for sample in record['samples']:
            if set(sample)!=fields:raise ValueError('Invalid captured evidence')
            at=datetime.fromisoformat(sample['observed_at'])
            if not aware(at):raise ValueError('Capture offset required')
            if 0<=(now-at).total_seconds()<=5:candidates.append((at,sample))
        if not candidates:raise ValueError('No fresh recorded sample')
        observed,sample=max(candidates,key=lambda x:x[0])
        instruments={}
        for item in [*plan['holdings'],*plan['buy_candidates']]:
            try:instruments[item['symbol']]=resolve(master,item['symbol'])
            except ValueError:continue
        quotes=normalize_dhan_quotes(sample['quote_snapshot'],instruments,trade_timezone=sample['trade_timezone'])
        fixed=amount(sample['fee_fixed_paise']);per_share=amount(sample['fee_per_share_paise'])
        inputs={k:sample[k] for k in ('eligible_strategy_cash_paise','eligible_broker_cash_paise','reserved_buy_paise','open_buys','verified_sellable')}
        return plan,dict(**inputs,open_sells=set(sample['open_sells']),instruments=instruments,quotes=quotes,
                         max_quote_age_seconds=5,fee_reserve=lambda side,sid,q,p:fixed+per_share*q,observed_at=observed)
    return provider


def execution_candidates(journal,now):
    view=journal.view(now)
    if not time(15,20)<=now.astimezone(IST).time()<time(15,25):return []
    mode=view['mode']
    return [t for t in view['tickets'] if (mode=='Automatic' and t['state'] in ('PREVIEW','APPROVED')) or (mode=='Manual Approval' and t['state']=='APPROVED')]


def rehearsal_tick(root, sessions, *, clock, scenarios, resolve=None, send=None, provider=None):
    """Single bounded scheduler tick. No Dhan calls or actual UserLedger writes.

    Default sender is an isolated synthetic recipient; an operator may inject an
    explicitly authorized private Telegram sender in staging, never via HTTP.
    """
    from .execution import ExecutionJournal, OfflineExecutor, OPEN
    from .tickets import TicketConflict
    root=rehearsal_root(root);now=clock().astimezone(IST)
    day=now.date().isoformat();current=now.time()
    if set(scenarios)!= {'udit','aman'}:raise ValueError('Both fixtures required')
    provider=provider or fixture_inputs
    if (resolve is None)!=(send is None):raise ValueError('Supply paired notification callbacks')
    if send is None:
        resolve=lambda u:'101' if u=='udit' else '202'
        send=lambda chat,text:None  # fake delivery only, saved evidence in job_runs
    valid=day in sessions;previous=max((d for d in sessions if d<day),default=None)
    def run(user):
        store=AccountStore(root,user);ops=Operations(store);j=ExecutionJournal(store)
        b=RehearsalBroker(ops,clock)
        e=OfflineExecutor(j,b,lambda u,event:ops.incomplete_sell(event,clock(),resolve=resolve,send=send,dry_run=True),clock)
        def result(outcome,reason):
            at=clock();ops.heartbeat(at,at+timedelta(minutes=2),job='verification',outcome=outcome)
            with store._connection() as db:
                delivery_counts=dict(db.execute("SELECT state,COUNT(*) FROM job_runs WHERE user=? AND kind='delivery' AND key LIKE 'dry:%' GROUP BY state",(user,)))
            return {'user':user,'reason':reason,'dry_run':True,'real_broker_calls':0,'orders':j.orders(),'delivery_counts':delivery_counts}
        try:
            # Always reconcile overdue orders even if today's calendar is unavailable.
            if current<time(15,25):e.poll()
            e.cutoff()
            if not valid or not previous:return result('FAILED','Session or prior reviewed date unavailable')
            if time(15,10)<=current<time(15,20):
                p,x=provider(user,day,previous,now,scenarios[user]);view=j.prepare(p,now=now,settings_generation=j.context()['settings_generation'],**x)
                ops.ticket_message(view,now,resolve=resolve,send=send,dry_run=True)
            elif time(15,20)<=current<time(15,25):
                # Never fabricate a missed 15:10 ticket, never approve via UI.
                for t in execution_candidates(j,now):
                    if j.context()['mode']!='Automatic':continue
                    def load(u,d):return provider(u,d,previous,clock(),scenarios[u])[0]
                    def collect(u,p):return provider(u,day,previous,clock(),scenarios[u])[1]
                    try:e.submit_current(t['version'],load_current=load,collect_inputs=collect)
                    except TicketConflict:
                        refreshed=j.view(clock())
                        if refreshed['tickets']:ops.ticket_message(refreshed,clock(),resolve=resolve,send=send,dry_run=True)
                        continue
            elif current>=time(15,30):
                e.cutoff();ops.closing_message(j.view(now),now,resolve=resolve,send=send,dry_run=True)
            return result('OK','Verification only')
        except Exception:
            return result('FAILED','Rehearsal step unavailable')
    with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(run,('udit','aman')))

def production_job(store, job, *, clock, sessions, prepare=None, reconcile=None, maintain=None, resolve=None, send=None):
    """Pre-live scheduled command path. No place/modify/cancel adapter exists.

    Actual read-only preparation and confirmed-evidence accounting are wired by
    the operator CLI. Execute/cutoff deliberately return LOCKED; report exact
    eligible/manual-approved counts without claiming or sending any order.
    Existing pending order evidence remains visible, never falsely cancelled.
    """
    from .execution import ExecutionJournal, OPEN
    root=store.db.parent.parent.parent
    if (root/'DRY_RUN').exists() or root.parent.name=='rehearsal':raise ValueError('Production job cannot use rehearsal runtime')
    now=clock().astimezone(IST);day=now.date().isoformat();t=now.time()
    ops=Operations(store);journal=ExecutionJournal(store)
    outcome='FAILED';reason='Unavailable';result={}
    try:
        if job=='prepare':
            if day not in sessions or not time(15,10)<=t<time(15,20) or prepare is None:raise ValueError('No verified preparation window/evidence')
            view=prepare(store);result['tickets']=len(view['tickets'])
            if send is not None:ops.ticket_message(view,clock(),resolve=resolve,send=send)
            outcome,reason='OK','Prepared private preview; live locked'
        elif job=='execute':
            if day not in sessions or not time(15,20)<=t<time(15,25):raise ValueError('No verified execution window')
            result['eligible_tickets']=len(execution_candidates(journal,now))
            reason='LOCKED: Phase 10 not authorized; zero submissions'
        elif job=='cutoff':
            orders=[r for r in journal.orders() if r['trade_date']<day or (r['trade_date']==day and t>=time(15,25))]
            result['open_orders']=sum(r['state'] in OPEN for r in orders)
            result['incomplete_sells']=sum(r['side']=='SELL' and r['filled']<r['quantity'] and r['state']!='NOT_SENT' for r in orders)
            reason='LOCKED: no live cancellation adapter; verify pending broker orders independently'
        elif job=='reconcile':
            if reconcile is None or (t<time(15,30) and not any(r['trade_date']<day for r in journal.orders())):raise ValueError('No reconciliation window/evidence')
            result.update(reconcile(store));outcome='FAILED' if result.get('pending') or result.get('pending_evidence') else 'OK'
            reason='Confirmed local accounting only; no broker replay'
            if send is not None:ops.closing_message(journal.view(clock()),clock(),resolve=resolve,send=send)
        elif job=='maintenance':
            if not time(17)<=t<time(18) or maintain is None:raise ValueError('No maintenance window/evidence')
            result.update(maintain(store));outcome='FAILED' if result.get('pending') or result.get('pending_evidence') or result.get('token_error') else 'OK';reason='Read-only/token maintenance; no orders'
        else:raise ValueError('Unknown job')
    except Exception:
        # Do not emit exception details, broker secrets, paths or private evidence.
        outcome='FAILED';reason='Verified job inputs or private operation unavailable'
    at=clock();ops.heartbeat(at,at+timedelta(minutes=2),job=job,outcome=outcome)
    return {'user':journal.user,'job':job,'outcome':outcome,'reason':reason,'live_enabled':False,'real_order_mutations':0,**result}


def production_cli(args):
    """Operator-only pre-live dispatch. Reviewed input semantics required.

    The supplied account evidence is independently normalized by the operator;
    do not infer eligible cash, delivery, personal allocation or fee evidence
    from generic Dhan totals. Real unattended collection remains a staging task.
    """
    import os
    from .dhan import credentials, reader_for_account, account_route
    from .instruments import parse_master
    from .portfolio import PortfolioJournal, cnc_fee_estimate
    from .tickets import prepare_dhan_current, TicketJournal
    from .trinity_source import module_at, private
    import sys
    clock=lambda:datetime.now(timezone.utc)
    sessions=set()
    try:
        if len(args.calendar)!=len(args.calendar_sha256):raise ValueError('Calendar hashes required')
        for path,digest in zip(args.calendar,args.calendar_sha256):sessions.update(reviewed_sessions(path,int(path.stem),digest))
    except (OSError,ValueError,TypeError):
        # Missing calendar blocks prepare/execute, never hides overdue cutoff.
        sessions=set()
    if args.job in ('prepare','execute') and not sessions:raise SystemExit('Reviewed exchange calendar required')
    if args.job=='prepare':
        # Existing calendar adapter reads the same reviewed year JSONs.
        parents={p.resolve().parent for p in args.calendar}
        if len(parents)!=1:raise SystemExit('One reviewed calendar directory required')
        os.environ['TRINITY_CALENDAR_DIR']=str(parents.pop())
    if args.job in ('prepare','reconcile','maintenance'):
        app=Path(args.active_app).resolve(strict=True);base=Path(args.accounts).absolute()
        # Trust only operator-selected installed source. UserLedger imports the
        # exact auth module during connect; do not import an unrelated checkout.
        sys.modules['trinity_auth']=module_at(app/'trinity_auth.py','trinity_auth')
        ledger_module=module_at(app/'trinity_ledger.py','executor_job_ledger')
        def portfolio(store):
            user=store.db.parent.name
            private(base,True);private(base/user,True);private(base/user/'portfolio.sqlite3')
            return PortfolioJournal(store,ledger_module.UserLedger(user,base=base))
    def evidence(store,*,required=True):
        if args.evidence_dir is None:
            if required:raise ValueError('Reviewed normalized account evidence required')
            return {}
        directory=Path(args.evidence_dir).absolute();private(directory,True)
        path=directory/(store.db.parent.name+'.local.json');_check_file(path)
        data=json.loads(path.read_text())
        cfg=credentials(store);account_route(store).check_identity(cfg)
        if data.get('verified') is not True or data.get('user')!=store.db.parent.name or data.get('client_id')!=cfg['client_id']:
            raise ValueError('Account evidence mismatch')
        return data
    if args.job=='prepare':
        path=args.root/'data'/'scrip_master.csv';_check_file(path);raw=path.read_bytes()
        if sha256(raw).hexdigest()!=args.master_sha256:raise SystemExit('Reviewed master hash required')
        master=parse_master(raw.decode('utf-8-sig'))
        if args.trade_timezone is None:raise SystemExit('Verified quote timezone required')
        def prepare(store):
            p=portfolio(store);data=evidence(store)
            def eligibility(user,plan,reader):
                at=datetime.fromisoformat(data['observed_at']);now=clock()
                if not aware(at) or not 0<=(now-at).total_seconds()<=5 or at.astimezone(IST).date().isoformat()!=plan['trade_date']:
                    raise ValueError('Current normalized cash/ownership evidence required')
                reader.verify_identity()
                return p.eligibility(**data['eligibility'])
            return prepare_dhan_current(p,args.active_app,args.accounts,master=master,eligibility=eligibility,
                fee_reserve=cnc_fee_estimate,max_quote_age_seconds=5,trade_timezone=args.trade_timezone,clock=clock)
    else:prepare=None
    def reconcile(store):
        p=portfolio(store);data=evidence(store,required=False)
        if data.get('reports'):
            for item in data['reports']:p.reconcile(item['version'],item['report'])
        if args.trade_timezone is None:raise ValueError('Verified trade timezone required')
        return p.sync_confirmed(data.get('fee_evidence',{}),trade_timezone=args.trade_timezone)
    def maintain(store):
        # Same account route; no broker mutation. Local confirmed accounting is
        # independent of renewal outcome and can be retried after release.
        result={'token_refreshed':False};ops=Operations(store)
        generation=TicketJournal(store).context()['settings_generation']
        try:
            if store.has_credentials():
                info=refresh_token(store);result['token_refreshed']=True
                ops.connection(clock(),connected=True,evidence=info,generation=generation)
        except DhanError as exc:
            result['token_error']=exc.code
            ops.connection(clock(),connected=False,evidence=exc.details(),generation=generation)
        if args.trade_timezone:result.update(reconcile(store))
        return result
    resolve=send=None
    if args.send_private:
        send=TelegramSender(os.environ.get('TRINITY_TELEGRAM_TOKEN',''));resolve=lambda user:pairing(args.auth_dir,user)
    def run(user):
        try:return production_job(AccountStore(args.root,user),args.job,clock=clock,sessions=sessions,prepare=prepare,reconcile=reconcile,maintain=maintain,resolve=resolve,send=send)
        except Exception:return {'user':user,'job':args.job,'outcome':'FAILED','reason':'Private account unavailable','live_enabled':False,'real_order_mutations':0}
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(run,('udit','aman')))
    if args.job=='maintenance' and time(17)<=clock().astimezone(IST).time()<time(18):
        try:refresh_master(args.root/'data'/'scrip_master.csv')
        except Exception:results.append({'job':'master','outcome':'FAILED','reason':'Instrument refresh unavailable'})
    # Omit execution references and private details from scheduler logs.
    print(json.dumps([{k:v for k,v in r.items() if k not in ('pending','pending_evidence')} for r in results],sort_keys=True))
    if any(r['outcome']!='OK' for r in results):raise SystemExit(1)


if __name__=='__main__':
    main()
