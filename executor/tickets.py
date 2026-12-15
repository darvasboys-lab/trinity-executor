"""Phase 05 offline sizing core: no broker calls, approval writes or order sends."""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from .instruments import tick_price, validate_tick_price
from .strategy import STRATEGY

IST = ZoneInfo('Asia/Kolkata')


@dataclass(frozen=True)
class Quote:
    security_id: int
    segment: str
    source: str
    price: str
    trade_at: datetime | None
    received_at: datetime
    upper_circuit: str | None = None
    reference_at: datetime | None = None  # Trinity provider/bar time; never exchange trade time


def paise(value):
    try:
        p = Decimal(str(value))*100
        if not p.is_finite() or p<=0 or p!=p.to_integral_value():
            raise ValueError
        return int(p)
    except (InvalidOperation,ValueError,TypeError):
        raise ValueError('Invalid price in paise') from None


def amount(value):
    if type(value) is not int or value<0:
        raise ValueError('Invalid cash or quantity')
    return value


def aware(value):
    return isinstance(value,datetime) and value.tzinfo is not None and value.utcoffset() is not None


TRINITY_PRICE_SOURCES = ('Trinity:Yahoo Finance','Trinity:Google Finance')
# Match the existing Trinity open-session reference acceptance window.
TRINITY_REFERENCE_MAX_AGE_SECONDS = 180


def verified_price(instrument, quote, now, max_age_seconds):
    if quote is not None and quote.source in TRINITY_PRICE_SOURCES:
        if (quote.segment!='NSE_EQ' or instrument.exchange_segment!='NSE_EQ'
                or quote.security_id!=instrument.security_id or quote.trade_at is not None
                or not aware(quote.reference_at) or not aware(quote.received_at) or not aware(now)):
            raise ValueError('Invalid Trinity reference evidence')
        at=now.astimezone(IST);ref=quote.reference_at.astimezone(IST);received=quote.received_at.astimezone(IST)
        cap=min(TRINITY_REFERENCE_MAX_AGE_SECONDS,max_age_seconds)
        if (ref.date()!=at.date() or not time(9,15)<=ref.time()<time(15,30)
                or not time(9,15)<=at.time()<time(15,30)
                or ref>received or received>at
                or not 0<=(at-ref).total_seconds()<=cap
                or not 0<=(at-received).total_seconds()<=cap):
            raise ValueError('Stale or wrong-session Trinity reference')
        return Decimal(paise(quote.price))/100
    if (quote is None or quote.source!='Dhan' or quote.segment!='NSE_EQ'
            or instrument.exchange_segment!='NSE_EQ' or quote.security_id!=instrument.security_id
            or not aware(quote.trade_at) or not aware(quote.received_at)):
        raise ValueError('Executable Dhan quote unavailable')
    traded,received=quote.trade_at.astimezone(IST),quote.received_at.astimezone(IST)
    if (traded.date()!=now.date() or traded.time()<time(9,15)
            or traded>received+timedelta(seconds=3) or received>now
            or (now-received).total_seconds()>min(5,max_age_seconds)):
        raise ValueError('Stale or wrong-session Dhan quote')
    return Decimal(paise(quote.price))/100


