"""Actual-portfolio signals from the existing verified Trinity V2 feed."""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import math

STRATEGY = 'trinity-v2-rs40-ema30-075'
FLAGS = ('retained', 'preview', 'prelaunch', 'refreshIssue')


class SignalUnavailable(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise SignalUnavailable(message)


def day(value):
    try:
        result = date.fromisoformat(value)
        require(result.isoformat() == value, 'Invalid session date')
        return result
    except (ValueError, TypeError):
        raise SignalUnavailable('Invalid session date') from None


def good(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def previous_session(trade_day, is_session):
    require(is_session(day(trade_day)), 'Not a regular trading session')
    for n in range(1, 15):
        candidate = day(trade_day) - timedelta(days=n)
        if is_session(candidate):
            return candidate.isoformat()
    raise SignalUnavailable('Previous trading session unavailable')


def adjusted_symbols(panel):
    """Symbol-scoped advisory from a verified feed, not a day-wide veto."""
    values=panel.get('adjustedSymbols',[])
    require(isinstance(values,list) and all(isinstance(s,str) and s.strip() for s in values),
            'Invalid adjusted-symbol advisory')
    return sorted(set(values))


def verify_feed(panel, status, archive, trade_day, is_session):
    prior = previous_session(trade_day, is_session)
    require(panel.get('version') == 1 and panel.get('verified') is True
            and panel.get('strategy') == STRATEGY and not any(panel.get(k) for k in FLAGS)
            and panel.get('date') == prior, 'Previous verified Trinity close unavailable')
    require(status.get('target') == prior and status.get('state') == 'CURRENT'
            and status.get('vault') == 'VERIFIED', 'Dashboard refresh not verified')
    adjusted=set(adjusted_symbols(panel))
    quarantined=panel.get('quarantinedSymbols',[])
    require(isinstance(quarantined,list) and all(isinstance(s,str) and s.strip() for s in quarantined),
            'Invalid quarantined-symbol advisory')
    require(adjusted==set(quarantined), 'Adjusted symbols are not fully and exactly quarantined')
    require(archive.get('date') == prior and archive.get('eligibilityAsOf') == panel.get('eligibilityAsOf'),
            'Signal archive does not match feed')
    dates = panel.get('sessions')
    require(isinstance(dates, list) and bool(dates) and dates == sorted(set(dates)) and dates[-1] == prior,
            'Verified session history unavailable')
    first, last = day(dates[0]), day(prior)
    expected = [(first + timedelta(days=i)).isoformat() for i in range((last-first).days+1)
                if is_session(first + timedelta(days=i))]
    require(dates == expected, 'Verified session history has a gap')
    ranked = archive.get('ranked')
    require(isinstance(ranked, list) and isinstance(panel.get('ranked'), list), 'Ranking unavailable')
    require(not any(r.get('symbol') in adjusted for rows in (ranked,panel['ranked']) for r in rows
                    if isinstance(r,dict)), 'Adjusted symbol present in ranking')
    require(ranked == [{k:r[k] for k in ('symbol','sector','priority')} for r in panel['ranked']],
            'Archive ranking does not match feed')
    marks = archive.get('marks')
    require(isinstance(marks, dict) and isinstance(panel.get('prices'), dict), 'Closing marks unavailable')
    for row in ranked:
        require(isinstance(row['symbol'],str) and row['symbol'] and isinstance(row['sector'],str)
                and row['sector'].strip(), 'Invalid ranked symbol or sector')
    for symbol, values in marks.items():
        p = panel['prices'].get(symbol, {})
        require(isinstance(values,list) and len(values)==3 and all(good(v) for v in values)
                and p.get('fresh') is True and values == [p.get('close'),p.get('ema20'),p.get('ema30')],
                'Archive close does not match feed')
    require(all(r['symbol'] in marks for r in ranked), 'Ranked symbol missing verified mark')
    return prior, dates, ranked, marks


def holding_signal(holding, panel, dates, marks):
    """Same permanent winner extension and strict close break as Royal Gold JS."""
    symbol, bought = holding['symbol'], holding['bought']
    wait = {'action':'WAIT','active_ema':None,'reason':'Verified purchase/latest history unavailable'}
    # Match Trinity's existing symbol-specific WAIT on revised history.
    if symbol in adjusted_symbols(panel):
        return {**wait,'reason':'Adjusted-price revision detected; review before acting'}
    sessions = [d for d in dates if d >= bought]
    if not sessions or symbol not in marks:
        return wait
    rows = {r[0]:r[1:] for r in panel.get('history',{}).get(symbol,[]) if isinstance(r,list) and len(r)==4}
    legacy_entry = False
    if bought=='2026-12-11' and sessions[0]=='2026-12-14' and dates[0]=='2026-12-14':
        legacy=panel.get('legacyPurchaseHistory')
        if not isinstance(legacy,dict) or legacy.get('date')!=bought or legacy.get('source')!='checksum-verified point-in-time vault':
            return wait
        legacy_marks=legacy.get('marks')
        values=legacy_marks.get(symbol) if isinstance(legacy_marks,dict) else None
        if not (isinstance(values,list) and len(values)==3 and good(values[0]) and good(values[1])
                and (values[2] is None or good(values[2]))):
            return wait
        sessions=[bought,*sessions]
        rows[bought]=values
        legacy_entry=True
    if sessions[0]!=bought or rows.get(dates[-1])!=marks[symbol]:
        return wait
    entry, ema, activation = None, 20, None
    for d in sessions:
        row = rows.get(d)
        if not (isinstance(row,list) and len(row)==3 and good(row[0]) and good(row[1])
                and (good(row[2]) or (legacy_entry and d==bought=='2026-12-11' and row[2] is None))):
            return {**wait,'reason':'Missing verified history: '+d}
        close,e20,e30 = row
        if entry is None:
            entry = close
        if ema == 20 and close >= entry*1.075:
            ema, activation = 30, d
        if close < (e30 if ema == 30 else e20):
            return {'action':'SELL','active_ema':ema,'break_date':d,'activation_date':activation,
                    'purchase_close':entry,'reason':f'EMA{ema} closing break {d}'}
    return {'action':'HOLD','active_ema':ema,'activation_date':activation,'purchase_close':entry,
            'reason':f'EMA{ema} active'}


def risk_for(strategy, dates, asof):
    """Actual completed net P&L only; a zero or positive sale resets the streak."""
    unknown = {'known':False,'streak':None,'remaining':None,'denominator':None}
    sold = strategy.get('sold')
    base = strategy.get('riskBase') or ({'offset':0,'streak':0,'trigger':None} if sold==[] else None)
    if not isinstance(sold,list) or not isinstance(base,dict):
        return unknown
    offset, streak, trigger = base.get('offset'),base.get('streak'),base.get('trigger')
    if type(offset) is not int or not 0<=offset<=len(sold) or type(streak) is not int or not 0<=streak<=4:
        return unknown
    if trigger is not None and (trigger not in dates or trigger>asof):
        return unknown
    if offset and any(s.get('date','')>asof for s in sold[:offset]):
        return unknown
    last = ''
    for sale in sold[offset:]:
        d,pnl = sale.get('date'),sale.get('netPnl')
        if not isinstance(d,str) or d<last:
            return unknown
        last=d
        # Today's fills cannot change the preceding EOD signal's sizing.
        if d>asof:
            continue
        if d not in dates or type(pnl) not in (int,float) or not math.isfinite(pnl):
            return unknown
        streak = streak+1 if pnl<0 else 0
        if streak>=5:
            trigger,streak=d,0
    remaining = max(0,10-(dates.index(asof)-dates.index(trigger))) if trigger is not None else 0
    return {'known':True,'streak':streak,'trigger':trigger,'remaining':remaining,'denominator':6 if remaining else 3}


def build_plan(snapshot, panel, status, archive, trade_day, is_session):
    prior,dates,ranked,marks = verify_feed(panel,status,archive,trade_day,is_session)
    held = snapshot.get('positions')
    strategy = snapshot.get('strategy')
    require(isinstance(held,list) and len(held)<=3 and isinstance(strategy,dict)
            and isinstance(strategy.get('sold'),list), 'Actual portfolio unavailable')
    symbols,sectors=set(),set()
    for h in held:
        require(isinstance(h,dict) and isinstance(h.get('symbol'),str) and h['symbol']
                and isinstance(h.get('sector'),str) and h['sector']
                and type(h.get('quantity')) is int and h['quantity']>0
                and day(h.get('bought'))<=day(trade_day), 'Invalid actual holding')
        require(h['symbol'] not in symbols and h['sector'].casefold() not in sectors, 'Actual holdings conflict')
        symbols.add(h['symbol']);sectors.add(h['sector'].casefold())
    cash=snapshot.get('cash')
    require(type(cash) is int and cash>=0, 'Actual cash unavailable')
    decisions=[{'symbol':h['symbol'],'sector':h['sector'],'quantity':h['quantity'],
                **holding_signal(h,panel,dates,marks)} for h in held]
    risk=risk_for(strategy,dates,prior)
    sold=strategy['sold']
    # A slot freed on the execution day may only be filled using that day's EOD ranking.
    today_closed=sum(1 for s in sold if s['date']==trade_day and s['bought']<=prior)
    excluded={s['symbol'] for s in sold if s['date']>=prior}
    vacancies=max(0,3-len(held)-today_closed)
    equity=None
    if all(h['symbol'] in marks for h in held):
        equity=cash+sum(h['quantity']*int((Decimal(str(marks[h['symbol']][0]))*100).to_integral_value(rounding=ROUND_HALF_UP)) for h in held)
    # The verified TM V2.0 ranking is the recommendation source. Funding,
    # cash, marks for existing holdings and sizing risk gate orders, not picks.
    candidates=[]
    adjusted=set(adjusted_symbols(panel))
    for row in ranked:
        if len(candidates)>=vacancies:
            break
        s,sector=row['symbol'],row['sector']
        if s in adjusted or s in symbols or s in excluded or sector.casefold() in sectors:
            continue
        candidates.append({'symbol':s,'sector':sector,'priority':row['priority'],'action':'BUY',
                           'allocation_denominator':risk['denominator']})
        symbols.add(s);sectors.add(sector.casefold())
    return {'strategy':STRATEGY,'signal_date':prior,'trade_date':trade_day,'ledger_revision':snapshot.get('revision'),
            'cash_paise':cash,'equity_at_signal_prices_paise':equity,'risk':risk,'vacancies':vacancies,
            'adjustedSymbols':adjusted_symbols(panel),
            'holdings':decisions,'buy_candidates':candidates,'funded':bool(snapshot.get('funded'))}
