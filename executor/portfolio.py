"""Phase 07: confirmed executions, ownership and the existing ledger API.

Trusted internal inputs only. No broker mutations, public routes or production
wiring. All persistence belongs to the existing per-account executor database.
"""
from datetime import datetime
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo

from .execution import ExecutionJournal
from .tickets import paise, amount

IST = ZoneInfo('Asia/Kolkata')


def cnc_fee_estimate(side, security_id, quantity, price_paise):
    """Conservative normal Dhan NSE delivery estimate in integer paise.

    Tariff: dhan.co/pricing/, checked 2026-12-14. No brokerage for ordinary
    equity delivery. Round STT/stamp up to whole rupees and remaining items
    up to paise. Reserve DP charge on every SELL fill conservatively, though
    the actual tariff is per instruction/ISIN. Not a final contract note or
    a bound on exceptional/non-CNC charges; review tariff before release.
    """
    if side not in ('BUY','SELL') or type(security_id) is not int or security_id<=0:
        raise ValueError('Ordinary NSE CNC execution required')
    if not amount(quantity) or not amount(price_paise):
        raise ValueError('Positive fill required')
    turnover=Decimal(quantity*price_paise)
    def ceil(x):return int(x.to_integral_value(rounding=ROUND_CEILING))
    stt=100*ceil(turnover*Decimal('0.001')/100)
    stamp=100*ceil(turnover*Decimal('0.00015')/100) if side=='BUY' else 0
    exchange=ceil(turnover*Decimal('0.000030699'))
    sebi=ceil(turnover*Decimal('0.000001'))
    ipft=ceil(turnover*Decimal('0.000000001'))
    dp=1250 if side=='SELL' else 0
    gst=ceil(Decimal(exchange+sebi+ipft+dp)*Decimal('0.18'))
    return stt+stamp+exchange+sebi+ipft+dp+gst


def uncertain_closed_sign(snapshot, provisional):
    """Only withhold BUY sizing if normal-tariff uncertainty can change loss sign.

    Match conservatively by closed trade symbol and lifetime. For a supplied
    provisional charge use at least the estimator as the upper end of the
    ordinary-CNC fee range. Zero is a deliberately loose lower end. If
    several lifetimes share a date this overstates, never understates, risk.
    Final fees must be reconciled against actual broker evidence.
    """
    for sale in snapshot['strategy']['sold']:
        rows=[e for e in provisional if e['symbol']==sale['symbol'] and sale['bought']<=e['date']<=sale['date']]
        if not rows:continue
        net=Decimal(str(sale['netPnl']))*100
        gross=net+sum(e['fees'] for e in rows)
        upper=sum(max(e['fees'],cnc_fee_estimate(e['type'].upper(),1,e['quantity'],e['price'])) for e in rows)
        if gross-upper<0<=gross:return True
    return False


class AccountingPending(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def stable_id(*parts):
    return 'tm-' + sha256(canonical(parts).encode()).hexdigest()[:48]


def trade_stamp(value, timezone):
    if timezone not in ('Asia/Kolkata', 'UTC'):
        raise ValueError('Verified exchange timestamp timezone required')
    if not isinstance(value,str) or not re.match(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}',value):
        raise ValueError('Verified execution timestamp required')
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=ZoneInfo(timezone))
    return stamp.astimezone(IST).isoformat(timespec='microseconds')


def normalize_event(*, ref, side, symbol, quantity, price_paise, fees, date, sector=None, signal_date=None, personal=False):
    if not isinstance(ref, str) or not re.fullmatch(r'[A-Za-z0-9_:/.-]{1,240}', ref):
        raise ValueError('Invalid confirmed execution reference')
    if not isinstance(symbol, str) or not re.fullmatch(r'[A-Z0-9][A-Z0-9&._-]{0,39}', symbol):
        raise ValueError('Invalid NSE symbol')
    if side not in ('BUY', 'SELL') or not amount(quantity) or not amount(price_paise):
        raise ValueError('Invalid execution quantity, price or side')
    if datetime.fromisoformat(date).date().isoformat() != date:
        raise ValueError('Invalid execution date')
    event = dict(type=side.lower(), date=date, symbol=symbol, quantity=quantity,
                 price=price_paise, fees=amount(fees), reference=stable_id('execution', ref))
    if side == 'BUY' and not personal:
        if not isinstance(sector, str) or not sector.strip() or not signal_date or signal_date >= date or datetime.fromisoformat(signal_date).date().isoformat()!=signal_date:
            raise ValueError('Verified buy metadata required')
        event.update(sector=sector, signalDate=signal_date)
    return event


def delivery_quantity(row):
    """Normalized broker evidence, not guessed Dhan field mapping.

    settled_before_movement excludes today's signed movement. Positive movement
    is not assumed sellable. For a snapshot already net of sales use the
    'net' convention with movement=0. blocked is separately verified, not a
    quantity already subtracted from the supplied settled balance.
    """
    settled, blocked = amount(row['settled']), amount(row['blocked'])
    movement = row['movement']
    if type(movement) is not int or row['basis'] not in ('before_movement', 'net'):
        raise ValueError('Unverified delivery quantity semantics')
    if row['basis'] == 'net' and movement != 0:
        raise ValueError('Net balance must not subtract movement twice')
    return max(0, settled + min(0, movement) - blocked)