def ticket_version(ticket):
    terms={k:ticket[k] for k in ('user','strategy','signal_date','trade_date','symbol','sector',
           'security_id','side','product','quantity','limit_price','fee_reserve_paise','order_type','reference_cmp')}
    return sha256(json.dumps(terms,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def affordable(budget, limit, fee):
    """Fee callback must be a nonnegative, monotone total charge estimate in paise."""
    lo,hi=0,budget//limit
    while lo<hi:
        q=(lo+hi+1)//2
        if q*limit+amount(fee(q))<=budget:
            lo=q
        else:
            hi=q-1
    return lo


def prepare_tickets(plan, *, user, now, mode, instruments, quotes, max_quote_age_seconds,
                    eligible_strategy_cash_paise, eligible_broker_cash_paise,
                    reserved_buy_paise, open_buys, open_sells, verified_sellable, fee_reserve,
                    product='CNC', mtf_margin_bps=None, mtf_cash_cap_paise=None,
                    mtf_sellable=None, mtf_fee_reserve=None, indicative_quotes=None,
                    allocated_capital_paise=None, proposed_allocation_paise=0,
                    external_reserved_paise=0):
    """Consume a trusted Phase 04 plan and separately verified per-account inputs.

    Cash inputs are eligible CNC cash BEFORE the supplied open-order reservations;
    do not pass collateral/nominal trading balance or projected sale proceeds.
    open_buys maps outstanding symbols to sectors. open_sells contains symbols
    whose SELL may still execute. verified_sellable excludes all personal shares,
    blocked shares and unavailable delivery quantities. These inputs must later
    come from the actual broker/ownership journal, not a browser request.
    """
    if user not in ('udit','aman') or mode not in ('Manual Approval','Automatic','Paused'):
        raise ValueError('Invalid account or mode')
    if not aware(now) or type(max_quote_age_seconds) is not int or max_quote_age_seconds<=0:
        raise ValueError('Explicit clock and quote age required')
    if product not in ('CNC','MTF'):raise ValueError('Unknown product')
    now=now.astimezone(IST)
    if (plan['strategy']!=STRATEGY or plan['trade_date']!=now.date().isoformat()
            or plan['signal_date']>=plan['trade_date'] or not time(15,10)<=now.time()<time(15,25)):
        raise ValueError('No current session ticket window')
    held=plan['holdings'];cash=amount(plan['cash_paise']);reserved=amount(reserved_buy_paise)
    prices={};reasons={};tickets=[]
    symbols={h['symbol'] for h in held};sectors={h['sector'].casefold() for h in held}
    for item in [*held,*plan.get('recommendation_candidates',plan['buy_candidates'])]:
        s=item['symbol']
        try:
            inst=instruments[s]
            if inst.symbol!=s:
                raise ValueError('Instrument mismatch')
            q=quotes.get(s)
            if product=='MTF' and q is not None and q.source in TRINITY_PRICE_SOURCES:
                raise ValueError('Trinity reference pricing is CNC only')
            prices[s]=verified_price(inst,q,now,max_quote_age_seconds)
        except (KeyError,ValueError,TypeError,InvalidOperation):
            q=(indicative_quotes or {}).get(s)
            reasons[s]=(f"Indicative only: ₹{q['price']} · {q['source']} · {q['quoteAt']}; not executable" if q else 'Verified executable quote/instrument unavailable')
    equity=cash+sum(amount(h['quantity'])*paise(prices[h['symbol']]) for h in held) if all(h['symbol'] in prices for h in held) else None
    allocation=None if allocated_capital_paise is None else amount(allocated_capital_paise)
    extra=amount(proposed_allocation_paise)
    external=amount(external_reserved_paise)
    if external>reserved:raise ValueError('External reservation exceeds total')
    own_reserved=reserved-external
    if extra and (product!='CNC' or allocation is None or eligible_strategy_cash_paise!=cash
                  or eligible_broker_cash_paise is None or cash+extra>allocation
                  or extra>max(0,amount(eligible_broker_cash_paise)-external-cash)):
        raise ValueError('Invalid proposed broker-funded allocation')
    sizing_cash=cash+extra
    available=None
    if eligible_strategy_cash_paise is not None and eligible_broker_cash_paise is not None:
        # External broker orders consume broker cash; durable strategy
        # reservations consume both balances. Never subtract either twice.
        available=max(0,min(sizing_cash,amount(eligible_strategy_cash_paise)+extra,
                            max(0,amount(eligible_broker_cash_paise)-external))-own_reserved)
    if product=='MTF':
        # No collateral or assumed leverage. Full notional reserved even when
        # independently reviewed margin is lower; offline MTF preview only.
        available=min(available,amount(mtf_cash_cap_paise)) if available is not None and mtf_cash_cap_paise is not None and callable(mtf_fee_reserve) else None
        verified_sellable=mtf_sellable or {}  # never use CNC delivery for MTF SELL
        if callable(mtf_fee_reserve):fee_reserve=mtf_fee_reserve
    # A verified proposed contribution affects preview sizing, never actual
    # ledger equity. Existing holdings and strategy reservations occupy budget.
    sizing_equity=None if equity is None else equity+extra
    if allocation is not None and sizing_equity is not None:
        sizing_equity=min(sizing_equity,allocation)
        # Size each slot against broker-backed equity, not an unfunded
        # portion of recorded ledger cash. Existing marked holdings remain
        # equity. Own reservations constrain remaining spend separately;
        # do not subtract them twice from the per-slot sizing basis.
        if eligible_strategy_cash_paise is not None and eligible_broker_cash_paise is not None:
            backed_cash=min(sizing_cash,amount(eligible_strategy_cash_paise)+extra,
                            max(0,amount(eligible_broker_cash_paise)-external))
            sizing_equity=min(sizing_equity,equity-cash+backed_cash)
    if allocation is not None and available is not None and equity is not None:
        available=min(available,max(0,allocation-(equity-cash)-own_reserved))
    initial_available=available

    def make(item,side,quantity,limit,fee):
        result=dict(user=user,strategy=STRATEGY,signal_date=plan['signal_date'],trade_date=plan['trade_date'],
                    symbol=item['symbol'],sector=item['sector'],security_id=instruments[item['symbol']].security_id,
                    side=side,product=product,quantity=quantity,limit_price=limit,fee_reserve_paise=fee,
                    order_type='LIMIT' if side=='BUY' else 'MARKET',reference_cmp=format(prices[item['symbol']],'f'),
                    exit_reason=item.get('reason') if side=='SELL' else None,
                    mode=mode,ledger_revision=plan['ledger_revision'])
        q=quotes[item['symbol']]
        if q.source in TRINITY_PRICE_SOURCES:
            result.update(quote_source=q.source,quote_reference_at=q.reference_at.isoformat(),quote_received_at=q.received_at.isoformat(),quote_time_kind='provider_reference_not_exchange_trade')
        return {**result,'version':ticket_version(result)}

    def limit_for(s,side):
        inst=instruments[s]
        v=Decimal(tick_price(prices[s]*Decimal('1.02'),inst.tick_size,'BUY'))
        upper=quotes[s].upper_circuit
        if upper is not None:
            cap=Decimal(str(upper))
            if not cap.is_finite() or cap<=0 or cap<prices[s]:
                raise ValueError('Invalid upper circuit evidence')
            v=min(v,Decimal(tick_price(cap,inst.tick_size,'SELL')))
            if v<prices[s]:raise ValueError('No valid marketable tick within upper circuit')
        return validate_tick_price(format(v,'f'),inst.tick_size)

    if mode!='Paused':
        for h in held:
            s=h['symbol']
            if h['action']!='SELL':
                continue
            if product=='MTF' and not callable(mtf_fee_reserve):
                reasons[s]='Verified MTF charges unavailable';continue
            if s in open_sells:
                reasons[s]='Outstanding SELL still committed'
                continue
            if s not in prices or s not in verified_sellable:
                reasons[s]='Verified sellable ownership or quote unavailable'
                continue
            q=min(amount(h['quantity']),amount(verified_sellable[s]))
            if q==0:
                reasons[s]='No eligible strategy shares'
                continue
            tickets.append(make(h,'SELL',q,None,amount(fee_reserve('SELL',instruments[s].security_id,q,paise(prices[s])))))
        slots=max(0,amount(plan['vacancies'])-sum(s not in symbols for s in open_buys))
        sectors.update(sector.casefold() for sector in open_buys.values())
        symbols.update(open_buys)
        denominator=plan['risk'].get('denominator')
        for c in plan['buy_candidates']:
            s,sector=c['symbol'],c['sector'].casefold()
            if slots==0 or s in symbols or sector in sectors:
                reasons[s]='Slot, symbol or sector already committed'
                continue
            if product=='MTF':
                margin=(mtf_margin_bps or {}).get(s)
                if type(margin) is not int or not 0<margin<=10000:
                    reasons[s]='Verified MTF scrip eligibility/margin unavailable';continue
            if not plan['funded'] and not extra:
                reasons[s]='Awaiting verified Dhan cash allocation';continue
            if not plan['risk']['known'] or denominator not in (3,6):
                reasons[s]='Verified sizing risk unavailable';continue
            if sizing_cash==0:
                reasons[s]='No allocated strategy cash available';continue
            if available is None:
                reasons[s]='Verified eligible cash unavailable';continue
            if available==0:
                reasons[s]='Insufficient eligible cash or configured allocation after reservations';continue
            if s not in prices:
                reasons.setdefault(s,'Verified executable quote unavailable');continue
            if equity is None:
                reasons[s]='Verified equity unavailable';continue
            try:limit=limit_for(s,'BUY')
            except (ValueError,InvalidOperation):
                reasons[s]='Invalid upper circuit or limit evidence';continue
            p=paise(limit);sid=instruments[s].security_id
            budget=min(sizing_equity//denominator,available)
            q=affordable(budget,p,lambda n:fee_reserve('BUY',sid,n,p))
            if not q:
                reasons[s]='Insufficient eligible cash after fees/reservations'
                continue
            fee=amount(fee_reserve('BUY',sid,q,p));cost=q*p+fee
            if cost>budget:
                raise ValueError('Fee estimate exceeds budget')
            tickets.append(make(c,'BUY',q,limit,fee));available-=cost;slots-=1
            symbols.add(s);sectors.add(sector)
    else:
        reasons['account']='Paused; no new tickets'
    if not plan['funded'] and not held and mode!='Paused' and not extra:
        reasons['account']='Awaiting capital — no verified cash allocation; no orders'
    # Display decisions separately from order intents. Zero quantity never
    # creates a ticket or approval. A missing/stale price is not a live CMP.
    by_symbol={t['symbol']:t for t in tickets if t['side']=='BUY'}
    denominator=plan['risk'].get('denominator')
    intended=allocation if allocation is not None else equity
    recommendations=[]
    for c in plan.get('recommendation_candidates',plan['buy_candidates']):
        s=c['symbol'];t=by_symbol.get(s);q=quotes.get(s)
        recommendations.append(dict(symbol=s,sector=c['sector'],priority=c.get('priority'),
            action='BUY',reference_cmp=format(prices[s],'f') if s in prices else None,
            quote_source=q.source if s in prices and q is not None else None,
            intended_allocation_paise=intended//denominator if intended is not None and denominator in (3,6) and plan['risk']['known'] else None,
            effective_allocation_paise=sizing_equity//denominator if sizing_equity is not None and denominator in (3,6) and plan['risk']['known'] else None,
            quantity=t['quantity'] if t else 0,
            reason=None if t else ('Paused' if mode=='Paused' else reasons.get(s,'Already processed or committed this session'))))
    return dict(user=user,trade_date=plan['trade_date'],signal_date=plan['signal_date'],equity_paise=equity,
                ledger_revision=plan['ledger_revision'],adjustedSymbols=list(plan.get('adjustedSymbols',[])),
                strategy_ledger_cash_paise=cash,
                broker_cash_cap_paise=eligible_broker_cash_paise,sizing_equity_paise=sizing_equity,
                proposed_allocation_paise=extra,allocated_capital_paise=allocation,
                eligible_buy_cash_paise=initial_available,remaining_buy_cash_paise=available,
                recommendations=recommendations,tickets=tickets,reasons=reasons,preview_only=True)


class TicketConflict(ValueError):
    """Current ticket terms or settings changed; obtain a fresh preview."""


class TicketJournal:
    """One journal in the existing account SQLite file, no broker side effects."""

    def __init__(self, store):
        self.store = store
        self.user = store.db.parent.name
        if self.user not in ('udit', 'aman'):
            raise ValueError('Unknown account')
        with store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS daily_plans (
                user TEXT NOT NULL, session_date TEXT NOT NULL,
                observed_at TEXT NOT NULL, settings_generation INTEGER NOT NULL,
                ledger_revision INTEGER NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY(user, session_date))''')
            db.execute('''CREATE TABLE IF NOT EXISTS order_intents (
                user TEXT NOT NULL, session_date TEXT NOT NULL,
                side TEXT NOT NULL CHECK(side IN ('BUY','SELL')), symbol TEXT NOT NULL,
                sequence INTEGER NOT NULL, version TEXT NOT NULL UNIQUE,
                settings_generation INTEGER NOT NULL, body TEXT NOT NULL,
                reserved_paise INTEGER NOT NULL CHECK(reserved_paise>=0),
                state TEXT NOT NULL, approved_at TEXT,
                PRIMARY KEY(user,session_date,side,symbol))''')

    @staticmethod
    def _settings(db):
        return db.execute('SELECT mode, settings_generation FROM preferences WHERE id=1').fetchone()

    def context(self):
        with self.store._connection() as db:
            mode, generation = self._settings(db)
        return {'mode':mode, 'settings_generation':generation}

    @staticmethod
    def _clock(now):
        if not aware(now):
            raise ValueError('Explicit timezone required')
        return now.astimezone(IST)

    @staticmethod
    def _window(now):
        return time(15,10) <= now.time() < time(15,25)

    def _view(self, db, now):
        mode, generation = self._settings(db)
        session = now.date().isoformat()
        saved = db.execute('SELECT observed_at,settings_generation,body FROM daily_plans WHERE user=? AND session_date=?',
                           (self.user,session)).fetchone()
        product=db.execute('SELECT product_mode FROM preferences WHERE id=1').fetchone()[0]
        base = {'user':self.user,'trade_date':session,'mode':mode,'product':product,'preview_only':True,
                'tickets':[], 'reserved_buy_paise':0, 'actionable':False}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='broker_orders'").fetchone():
            base['orders']=[dict(version=v,symbol=json.loads(raw)['symbol'],side=json.loads(raw)['side'],quantity=json.loads(raw)['quantity'],state=state,order_ref=oid or corr,filled=n,cancel_state=cs,alert_sent=bool(a),alert_error=bool(e),reason=r,product=json.loads(raw).get('product','CNC'),order_type=json.loads(raw).get('order_type','LIMIT'),limit_price=json.loads(raw).get('limit_price'),reference_cmp=json.loads(raw).get('reference_cmp')) for v,raw,state,oid,corr,n,cs,a,e,r in db.execute("SELECT i.version,i.body,i.state,b.order_id,b.correlation,b.filled,b.cancel_state,b.alert_sent,b.alert_error,b.reason FROM order_intents i JOIN broker_orders b ON i.version=b.version WHERE i.user=? AND (i.session_date=? OR i.state IN ('CLAIMED','UNKNOWN','ACK','PARTIAL','CANCEL_PENDING'))",(self.user,session))]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owned_lots'").fetchone():
            allocations=db.execute("SELECT kind,event,fee_final,synced FROM owned_lots WHERE user=? AND kind NOT IN ('PERSONAL','IMPORT_MANIFEST')",(self.user,)).fetchall()
            unallocated=db.execute('SELECT COUNT(*) FROM fills f LEFT JOIN owned_lots l ON f.user=l.user AND f.trade_ref=l.trade_ref WHERE f.user=? AND l.trade_ref IS NULL',(self.user,)).fetchone()[0]
            base['accounting']={'pending_count':unallocated+sum(not r[3] for r in allocations),
                                'provisional_fee_symbols':sorted({json.loads(r[1])['symbol'] for r in allocations if not r[2]}),
                                'import_confirmed':bool(db.execute("SELECT 1 FROM owned_lots WHERE user=? AND kind='IMPORT_MANIFEST'",(self.user,)).fetchone()) and all(r[3] for r in allocations if r[0]=='IMPORT')}
        if not saved:
            return {**base,'reason':'No current ticket plan'}
        stamp, old_generation, body = saved
        plan = json.loads(body)
        current = self._window(now) and generation==old_generation and mode!='Paused'
        rows = db.execute('SELECT body,version,state,approved_at,reserved_paise,settings_generation FROM order_intents WHERE user=? AND session_date=? ORDER BY CASE side WHEN \'SELL\' THEN 0 ELSE 1 END,symbol',
                          (self.user,session)).fetchall()
        tickets=[]; reserved=0
        for raw, version, state, approved_at, cost, epoch in rows:
            if state not in ('PREVIEW','APPROVED'):
                continue
            valid = current and epoch==generation
            tickets.append({**json.loads(raw),'version':version,'state':state if valid else 'EXPIRED',
                            'approved_at':approved_at if valid else None})
            if valid:
                reserved+=cost
        # Display the durable ticket quantity, including retained approvals.
        current_buy={t['symbol']:t for t in tickets if t['side']=='BUY' and t['state'] in ('PREVIEW','APPROVED')}
        recs=[]
        for rec in plan.get('recommendations',[]):
            t=current_buy.get(rec['symbol'])
            recs.append({**rec,'quantity':t['quantity'] if t else 0,
                         'reason':None if t else rec.get('reason') or ('Ticket window closed or settings changed' if not current else 'No current unsubmitted ticket')})
        return {**plan,**base,'recommendations':recs,'observed_at':stamp,'tickets':tickets,'reserved_buy_paise':reserved,
                'actionable':current and mode=='Manual Approval' and product=='CNC' and bool(tickets),
                'reason':None if current else 'Ticket window closed, paused or settings changed'}

    def view(self, now):
        now=self._clock(now)
        with self.store._connection() as db:
            db.execute('BEGIN')
            return self._view(db,now)

    def _execution_commitments(self, db, plan, inputs):
        """Combine external commitments with our durable journal, once.

        Inputs describe external reservations only. Claim/fill reservations
        remain until Phase 07 confirms accounting. Never replace a claimed row.
        """
        session=plan['trade_date'];inputs=dict(inputs);plan=dict(plan)
        open_buys=dict(inputs['open_buys']);open_sells=set(inputs['open_sells'])
        reserved=amount(inputs['reserved_buy_paise']);excluded=set()
        for day,raw,state,cost in db.execute("SELECT session_date,body,state,reserved_paise FROM order_intents WHERE user=? AND state NOT IN ('PREVIEW','APPROVED','WITHDRAWN')",(self.user,)):
            t=json.loads(raw);symbol=t['symbol'];side=t['side']
            if day==session:excluded.add((side,symbol))
            if state in ('CLAIMED','UNKNOWN','ACK','PARTIAL','CANCEL_PENDING') or (side=='BUY' and state in ('FILLED','CANCELLED','EXPIRED') and cost>0):
                if side=='BUY':open_buys[symbol]=t['sector']
                else:open_sells.add(symbol)
            if side=='BUY' and state in ('CLAIMED','UNKNOWN','ACK','PARTIAL','CANCEL_PENDING','FILLED','CANCELLED','EXPIRED'):
                reserved+=cost
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owned_lots'").fetchone():
            open_sells.update(s for (s,) in db.execute("SELECT DISTINCT i.symbol FROM fills f JOIN order_intents i ON f.version=i.version AND f.user=i.user LEFT JOIN owned_lots l ON f.user=l.user AND f.trade_ref=l.trade_ref WHERE f.user=? AND i.side='SELL' AND (l.synced IS NULL OR l.synced=0)",(self.user,)))
        plan['recommendation_candidates']=list(plan['buy_candidates'])
        plan['buy_candidates']=[c for c in plan['buy_candidates'] if ('BUY',c['symbol']) not in excluded]
        open_sells.update(s for side,s in excluded if side=='SELL')
        inputs.update(open_buys=open_buys,open_sells=open_sells,reserved_buy_paise=reserved)
        return plan,inputs

    def execution_commitments(self, plan, inputs):
        with self.store._connection() as db:
            db.execute('BEGIN')
            return self._execution_commitments(db,plan,inputs)

    def prepare(self, plan, *, now, observed_at, settings_generation, **inputs):
        """Atomic replacement of unsubmitted batch; all inputs are trusted local evidence.

        Fetch network/ledger inputs BEFORE this call. Fee callback is pure.
        External reservations describe existing broker commitments, not this preview.
        Repeated workers replace the same batch, never add another reservation.
        Phase 06 will reconcile claimed/submitted rows; never replace those here.
        """
        import re
        now=self._clock(now); observed_at=self._clock(observed_at)
        if not self._window(now) or observed_at.date()!=now.date() or observed_at>now:
            raise TicketConflict('No current ticket observation')
        if (now-observed_at).total_seconds()>inputs['max_quote_age_seconds']:
            raise TicketConflict('Ticket inputs too old')
        session=now.date().isoformat(); stamp=observed_at.isoformat(timespec='microseconds')
        revision=amount(plan['ledger_revision'])
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            mode,generation=self._settings(db)
            if generation!=settings_generation:
                raise TicketConflict('Settings changed; refresh ticket inputs')
            old=db.execute('SELECT observed_at,settings_generation,ledger_revision FROM daily_plans WHERE user=? AND session_date=?',
                           (self.user,session)).fetchone()
            if old and (stamp<old[0] or revision<old[2]):
                raise TicketConflict('Older ticket evidence')
            if old and stamp==old[0]:
                if generation!=old[1] or revision!=old[2]:
                    raise TicketConflict('Refresh ticket evidence')
                return self._view(db,now)
            plan,inputs=self._execution_commitments(db,plan,inputs)
            product=db.execute('SELECT product_mode FROM preferences WHERE id=1').fetchone()[0]
            allocation=db.execute('SELECT capital_paise FROM preferences WHERE id=1').fetchone()[0]
            result=prepare_tickets(plan,user=self.user,now=now,mode=mode,product=product,
                                   allocated_capital_paise=allocation,**inputs)
            existing={(side,symbol):(sequence,version,epoch,json.loads(raw),state,approved)
                      for side,symbol,sequence,version,epoch,raw,state,approved in db.execute(
                          'SELECT side,symbol,sequence,version,settings_generation,body,state,approved_at FROM order_intents WHERE user=? AND session_date=?',(self.user,session))}
            db.execute("UPDATE order_intents SET state='WITHDRAWN',approved_at=NULL,reserved_paise=0 WHERE user=? AND session_date=? AND state IN ('PREVIEW','APPROVED','WITHDRAWN')",(self.user,session))
            keys=set()
            batch=result.pop('tickets')
            slack=(result['remaining_buy_cash_paise'] or 0)
            for ticket in batch:
                side,symbol=ticket['side'],ticket['symbol']
                if not re.fullmatch(r'[A-Z0-9][A-Z0-9&._-]{0,39}',symbol) or (side,symbol) in keys:
                    raise ValueError('Invalid or duplicate business symbol')
                keys.add((side,symbol))
                terms=ticket.pop('version')
                ticket['terms_version']=terms
                prev=existing.get((side,symbol))
                # A manual approval authorizes its original cap and a <=2%
                # price envelope, not a silent expansion of quantity or cash.
                # Keep the original approval during ordinary price drift; claim
                # recomputes final terms and applies the envelope transactionally.
                if prev and mode=='Manual Approval' and prev[2]==generation and prev[4]=='APPROVED':
                    original=prev[3]
                    fixed=('user','strategy','signal_date','trade_date','symbol','sector','security_id','side','product','order_type','mode','ledger_revision')
                    drift=abs(Decimal(ticket['limit_price'])/Decimal(original['limit_price'])-1) if side=='BUY' and original.get('order_type')=='LIMIT' else Decimal(0)
                    proposed=ticket['quantity']*paise(ticket['limit_price'])+ticket['fee_reserve_paise'] if side=='BUY' else 0
                    original_cost=original['quantity']*paise(original['limit_price'])+original['fee_reserve_paise'] if side=='BUY' else 0
                    if drift<=Decimal('0.02') and original_cost-proposed<=slack and all(ticket.get(k)==original.get(k) for k in fixed):
                        slack-=original_cost-proposed
                        ticket=original;terms=original['terms_version']
                same=prev and prev[2]==generation and prev[3]==ticket and prev[4] in ('PREVIEW','APPROVED')
                seq=prev[0] if same else (prev[0]+1 if prev else 1)
                version=prev[1] if same else sha256(f'{terms}:{generation}:{seq}'.encode()).hexdigest()
                state,approved=(prev[4],prev[5]) if same else ('PREVIEW',None)
                cost=ticket['quantity']*paise(ticket['limit_price'])+ticket['fee_reserve_paise'] if side=='BUY' else 0
                db.execute('''INSERT INTO order_intents VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(user,session_date,side,symbol) DO UPDATE SET sequence=excluded.sequence,
                    version=excluded.version,settings_generation=excluded.settings_generation,body=excluded.body,
                    reserved_paise=excluded.reserved_paise,state=excluded.state,approved_at=excluded.approved_at
                    WHERE order_intents.state IN ('PREVIEW','APPROVED','WITHDRAWN')''',
                    (self.user,session,side,symbol,seq,version,generation,json.dumps(ticket,sort_keys=True),cost,state,approved))
            if result['remaining_buy_cash_paise'] is not None:result['remaining_buy_cash_paise']=slack
            db.execute('''INSERT INTO daily_plans VALUES (?,?,?,?,?,?) ON CONFLICT(user,session_date)
                DO UPDATE SET observed_at=excluded.observed_at,settings_generation=excluded.settings_generation,
                ledger_revision=excluded.ledger_revision,body=excluded.body''',
                (self.user,session,stamp,generation,revision,json.dumps(result,sort_keys=True,allow_nan=False)))
            return self._view(db,now)

    def approve(self, version, now):
        now=self._clock(now)
        if not self._window(now):
            raise TicketConflict('Ticket approval window closed')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            mode,generation=self._settings(db)
            if mode!='Manual Approval':
                raise TicketConflict('Manual approval mode required')
            row=db.execute('SELECT state,approved_at FROM order_intents WHERE user=? AND session_date=? AND version=? AND settings_generation=?',
                           (self.user,now.date().isoformat(),version,generation)).fetchone()
            if not row or row[0] not in ('PREVIEW','APPROVED'):
                raise TicketConflict('Ticket changed or expired')
            stamp=row[1] or now.isoformat(timespec='microseconds')
            db.execute("UPDATE order_intents SET state='APPROVED',approved_at=? WHERE user=? AND version=?",(stamp,self.user,version))
            return {'version':version,'state':'APPROVED','approved_at':stamp,'preview_only':True}


def prepare_current(journal, active_app, accounts, *, collect_inputs, clock):
    """Internal scheduled entry point. No browser-supplied data, no sends.

    collect_inputs(user, plan) supplies verified Dhan/ownership/cash evidence
    and observed_at, with no network activity inside the journal transaction.
    Re-read the actual ledger/feed after collecting data; discard changed plan.
    """
    from .trinity_source import load_plan
    context=journal.context()
    before=journal._clock(clock())
    if not journal._window(before):
        raise TicketConflict('No current ticket window')
    session=before.date().isoformat()
    plan=load_plan(active_app,accounts,journal.user,session)
    inputs=dict(collect_inputs(journal.user,plan))
    if load_plan(active_app,accounts,journal.user,session)!=plan:
        raise TicketConflict('Actual portfolio or verified signal changed')
    return journal.prepare(plan,now=clock(),settings_generation=context['settings_generation'],**inputs)


def normalize_dhan_quotes(snapshot, instruments, *, trade_timezone):
    """Normalize full-quote evidence, never synthesize an exchange timestamp.

    The timezone of Dhan's offset-less last_trade_time must be verified in
    staging and explicitly configured by the operator. Missing rows stay missing.
    """
    if trade_timezone not in ('Asia/Kolkata','UTC'):
        raise ValueError('Verified broker timestamp timezone required')
    if snapshot.get('segment')!='NSE_EQ':
        raise ValueError('Unexpected quote segment')
    received=datetime.fromisoformat(snapshot['received_at'])
    if not aware(received):
        raise ValueError('Missing quote receipt offset')
    rows=snapshot['quotes']; zone=ZoneInfo(trade_timezone)
    out={}
    for symbol,inst in instruments.items():
        try:
            row=rows[str(inst.security_id)]
            stamp=datetime.strptime(row['last_trade_time'],'%d/%m/%Y %H:%M:%S').replace(tzinfo=zone)
            price=Decimal(str(row['last_price']))
            if price.is_finite() and price>0:
                out[symbol]=Quote(inst.security_id,'NSE_EQ','Dhan',format(price,'f'),stamp,received,row.get('upper_circuit_limit'))
        except (KeyError,TypeError,ValueError,InvalidOperation):
            continue
    return out


def collect_dhan_inputs(reader,plan,*,master,eligible,fee_reserve,max_quote_age_seconds,trade_timezone,clock):
    """Read fresh Dhan quotes after collecting independent eligible ownership/cash."""
    from .instruments import resolve
    instruments={}
    for item in [*plan['holdings'],*plan['buy_candidates']]:
        symbol=item['symbol']
        try:instruments[symbol]=resolve(master,symbol)
        except ValueError:continue
    ids=list(dict.fromkeys(i.security_id for i in instruments.values()))
    quotes=normalize_dhan_quotes(reader.quote_snapshot(ids),instruments,trade_timezone=trade_timezone) if ids else {}
    return dict(**eligible,instruments=instruments,quotes=quotes,fee_reserve=fee_reserve,
                observed_at=clock(),max_quote_age_seconds=max_quote_age_seconds)


def prepare_dhan_current(journal, active_app, accounts, *, master, eligibility,
                         fee_reserve, max_quote_age_seconds, trade_timezone, clock,
                         reader_factory=None):
    """Internal read-only preparation adapter. No production scheduling in Phase 05.

    eligibility(user,plan,reader) is the trusted cash/ownership/commitment provider;
    it must return eligible cash, verified sellable quantities and reservations.
    The later ownership/order phases supply that provider; never use nominal
    broker buying power or infer personal/strategy allocation from holdings.
    The caller supplies a current verified instrument master and fee policy.
    """
    from .dhan import reader_for_account
    factory=reader_factory or reader_for_account

    def collect(user,plan):
        reader=factory(journal.store)
        eligible=dict(eligibility(user,plan,reader))
        return collect_dhan_inputs(reader,plan,master=master,eligible=eligible,fee_reserve=fee_reserve,
                                   max_quote_age_seconds=max_quote_age_seconds,trade_timezone=trade_timezone,clock=clock)

    return prepare_current(journal,active_app,accounts,collect_inputs=collect,clock=clock)


def fetch_trinity_indicative_quotes(symbols, *, clock, transport=None):
    """Consume the existing local Trinity quote service, never Dhan market data.

    Preserve source and original reference/receipt times. A separate CNC
    contract decides whether a reference is sufficiently fresh for pricing.
    The loopback endpoint accepts at most four symbols per request.
    """
    import re
    import httpx
    symbols=list(dict.fromkeys(symbols))
    if any(not isinstance(s,str) or not re.fullmatch(r'[A-Z0-9][A-Z0-9&._-]{0,39}',s) for s in symbols):
        raise ValueError('Invalid Trinity quote symbol')
    out={}
    with httpx.Client(timeout=15,trust_env=False,follow_redirects=False,transport=transport) as client:
        for i in range(0,len(symbols),4):
            batch=symbols[i:i+4]
            try:
                response=client.get('http://127.0.0.1:8765/api/free-quotes',params={'symbols':','.join(batch)})
                response.raise_for_status()
                body=response.json()
                if not isinstance(body,dict) or type(body.get('marketOpen')) is not bool or not isinstance(body.get('quotes'),dict):
                    continue
                now=clock()
                if not aware(now):raise ValueError('Explicit clock required')
                for s in batch:
                    q=body['quotes'].get(s)
                    if not isinstance(q,dict) or q.get('source') not in ('Yahoo Finance','Google Finance'):continue
                    try:
                        price=Decimal(str(q['price']))
                        quoted=datetime.fromisoformat(q['quoteAt'])
                        received=datetime.fromisoformat(q['receivedAt'])
                        if not price.is_finite() or price<=0 or not aware(quoted) or not aware(received):continue
                        age=(now-quoted).total_seconds()
                        if received>now or quoted>received+timedelta(seconds=5):continue
                        if body['marketOpen']:
                            if quoted.astimezone(IST).date()!=now.astimezone(IST).date() or not -5<=age<=TRINITY_REFERENCE_MAX_AGE_SECONDS:continue
                        elif not -5<=age<=7*86400:continue
                        out[s]={'price':format(price,'f'),'source':q['source'],'quoteAt':quoted.isoformat(),'receivedAt':received.isoformat(),'indicative':True,'market_open':body['marketOpen']}
                    except (KeyError,TypeError,ValueError,InvalidOperation):
                        continue
            except (httpx.HTTPError,ValueError,TypeError):
                continue
    return out


def collect_trinity_inputs(plan, *, master, eligible, fee_reserve, clock, quote_fetch=None):
    """CNC price references from the fixed existing loopback service only.

    The provider's bar/reference time is deliberately not a Dhan/exchange
    last-trade timestamp. Accept the existing Trinity same-session reference
    window (180 seconds), including normal cached minute-bar prices.
    Re-reading a cache never refreshes either timestamp.
    Yahoo float representation noise is normalized to paise, not arbitrary
    off-paise prices. No inference of circuit limits from a reference.
    """
    from .instruments import resolve
    fetch=quote_fetch or fetch_trinity_indicative_quotes
    instruments={}
    for item in [*plan['holdings'],*plan['buy_candidates']]:
        symbol=item['symbol']
        try:instruments[symbol]=resolve(master,symbol)
        except ValueError:continue
    indicative=fetch(list(instruments),clock=clock) if instruments else {}
    now=clock();quotes={}
    for symbol,inst in instruments.items():
        q=indicative.get(symbol)
        if not isinstance(q,dict) or q.get('market_open') is not True:continue
        try:
            source='Trinity:'+q['source']
            if source not in TRINITY_PRICE_SOURCES:continue
            raw=Decimal(str(q['price']))
            if not raw.is_finite() or raw<=0:continue
            price=raw.quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
            if abs(raw-price)>Decimal('.001'):continue
            quote=Quote(inst.security_id,'NSE_EQ',source,format(price,'f'),None,
                        datetime.fromisoformat(q['receivedAt']),
                        reference_at=datetime.fromisoformat(q['quoteAt']))
            verified_price(inst,quote,now,TRINITY_REFERENCE_MAX_AGE_SECONDS)
            quotes[symbol]=quote
        except (KeyError,TypeError,ValueError,InvalidOperation):
            continue
    return dict(**eligible,instruments=instruments,quotes=quotes,indicative_quotes=indicative,
                fee_reserve=fee_reserve,observed_at=now,max_quote_age_seconds=TRINITY_REFERENCE_MAX_AGE_SECONDS)


def prepare_trinity_current(journal, active_app, accounts, *, master, eligibility,
                            fee_reserve, clock, reader_factory=None, quote_fetch=None):
    """Read-only preparation; live submission remains separately hard-locked."""
    from .dhan import reader_for_account
    factory=reader_factory or reader_for_account
    def collect(user,plan):
        reader=factory(journal.store)
        eligible=dict(eligibility(user,plan,reader))
        return collect_trinity_inputs(plan,master=master,eligible=eligible,
                    fee_reserve=fee_reserve,clock=clock,quote_fetch=quote_fetch)
    return prepare_current(journal,active_app,accounts,collect_inputs=collect,clock=clock)
