"""Phase 05 offline sizing core: no broker calls, approval writes or order sends."""
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal, InvalidOperation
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


def verified_price(instrument, quote, now, max_age_seconds):
    if (quote is None or quote.source!='Dhan' or quote.segment!='NSE_EQ'
            or instrument.exchange_segment!='NSE_EQ' or quote.security_id!=instrument.security_id
            or not aware(quote.trade_at) or not aware(quote.received_at)):
        raise ValueError('Executable Dhan quote unavailable')
    traded,received=quote.trade_at.astimezone(IST),quote.received_at.astimezone(IST)
    if (traded.date()!=now.date() or traded.time()<time(9,15)
            or not traded<=received<=now or (now-traded).total_seconds()>max_age_seconds):
        raise ValueError('Stale or wrong-session Dhan quote')
    return Decimal(paise(quote.price))/100


def ticket_version(ticket):
    terms={k:ticket[k] for k in ('user','strategy','signal_date','trade_date','symbol','sector',
           'security_id','side','product','quantity','limit_price','fee_reserve_paise')}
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
                    reserved_buy_paise, open_buys, open_sells, verified_sellable, fee_reserve):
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
    now=now.astimezone(IST)
    if (plan['strategy']!=STRATEGY or plan['trade_date']!=now.date().isoformat()
            or plan['signal_date']>=plan['trade_date'] or not time(15,10)<=now.time()<time(15,25)):
        raise ValueError('No current session ticket window')
    held=plan['holdings'];cash=amount(plan['cash_paise']);reserved=amount(reserved_buy_paise)
    prices={};reasons={};tickets=[]
    symbols={h['symbol'] for h in held};sectors={h['sector'].casefold() for h in held}
    for item in [*held,*plan['buy_candidates']]:
        s=item['symbol']
        try:
            inst=instruments[s]
            if inst.symbol!=s:
                raise ValueError('Instrument mismatch')
            prices[s]=verified_price(inst,quotes.get(s),now,max_quote_age_seconds)
        except (KeyError,ValueError,TypeError,InvalidOperation):
            reasons[s]='Verified executable quote/instrument unavailable'
    equity=cash+sum(amount(h['quantity'])*paise(prices[h['symbol']]) for h in held) if all(h['symbol'] in prices for h in held) else None
    available=None
    if eligible_strategy_cash_paise is not None and eligible_broker_cash_paise is not None:
        available=max(0,min(cash,amount(eligible_strategy_cash_paise),amount(eligible_broker_cash_paise))-reserved)
    initial_available=available

    def make(item,side,quantity,limit,fee):
        result=dict(user=user,strategy=STRATEGY,signal_date=plan['signal_date'],trade_date=plan['trade_date'],
                    symbol=item['symbol'],sector=item['sector'],security_id=instruments[item['symbol']].security_id,
                    side=side,product='CNC',quantity=quantity,limit_price=limit,fee_reserve_paise=fee,
                    mode=mode,ledger_revision=plan['ledger_revision'])
        return {**result,'version':ticket_version(result)}

    def limit_for(s,side):
        inst=instruments[s]
        v=prices[s]*(Decimal('1.005') if side=='BUY' else Decimal('0.995'))
        return validate_tick_price(tick_price(v,inst.tick_size,side),inst.tick_size)

    if mode!='Paused':
        for h in held:
            s=h['symbol']
            if h['action']!='SELL':
                continue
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
            limit=limit_for(s,'SELL')
            tickets.append(make(h,'SELL',q,limit,amount(fee_reserve('SELL',instruments[s].security_id,q,paise(limit)))))
        slots=max(0,amount(plan['vacancies'])-sum(s not in symbols for s in open_buys))
        sectors.update(sector.casefold() for sector in open_buys.values())
        symbols.update(open_buys)
        denominator=plan['risk'].get('denominator')
        for c in plan['buy_candidates']:
            s,sector=c['symbol'],c['sector'].casefold()
            if slots==0 or s in symbols or sector in sectors:
                reasons[s]='Slot, symbol or sector already committed'
                continue
            if (not plan['funded'] or not plan['risk']['known'] or denominator not in (3,6)
                    or equity is None or available is None or s not in prices):
                reasons[s]='Verified equity, eligible cash, risk or quote unavailable'
                continue
            limit=limit_for(s,'BUY');p=paise(limit);sid=instruments[s].security_id
            budget=min(equity//denominator,available)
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
    return dict(user=user,trade_date=plan['trade_date'],equity_paise=equity,
                eligible_buy_cash_paise=initial_available,remaining_buy_cash_paise=available,
                tickets=tickets,reasons=reasons,preview_only=True)