class StartingHoldingsBlocked(ValueError):
    """Expected restriction on launch classification, not a broker outage."""
    pass


def starting_position_book_flat(positions):
    from .dhan import whole
    if not isinstance(positions,list):
        raise ValueError('Broker positions required')
    flat=True
    for row in positions:
        if not isinstance(row,dict) or 'netQty' not in row:
            raise ValueError('Invalid broker position evidence')
        quantities=[whole(row.get(k,0),signed=True) for k in
                    ('netQty','dayBuyQty','daySellQty','carryForwardBuyQty','carryForwardSellQty')]
        if any(quantities):
            flat=False
    return flat


def broker_holdings_view(holdings, positions):
    """Display-only broker observations. Never merge quantities or infer ownership."""
    from .dhan import whole
    if not isinstance(holdings,list) or any(not isinstance(r,dict) for r in holdings):
        raise ValueError('Broker holdings required')
    flat=starting_position_book_flat(positions)
    def symbol(row):
        value=row.get('tradingSymbol')
        return value if isinstance(value,str) and re.fullmatch(r'[A-Z0-9][A-Z0-9&._-]{0,39}',value) else 'Unidentified instrument'
    def quantity(row,key,signed=False):
        return whole(row[key],signed=signed) if key in row else None
    return {
        'broker_holdings':[{'symbol':symbol(r),'quantity':quantity(r,'totalQty')} for r in holdings],
        'broker_positions':[{'symbol':symbol(r),'product':r.get('productType') if r.get('productType') in ('CNC','MTF','INTRADAY','MARGIN','CO','BO') else 'Other',
                             'net_quantity':quantity(r,'netQty',True),'day_buy_quantity':quantity(r,'dayBuyQty'),
                             'day_sell_quantity':quantity(r,'daySellQty')} for r in positions],
        'position_book_flat':flat,
    }


def starting_holdings_snapshot(journal, client_id, holdings, positions, master):
    """Verified broker quantities, not purchase history or a fabricated trade."""
    from .dhan import normalize_delivery
    from .instruments import resolve
    if not isinstance(holdings,list) or not isinstance(positions,list):
        raise ValueError('Broker holdings and positions required')
    # Do not treat intraday or carried positions as an empty account.
    if not starting_position_book_flat(positions):
        raise StartingHoldingsBlocked('Starting holdings require a flat position book')
    instruments={}
    for row in holdings:
        symbol=row.get('tradingSymbol')
        if not isinstance(symbol,str) or symbol in instruments:
            raise ValueError('Ambiguous holding symbol')
        instruments[symbol]=resolve(master,symbol)
    _,totals=normalize_delivery(holdings,[],instruments)
    if set(totals)!=set(instruments):
        raise ValueError('Ambiguous broker holding quantities')
    snap=journal.ledger.snapshot()
    actual={r['symbol']:amount(r['quantity']) for r in snap['positions']}
    rows=[{'symbol':symbol,'quantity':q,'strategy_quantity':actual.get(symbol,0)}
          for symbol,q in sorted(totals.items()) if q>0]
    body={'client_id':client_id,'rows':rows,'ledger_revision':snap['revision'],'actual':actual}
    digest=sha256(canonical(body).encode()).hexdigest()
    return {'digest':digest,'rows':rows,'ledger_revision':snap['revision'],'empty':not rows}


class PortfolioJournal(ExecutionJournal):
    """One account, one journal, one actual portfolio accounting destination.

    ledger is the existing UserLedger interface (snapshot/submit), bound to
    its trusted private account path. Never execute raw SQL against that ledger.
    """
    def __init__(self, store, ledger):
        super().__init__(store)
        if getattr(ledger, 'home', None) is None or ledger.home.name != self.user:
            raise ValueError('Foreign actual portfolio ledger')
        self.ledger = ledger
        with store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS owned_lots (
                user TEXT NOT NULL, trade_ref TEXT NOT NULL, kind TEXT NOT NULL,
                source_version TEXT, event TEXT NOT NULL, ledger_id TEXT,
                fee_final INTEGER NOT NULL, synced INTEGER NOT NULL DEFAULT 0,
                import_digest TEXT, purchase_close TEXT, execution_time TEXT,
                PRIMARY KEY(user,trade_ref))''')

    def _stage(self, db, ref, event, *, kind, version=None, existing_id=None,
               final=True, digest=None, purchase_close=None, execution_time=None):
        if type(final) is not bool:
            raise ValueError('Charge evidence must be explicit')
        body = canonical(event)
        row = db.execute('SELECT kind,source_version,event,ledger_id,fee_final,import_digest,purchase_close,execution_time FROM owned_lots WHERE user=? AND trade_ref=?',
                         (self.user,ref)).fetchone()
        if row:
            old = json.loads(row[2])
            # An exact repeat is idempotent even after the ledger ID is assigned.
            same_terms = {k:v for k,v in old.items() if k!='fees'} == {k:v for k,v in event.items() if k!='fees'}
            stale_estimate = bool(row[4]) and not final and same_terms
            if ((row[0],row[1],row[5],row[6],row[7]) != (kind,version,digest,purchase_close,execution_time)
                    or ((old != event or bool(row[4]) != final) and not stale_estimate)
                    or (existing_id and existing_id != row[3])):
                raise AccountingPending('Conflicting execution evidence; review existing allocation')
            return
        if existing_id and db.execute('SELECT 1 FROM owned_lots WHERE user=? AND ledger_id=?',(self.user,existing_id)).fetchone():
            raise AccountingPending('Ledger event already allocated')
        db.execute('INSERT INTO owned_lots VALUES (?,?,?,?,?,?,?,0,?,?,?)',
                   (self.user,ref,kind,version,body,existing_id,int(final),digest,purchase_close,execution_time))

    def stage_fill(self, ref, *, fees, fee_final, trade_timezone):
        """Only a verified fill already persisted by Phase 06 can be allocated."""
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT f.body,i.body,f.version FROM fills f
                JOIN order_intents i ON f.version=i.version AND f.user=i.user
                WHERE f.user=? AND f.trade_ref=?''',(self.user,ref)).fetchone()
            if not row:
                raise AccountingPending('Confirmed execution unavailable')
            fill,ticket = json.loads(row[0]),json.loads(row[1])
            stamp = trade_stamp(fill['exchange_time'],trade_timezone); date = stamp[:10]
            if date != ticket['trade_date']:
                raise AccountingPending('Execution session mismatch')
            event = normalize_event(ref=ref,side=ticket['side'],symbol=ticket['symbol'],
                quantity=fill['quantity'],price_paise=fill['price_paise'],fees=fees,date=date,
                sector=ticket['sector'],signal_date=ticket['signal_date'])
            self._stage(db,ref,event,kind='ORDER',version=row[2],final=fee_final,execution_time=stamp)

    def confirm_starting_holdings(self, snapshot, strategy_quantities, *, confirm_empty=False):
        """Link existing actual ledger history; never invent acquisition dates or fees.

        Personal quantities are exclusions, not execution records. A broker
        holding alone cannot supply an accurate Trinity purchase/signal history.
        """
        rows={r['symbol']:r['quantity'] for r in snapshot['rows']}
        if set(strategy_quantities)!=set(rows) or any(type(q) is not int or not 0<=q<=rows[s] for s,q in strategy_quantities.items()):
            raise ValueError('Explicit quantity classification required')
        if bool(not rows)!=confirm_empty:
            raise ValueError('Explicit empty-account confirmation required')
        ledger=self.ledger.snapshot()
        actual={r['symbol']:r['quantity'] for r in ledger['positions']}
        if ledger['revision']!=snapshot['ledger_revision'] or actual!={s:q for s,q in strategy_quantities.items() if q}:
            raise AccountingPending('Existing actual ledger does not match selected strategy quantities')
        digest=stable_id('web-launch',self.user,snapshot['digest'],strategy_quantities)
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute("SELECT import_digest FROM owned_lots WHERE user=? AND kind='IMPORT_MANIFEST'",(self.user,)).fetchone()
            if old:
                if old[0]==digest:return digest
                raise AccountingPending('Launch ownership already confirmed')
            if db.execute('SELECT 1 FROM owned_lots WHERE user=?',(self.user,)).fetchone():
                raise AccountingPending('Existing allocations require review')
            if self.ledger.snapshot()['revision']!=ledger['revision']:
                raise AccountingPending('Ledger changed')
            self._stage(db,'__launch_manifest__',{},kind='IMPORT_MANIFEST',digest=digest)
            for row in ledger['transactions']:
                if row.get('type') not in ('buy','sell'):continue
                keys=('type','date','symbol','quantity','price','fees','reference','sector','signalDate')
                event={k:row[k] for k in keys if k in row}
                if not all(k in event for k in ('type','date','symbol','quantity','price','fees','reference')):
                    raise AccountingPending('Incomplete existing ledger history')
                self._stage(db,stable_id('web-ledger',row['id']),event,kind='IMPORT',existing_id=row['id'],final=False,digest=digest)
            for symbol,total in rows.items():
                personal=total-strategy_quantities[symbol]
                if personal:
                    self._stage(db,stable_id('web-personal',symbol),{'symbol':symbol,'quantity':personal},kind='PERSONAL',digest=digest)
            db.execute('UPDATE owned_lots SET synced=1 WHERE user=? AND import_digest=?',(self.user,digest))
        return digest

    def import_verified(self, trades, *, client_id, broker_total, instruments, is_session, personal_lots=(), verified_empty=False):
        """Stage one explicit, account-verified launch manifest, then sync locally.

        `trades` and `personal_lots` are operator-reviewed normalized broker
        execution evidence, not raw holdings or a browser request. Existing
        ledger rows require their actual event ID. Unknown purchase close is
        retained as unknown, never replaced by fill price. The existing ledger
        must already contain the actual capital/cash history before new buys.
        """
        rows = list(trades); personal = list(personal_lots)
        if not client_id or not rows and not verified_empty:
            raise ValueError('Use explicit verified import evidence or confirmed empty strategy')
        if verified_empty and rows:
            raise ValueError('Empty strategy confirmation conflicts with trades')
        empty = not self.ledger.snapshot()['positions'] if verified_empty else None
        refs = set(); staged = []; totals = {}
        for item,kind in [(i,'IMPORT') for i in rows]+[(i,'PERSONAL') for i in personal]:
            if item.get('user') != self.user or item.get('client_id') != client_id or item.get('verified') is not True:
                raise AccountingPending('Foreign or unverified import evidence')
            inst=instruments.get(item['symbol'])
            if (inst is None or inst.symbol!=item['symbol'] or inst.exchange_segment!='NSE_EQ' or
                    item.get('segment')!='NSE_EQ' or item.get('product')!='CNC' or
                    type(item.get('security_id')) is not int or inst.security_id!=item['security_id']):
                raise AccountingPending('Unverified CNC import instrument')
            ref = item['ref']
            if ref in refs or ref=='__launch_manifest__':
                raise AccountingPending('Duplicate import reference')
            refs.add(ref)
            stamp = trade_stamp(item['exchange_time'],item['trade_timezone']); date = stamp[:10]
            if kind=='IMPORT' and not is_session(datetime.fromisoformat(date).date()):
                raise AccountingPending('Import execution not on verified session')
            event = normalize_event(ref=ref,side=item['side'],symbol=item['symbol'],quantity=item['quantity'],
                price_paise=item['price_paise'],fees=item['fees'],date=date,sector=item.get('sector'),signal_date=item.get('signal_date'),personal=kind=='PERSONAL')
            if kind=='IMPORT' and item['side']=='BUY' and not is_session(datetime.fromisoformat(event['signalDate']).date()):
                raise AccountingPending('Import signal not on verified session')
            if kind == 'PERSONAL' and (item['side']!='BUY' or item.get('existing_id')):
                raise ValueError('Personal share evidence must not be a strategy ledger entry')
            close = item.get('purchase_close')
            if close is not None:
                close = str(paise(close))  # evidence, not the EMA activation input
            staged.append((ref,event,kind,item.get('existing_id'),item['fee_final'],close,stamp))
            key=(kind,event['symbol']); totals[key]=totals.get(key,0)+(event['quantity'] if event['type']=='buy' else -event['quantity'])
        digest = stable_id('launch',self.user,client_id,sorted(staged,key=lambda r:r[0]),verified_empty)
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT DISTINCT import_digest FROM owned_lots WHERE user=? AND import_digest IS NOT NULL',(self.user,)).fetchall()
            if previous and previous != [(digest,)]:
                raise AccountingPending('Launch import already recorded; review corrections explicitly')
            if previous:
                return digest
            if verified_empty and not empty:
                raise AccountingPending('Actual strategy account is not empty')
            if any(q<0 for q in totals.values()):
                raise AccountingPending('Import includes a sale without verified owned shares')
            for symbol in {s for _,s in totals}:
                if symbol not in broker_total or sum(q for (_,s),q in totals.items() if s==symbol)>amount(broker_total[symbol]):
                    raise AccountingPending('Verified import exceeds broker holding evidence')
            if db.execute('SELECT 1 FROM owned_lots WHERE user=?',(self.user,)).fetchone():
                raise AccountingPending('Launch import must precede other allocations')
            self._stage(db,'__launch_manifest__',{},kind='IMPORT_MANIFEST',digest=digest)
            db.execute("UPDATE owned_lots SET synced=1 WHERE user=? AND kind='IMPORT_MANIFEST'",(self.user,))
            for ref,event,kind,existing,final,close,stamp in staged:
                self._stage(db,ref,event,kind=kind,existing_id=existing,final=final,digest=digest,purchase_close=close,execution_time=stamp)
                if kind=='PERSONAL':
                    db.execute('UPDATE owned_lots SET synced=1 WHERE user=? AND trade_ref=?',(self.user,ref))
        return digest

    def stage_manual_sell(self, version, item, *, client_id, is_session):
        """Explicitly verified manual completion of a terminal incomplete SELL."""
        if item.get('user')!=self.user or item.get('client_id')!=client_id or item.get('verified') is not True or item.get('side')!='SELL' or item.get('segment')!='NSE_EQ' or item.get('product')!='CNC':
            raise AccountingPending('Unverified manual completion')
        stamp=trade_stamp(item['exchange_time'],item['trade_timezone']);date=stamp[:10]; ref=item['ref']
        if not is_session(datetime.fromisoformat(date).date()):
            raise AccountingPending('Manual execution not on verified session')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('''SELECT i.body,i.state,b.filled,b.client_id FROM order_intents i JOIN broker_orders b ON i.version=b.version AND i.user=b.user WHERE i.user=? AND i.version=?''',(self.user,version)).fetchone()
            if not row:
                raise AccountingPending('Outstanding strategy exit unavailable')
            ticket,state,filled,cid=json.loads(row[0]),row[1],row[2],row[3]
            if state not in ('CANCELLED','EXPIRED','REJECTED') or cid!=client_id or ticket['side']!='SELL' or item['symbol']!=ticket['symbol'] or item.get('security_id')!=ticket['security_id'] or date<ticket['trade_date']:
                raise AccountingPending('Manual completion must match confirmed terminal strategy exit')
            event=normalize_event(ref=ref,side='SELL',symbol=item['symbol'],quantity=item['quantity'],price_paise=item['price_paise'],fees=item['fees'],date=date)
            if db.execute('SELECT 1 FROM fills WHERE user=? AND trade_ref=?',(self.user,ref)).fetchone():
                raise AccountingPending('Execution already belongs to a broker order')
            if db.execute("SELECT 1 FROM order_intents WHERE user=? AND symbol=? AND state IN ('CLAIMED','UNKNOWN','ACK','PARTIAL','CANCEL_PENDING')",(self.user,ticket['symbol'])).fetchone():
                raise AccountingPending('Another order may still execute')
            if db.execute('SELECT 1 FROM owned_lots WHERE user=? AND trade_ref=?',(self.user,ref)).fetchone():
                self._stage(db,ref,event,kind='MANUAL',version=version,existing_id=item.get('existing_id'),final=item['fee_final'],execution_time=stamp);return
            used=sum(json.loads(raw)['quantity'] for (raw,) in db.execute("SELECT event FROM owned_lots WHERE user=? AND source_version=? AND kind='MANUAL'",(self.user,version)))
            if used+event['quantity']>ticket['quantity']-filled:
                raise AccountingPending('Manual completion exceeds remaining strategy exit')
            self._stage(db,ref,event,kind='MANUAL',version=version,existing_id=item.get('existing_id'),final=item['fee_final'],execution_time=stamp)

    def link_existing(self, ref, event_id):
        """Resolve an ambiguous pending allocation with explicit owner-verified ledger ID.

        No new cash event is created here. The next local sync revalidates the
        effective event and applies only a verified charge difference.
        """
        snapshot=self.ledger.snapshot()
        current=next((r for r in snapshot['transactions'] if r['id']==event_id),None)
        if current is None:
            raise AccountingPending('Effective ledger event unavailable')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT event,synced,ledger_id,kind FROM owned_lots WHERE user=? AND trade_ref=?',(self.user,ref)).fetchone()
            if not row or row[1] or row[3] not in ('IMPORT','MANUAL','ORDER') or row[2] not in (None,event_id):
                raise AccountingPending('Pending allocation is not eligible for explicit linking')
            event=json.loads(row[0])
            if any(current.get(k)!=v for k,v in event.items() if k not in ('reference','fees')):
                raise AccountingPending('Ledger execution terms differ')
            if db.execute('SELECT 1 FROM owned_lots WHERE user=? AND ledger_id=? AND trade_ref!=?',(self.user,event_id,ref)).fetchone():
                raise AccountingPending('Ledger event already allocated')
            db.execute('UPDATE owned_lots SET ledger_id=? WHERE user=? AND trade_ref=?',(event_id,self.user,ref))

    def correct_fees(self, ref, fees):
        """Persist actual verified charges; apply through an ordinary ledger amendment."""
        fees=amount(fees)
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT event,fee_final,kind FROM owned_lots WHERE user=? AND trade_ref=?',(self.user,ref)).fetchone()
            if not row or row[2] in ('PERSONAL','IMPORT_MANIFEST'):
                raise AccountingPending('Strategy execution unavailable')
            event=json.loads(row[0])
            if row[1]:
                if event['fees']!=fees:raise AccountingPending('Final charges differ; explicit review required')
                return
            event['fees']=fees
            db.execute('UPDATE owned_lots SET event=?,fee_final=1,synced=0 WHERE user=? AND trade_ref=?',(canonical(event),self.user,ref))

    @staticmethod
    def _effective(snapshot, event, ledger_id, other_ids, other_refs):
        rows=snapshot['transactions']
        # Existing manual ledger entry is matched explicitly by ID; follow its
        # amendment chain if a prior accounting attempt committed then crashed.
        ids={ledger_id} if ledger_id else {stable_id('event',event['reference'])}
        for op in snapshot['audit']:
            if op.get('replace') in ids:ids.add(op['id'])
            if op.get('replace') in other_ids:other_ids.add(op['id'])
        matches=[row for row in rows if row['id'] in ids or row['reference'].upper()==event['reference'].upper()]
        if len(matches)>1:raise AccountingPending('Ambiguous ledger execution')
        if matches:
            if matches[0]['id'] in other_ids or matches[0]['reference'].upper() in other_refs:
                raise AccountingPending('Ledger execution already attributed elsewhere')
            return matches[0]
        if ledger_id or any(op['id'] in ids for op in snapshot['audit']):
            raise AccountingPending('Previously recorded ledger execution unavailable')
        # Do not auto-adopt a manually entered trade with an unrelated reference.
        if any(row['id'] not in other_ids and row['reference'].upper() not in other_refs and all(row.get(k)==v for k,v in event.items() if k not in ('reference','fees')) for row in rows):
            raise AccountingPending('Possible existing ledger entry; verify reference mapping')
        return None

    def sync_one(self, ref, *, attempts=3):
        """Bounded local-only retry, including uncertain commit and revision conflict."""
        for _ in range(attempts):
            with self.store._connection() as db:
                row=db.execute('SELECT event,ledger_id,synced,kind,fee_final FROM owned_lots WHERE user=? AND trade_ref=?',(self.user,ref)).fetchone()
                others=db.execute("SELECT ledger_id,event,synced FROM owned_lots WHERE user=? AND trade_ref!=? AND kind NOT IN ('PERSONAL','IMPORT_MANIFEST')",(self.user,ref)).fetchall()
            if not row:raise AccountingPending('Unknown allocated execution')
            if row[2] or row[3] in ('PERSONAL','IMPORT_MANIFEST'):return True
            raw,ledger_id,_,_,fee_final=row; event=json.loads(raw)
            others=[(i,json.loads(e),synced) for i,e,synced in others]
            other_ids={i for i,_,_ in others if i};other_refs={e['reference'].upper() for _,e,_ in others}
            snapshot=self.ledger.snapshot()
            current=self._effective(snapshot,event,ledger_id,other_ids,other_refs)
            if event['type']=='sell':
                available=sum((e['quantity'] if e['type']=='buy' else -e['quantity']) for _,e,synced in others if synced and e['symbol']==event['symbol'])
                if event['quantity']>available:
                    raise AccountingPending('Confirmed strategy ownership not yet allocated')
            if current:
                # A mapped entry may have a different manual reference. Only fees may change.
                if any(current.get(k)!=v for k,v in event.items() if k not in ('reference','fees')):
                    raise AccountingPending('Ledger execution terms differ')
                target=dict(event,reference=current['reference']); current_id=current['id']
                if current['fees']!=target['fees']:
                    if not fee_final:
                        raise AccountingPending('Existing ledger charges differ; verified charges required')
                    target_id=stable_id('fee',current_id,target['fees'])
                    op=dict(id=target_id,revision=snapshot['revision'],event=target,replace=current_id,reason='Verified execution charge correction')
                else:target_id=current_id;op=None
            else:
                target_id=stable_id('event',event['reference']);op=dict(id=target_id,revision=snapshot['revision'],event=event)
            if op:
                try:self.ledger.submit(op)
                except Exception:
                    # Never resend a broker order. Re-read ledger evidence on retry.
                    continue
            with self.store._connection() as db:
                db.execute('BEGIN IMMEDIATE')
                changed=db.execute('UPDATE owned_lots SET ledger_id=?,synced=1 WHERE user=? AND trade_ref=? AND event=?',(target_id,self.user,ref,raw)).rowcount
            if changed:return True
        raise AccountingPending('Ledger accounting pending; retry local write only')

    def sync_confirmed(self, fee_evidence, *, trade_timezone):
        """Reconcile durable fills plus trusted fee evidence, then retry local accounting.

        Mapping: exchange ref -> {'fees': integer paise, 'final': bool}.
        If a new confirmed CNC fill has no supplied fees, stage a conservative
        normal-tariff estimate. Never invent a trade timestamp. Final verified
        contract-note/DP evidence amends the original event.
        """
        with self.store._connection() as db:
            rows=db.execute("SELECT f.trade_ref,l.fee_final,f.body,i.body FROM fills f JOIN order_intents i ON i.user=f.user AND i.version=f.version LEFT JOIN owned_lots l ON f.user=l.user AND f.trade_ref=l.trade_ref WHERE f.user=?",(self.user,)).fetchall()
        missing=[]
        for ref,final,raw,ticket_raw in rows:
            evidence=fee_evidence.get(ref)
            if final == 1 and (evidence is None or not evidence.get('final')):
                continue
            try:
                if evidence is None:
                    if final is not None:continue
                    fill,ticket=json.loads(raw),json.loads(ticket_raw)
                    evidence={'fees':cnc_fee_estimate(ticket['side'],ticket['security_id'],fill['quantity'],fill['price_paise']),'final':False}
                if type(evidence['final']) is not bool:
                    raise ValueError('Explicit fee evidence required')
                if final is None:
                    self.stage_fill(ref,fees=evidence['fees'],fee_final=evidence['final'],trade_timezone=trade_timezone)
                elif evidence['final']:
                    self.correct_fees(ref,evidence['fees'])
            except (AccountingPending,ValueError,KeyError,TypeError):
                missing.append(ref)
        result=self.sync_pending()
        return {**result,'pending_evidence':sorted(missing)}

    def sync_pending(self):
        """Apply confirmed fills in exchange-time order; no broker requests."""
        with self.store._connection() as db:
            rows=db.execute('SELECT trade_ref,event,execution_time FROM owned_lots WHERE user=? AND synced=0 AND kind!=\'PERSONAL\'',(self.user,)).fetchall()
        rows.sort(key=lambda r:(r[2],json.loads(r[1])['type']!='buy',r[0]))
        failures=[]
        for ref,_,_ in rows:
            try:self.sync_one(ref)
            except Exception:failures.append(ref)
        self.release_accounted_reservations()
        return {'synced':len(rows)-len(failures),'pending':failures}

    def release_accounted_reservations(self):
        """Release only terminal BUY commitments whose complete fills are accounted."""
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            for version,filled in db.execute("SELECT i.version,b.filled FROM order_intents i JOIN broker_orders b ON i.version=b.version AND i.user=b.user WHERE i.user=? AND i.side='BUY' AND i.state IN ('FILLED','CANCELLED','EXPIRED')",(self.user,)).fetchall():
                total=db.execute('''SELECT COALESCE(SUM(f.quantity),0) FROM fills f JOIN owned_lots l ON f.user=l.user AND f.trade_ref=l.trade_ref AND l.source_version=f.version WHERE f.user=? AND f.version=? AND l.kind='ORDER' AND l.synced=1''',(self.user,version)).fetchone()[0]
                if total==filled:db.execute('UPDATE order_intents SET reserved_paise=0 WHERE user=? AND version=?',(self.user,version))

    def ownership(self, snapshot=None):
        with self.store._connection() as db:
            rows=db.execute('SELECT kind,event,synced,fee_final,ledger_id FROM owned_lots WHERE user=?',(self.user,)).fetchall()
            pending=db.execute('''SELECT DISTINCT i.symbol FROM fills f JOIN order_intents i ON f.version=i.version AND f.user=i.user LEFT JOIN owned_lots l ON f.user=l.user AND f.trade_ref=l.trade_ref WHERE f.user=? AND (l.synced IS NULL OR l.synced=0)''',(self.user,)).fetchall()
        owned={};personal={};unready={s for (s,) in pending};provisional=set()
        effective={r['id']:r for r in snapshot['transactions']} if snapshot is not None else None
        for kind,raw,synced,final,ledger_id in rows:
            if kind=='IMPORT_MANIFEST':continue
            e=json.loads(raw);s=e['symbol'];q=e['quantity']
            if kind=='PERSONAL':personal[s]=personal.get(s,0)+q;continue
            if not synced:unready.add(s)
            if synced and effective is not None:
                current=effective.get(ledger_id,{})
                if any(current.get(k)!=v for k,v in e.items() if k!='reference'):
                    unready.add(s)
            if not final:provisional.add(s)
            if e['type']=='sell' or synced:
                owned[s]=owned.get(s,0)+(q if e['type']=='buy' else -q)
        if snapshot is not None:
            actual={p['symbol']:p['quantity'] for p in snapshot['positions']}
            unready.update(s for s in set(owned)|set(actual) if owned.get(s,0)!=actual.get(s,0))
        return {'owned':owned,'personal_imported':personal,'pending_symbols':sorted(unready),'provisional_fee_symbols':sorted(provisional)}

    def closing_execution(self, order):
        """Prove actual closure from linked, synced executions and effective ledger events.

        Gross basis excludes fees and follows the ledger's proportional quantity
        convention. No claim of closure for an unallocated or partially sold lot.
        """
        if order['user']!=self.user or order['side']!='SELL' or order['state']!='FILLED':return None
        snap=self.ledger.snapshot();symbol=order['symbol']
        if any(h['symbol']==symbol for h in snap['positions']):return None
        with self.store._connection() as db:
            allocated=db.execute("SELECT ledger_id,event FROM owned_lots WHERE user=? AND source_version=? AND kind='ORDER' AND synced=1",(self.user,order['version'])).fetchall()
        ids={key for key,_ in allocated}
        if None in ids or not ids or len(ids)!=len(allocated):return None
        q=basis=removed=proceeds=filled=0;matched=set()
        for row in snap['transactions']:
            if row.get('symbol')!=symbol:continue
            n=row['quantity'];price=row['price']
            if row['type']=='buy':q+=n;basis+=n*price
            elif row['type']=='sell':
                if n>q or q<=0:return None
                gross=(basis*n+q//2)//q;basis-=gross;q-=n
                if row['id'] in ids:matched.add(row['id']);removed+=gross;proceeds+=n*price;filled+=n
        if q or matched!=ids or filled!=order['quantity'] or filled!=order['filled']:return None
        return dict(position_closed=True,open_quantity=0,filled=filled,trade_value_paise=proceeds,
                    entry_price=format(Decimal(removed)/Decimal(filled)/100,'.2f'),gross_realized_paise=proceeds-removed)

    def proposed_cash_allocation(self, snapshot, eligible, orders):
        """Verified broker cash which the configured budget may earmark.

        The preference authorizes a total contributed-capital ceiling. Do not
        replenish investment losses or count an existing ledger balance again.
        A preview does not write the actual ledger or move money at Dhan.
        """
        from .execution import OPEN
        config=self.store.settings()['capital_paise']
        cash=snapshot['cash'];capital=snapshot['netCapital']
        broker=eligible['eligible_broker_cash_paise']
        if (self.store.product_mode()!='CNC' or self.store.settings()['mode']=='Paused'
                or type(config) is not int or type(broker) is not int
                or eligible['eligible_strategy_cash_paise']!=cash
                or type(capital) is not int or capital<0
                or any(r['state'] in OPEN for r in orders)):
            return 0
        return max(0,min(config-capital,config-cash,
                         broker-eligible['reserved_buy_paise']-cash))

    def record_prepared_cash_allocation(self, now):
        """Record real cash earmarked from a fresh, authorized preparation.

        This is an actual strategy capital contribution, not a Dhan transfer.
        Never called by a locked preview. Optimistic ledger revision prevents
        replay/double accounting; all BUY sizing is recollected after the write.
        """
        from .execution import cnc_authorization, OPEN
        from .tickets import TRINITY_REFERENCE_MAX_AGE_SECONDS
        now=self._clock(now)
        with self.store.setup_lock(), self.store.credential_lock():
            if not cnc_authorization(self.store)['enabled']:
                raise AccountingPending('Live cash allocation not authorized')
            view=self.view(now);increment=view.get('proposed_allocation_paise',0)
            # Allocation is independent of whether a whole share is
            # affordable. A valid current saved preparation is still required.
            if not increment or view.get('reason') is not None or not view.get('observed_at'):
                return False
            observed=datetime.fromisoformat(view['observed_at'])
            if not 0<=(now-observed).total_seconds()<=TRINITY_REFERENCE_MAX_AGE_SECONDS:
                raise AccountingPending('Cash allocation observation expired')
            snap=self.ledger.snapshot();cap=self.store.settings()['capital_paise']
            if (snap['revision']!=view['ledger_revision'] or type(cap) is not int
                    or increment>cap-snap['netCapital'] or increment>cap-snap['cash']
                    or not view.get('accounting',{}).get('import_confirmed')
                    or self.ownership(snap)['pending_symbols']
                    or any(r['state'] in OPEN for r in self.orders())):
                raise AccountingPending('Allocation or ledger changed; prepare again')
            day=now.date().isoformat()
            key=stable_id('cash-allocation',self.user,day,snap['revision'],increment)
            event=dict(type='deposit' if snap['funded'] else 'capital',date=day,
                       amount=increment,reference=key)
            self.ledger.submit(dict(id=key,revision=snap['revision'],event=event))
            return True

    def eligibility(self, *, broker_cash, strategy_cash, broker_delivery, personal_quantity,
                    external_reserved=0, open_buys=None, open_sells=()):
        """Only normalized independently verified eligible cash/delivery evidence.

        A generic Dhan available balance is NOT eligible cash. Unverified cash
        remains None. Current personal allocation must be verified separately.
        No inferred personal holdings, collateral, sale proceeds or BTST credit.
        """
        snap=self.ledger.snapshot();own=self.ownership(snap);sellable={}
        for pos in snap['positions']:
            s=pos['symbol']
            if s in own['pending_symbols'] or s not in broker_delivery or s not in personal_quantity:continue
            try:
                q=amount(personal_quantity[s])
                if q<own['personal_imported'].get(s,0):
                    continue  # retained personal lots require explicit reconciliation
                available=delivery_quantity(broker_delivery[s])
            except (KeyError,TypeError,ValueError):
                continue
            sellable[s]=max(0,min(pos['quantity'],own['owned'].get(s,0),available-q))
        # Provisional charges on a fully closed trade make its net-loss streak
        # uncertain. Do not size new BUYs from that unverified loss history.
        reconciled=not own['pending_symbols'] and all(own['owned'].get(p['symbol'],0)==p['quantity'] for p in snap['positions'])
        with self.store._connection() as db:
            imported=bool(db.execute("SELECT 1 FROM owned_lots WHERE user=? AND kind='IMPORT_MANIFEST'",(self.user,)).fetchone())
            provisional=[json.loads(raw) for (raw,) in db.execute("SELECT event FROM owned_lots WHERE user=? AND fee_final=0 AND kind NOT IN ('PERSONAL','IMPORT_MANIFEST')",(self.user,))]
        uncertain=uncertain_closed_sign(snap,provisional)
        return dict(eligible_strategy_cash_paise=None if uncertain or not reconciled or not imported or strategy_cash is None else amount(strategy_cash),
                    eligible_broker_cash_paise=None if broker_cash is None else amount(broker_cash),
                    reserved_buy_paise=amount(external_reserved),open_buys=dict(open_buys or {}),
                    open_sells=set(open_sells),verified_sellable=sellable)
