from copy import deepcopy
from datetime import datetime,timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from executor.instruments import Instrument,validate_tick_price
from executor.strategy import STRATEGY
from executor.tickets import Quote,prepare_tickets

NOW=datetime(2026,12,15,15,10,tzinfo=ZoneInfo('Asia/Kolkata'))


def inputs():
    plan=dict(strategy=STRATEGY,signal_date='2026-12-14',trade_date='2026-12-15',ledger_revision=7,
              cash_paise=70000000,funded=True,risk=dict(known=True,denominator=3),vacancies=2,
              holdings=[dict(symbol='A',sector='Auto',quantity=2300,action='HOLD')],
              buy_candidates=[dict(symbol='B',sector='IT'),dict(symbol='C',sector='Textile')])
    inst={s:Instrument(s,i,Decimal('0.10')) for i,s in enumerate('ABC',1)}
    quotes={s:Quote(i,'NSE_EQ','Dhan','1000',NOW-timedelta(seconds=2),NOW-timedelta(seconds=1)) for i,s in enumerate('ABC',1)}
    return dict(plan=plan,user='udit',now=NOW,mode='Manual Approval',instruments=inst,quotes=quotes,
                max_quote_age_seconds=5,eligible_strategy_cash_paise=70000000,eligible_broker_cash_paise=60000000,
                reserved_buy_paise=0,open_buys={},open_sells=set(),verified_sellable={},
                fee_reserve=lambda side,sid,q,p:1000+q*10)


def test_t03_actual_equity_and_two_buy_reservations():
    x=inputs();result=prepare_tickets(**x)
    assert result['equity_paise']==300000000
    assert result['eligible_buy_cash_paise']==60000000
    assert result['preview_only'] is True
    assert len(result['tickets'])==1
    t=result['tickets'][0]
    assert t['quantity']==588 and Decimal(t['limit_price'])==Decimal('1020')
    assert t['quantity']*102000+t['fee_reserve_paise']<=60000000
    assert result['remaining_buy_cash_paise']==60000000-t['quantity']*102000-t['fee_reserve_paise']
    assert t['product']=='CNC' and t['side']=='BUY'


def test_reduced_allocation_and_two_candidates_share_cash():
    x=inputs();x['plan']['risk']['denominator']=6
    result=prepare_tickets(**x);a,b=result['tickets']
    assert a['quantity']*102000+a['fee_reserve_paise']<=50000000
    assert sum(t['quantity']*102000+t['fee_reserve_paise'] for t in (a,b))<=60000000
    assert b['quantity']<a['quantity']


def test_t03_outstanding_reservation_and_ticket_version():
    x=inputs();base=prepare_tickets(**x)['tickets'][0]
    x['reserved_buy_paise']=10000000
    t=prepare_tickets(**x)['tickets'][0]
    assert t['quantity']<base['quantity'] and t['version']!=base['version']
    assert prepare_tickets(**x)['tickets'][0]['version']==t['version']
    x['open_buys']={'B':'IT'}
    result=prepare_tickets(**x)
    assert [t['symbol'] for t in result['tickets']]==['C']


def test_t02_manual_protection_sell_independent_of_buy_cash():
    x=inputs();x['plan']['holdings'][0].update(quantity=28,action='SELL')
    x['verified_sellable']={'A':30};x['eligible_broker_cash_paise']=None
    result=prepare_tickets(**x)
    assert [(t['side'],t['quantity']) for t in result['tickets']]==[('SELL',28)]
    assert result['eligible_buy_cash_paise'] is None
    x['verified_sellable']={'A':20}
    assert prepare_tickets(**x)['tickets'][0]['quantity']==20
    x['open_sells']={'A'}
    assert prepare_tickets(**x)['tickets']==[]


@pytest.mark.parametrize('problem',['stale','receipt_only','yahoo','wrong_id','wrong_day','future'])
def test_a07_reject_unverified_execution_quote(problem):
    x=inputs();q=x['quotes']['B'];changes=dict(security_id=q.security_id,segment=q.segment,source=q.source,price=q.price,trade_at=q.trade_at,received_at=q.received_at)
    if problem=='stale':changes.update(trade_at=NOW-timedelta(seconds=12),received_at=NOW-timedelta(seconds=10))
    if problem=='receipt_only':changes['trade_at']=None
    if problem=='yahoo':changes['source']='Yahoo'
    if problem=='wrong_id':changes['security_id']=999
    if problem=='wrong_day':changes['trade_at']=NOW-timedelta(days=1)
    if problem=='future':changes['received_at']=NOW+timedelta(seconds=1)
    x['quotes']['B']=Quote(**changes)
    result=prepare_tickets(**x)
    assert all(t['symbol']!='B' for t in result['tickets'])
    assert 'B' in result['reasons']


def test_missing_held_quote_prevents_buy_not_other_verified_sell():
    x=inputs();x['quotes'].pop('A')
    result=prepare_tickets(**x)
    assert result['equity_paise'] is None and result['tickets']==[]


def test_tick_serialization_and_pause():
    x=inputs();q=x['quotes']['B'];x['quotes']['B']=Quote(q.security_id,q.segment,q.source,'1000.05',q.trade_at,q.received_at)
    t=prepare_tickets(**x)['tickets'][0]
    assert Decimal(t['limit_price'])==Decimal('1020.10')
    assert validate_tick_price(t['limit_price'],Decimal('0.10'))==t['limit_price']
    x['mode']='Paused';assert prepare_tickets(**x)['tickets']==[]


@pytest.mark.parametrize('now',[NOW-timedelta(seconds=1),NOW.replace(hour=15,minute=25),NOW+timedelta(days=1)])
def test_t06_reject_outside_ticket_window(now):
    x=inputs();x['now']=now
    with pytest.raises(ValueError,match='window'):prepare_tickets(**x)


def test_offline_mtf_requires_explicit_margin_and_excludes_collateral():
    x=inputs();x['product']='MTF'
    assert prepare_tickets(**x)['tickets']==[]
    x.update(mtf_margin_bps={'B':2500},mtf_cash_cap_paise=1000000,mtf_fee_reserve=lambda side,sid,q,p:1000)
    result=prepare_tickets(**x)
    assert [r['product'] for r in result['tickets']]==['MTF']
    r=result['tickets'][0]
    assert r['quantity']*102000+r['fee_reserve_paise']<=1000000
    assert 'C' in result['reasons']
    x['plan']['holdings'][0]['action']='SELL';x['verified_sellable']={'A':2300}
    assert all(r['side']!='SELL' for r in prepare_tickets(**x)['tickets'])
    x['mtf_sellable']={'A':10}
    assert any(r['side']=='SELL' and r['quantity']==10 for r in prepare_tickets(**x)['tickets'])


def test_three_gems_visible_without_funding_or_order_intents():
    x=inputs();p=x['plan']
    p.update(funded=False,cash_paise=0,holdings=[],vacancies=3,
             buy_candidates=[dict(symbol=s,sector=k) for s,k in [('A','Auto'),('B','IT'),('C','Textile')]])
    x.update(allocated_capital_paise=2000000,eligible_strategy_cash_paise=0,eligible_broker_cash_paise=0)
    r=prepare_tickets(**x)
    assert r['tickets']==[] and r['eligible_buy_cash_paise']==0
    assert [v['symbol'] for v in r['recommendations']]==['A','B','C']
    assert all(v['quantity']==0 and v['reference_cmp']=='1000' and
               v['intended_allocation_paise']==666666 and 'allocation' in v['reason'] for v in r['recommendations'])


def test_configured_budget_caps_real_buy_sizing_not_funding():
    x=inputs();p=x['plan'];p.update(holdings=[],vacancies=3,cash_paise=3000000)
    x.update(allocated_capital_paise=2000000,eligible_strategy_cash_paise=3000000,eligible_broker_cash_paise=3000000)
    r=prepare_tickets(**x)
    assert r['eligible_buy_cash_paise']==2000000
    assert len(r['tickets'])==2
    assert all(t['quantity']*102000+t['fee_reserve_paise']<=666666 for t in r['tickets'])
    assert all(v['quantity']>0 for v in r['recommendations'])
    x['eligible_broker_cash_paise']=0
    r=prepare_tickets(**x)
    assert r['tickets']==[] and all(v['quantity']==0 for v in r['recommendations'])


def test_missing_quote_and_unknown_risk_visible_but_never_ordered():
    x=inputs();x['quotes'].pop('B');r=prepare_tickets(**x)
    b=r['recommendations'][0]
    assert b['symbol']=='B' and b['reference_cmp'] is None and b['quantity']==0 and 'quote' in b['reason']
    x['plan']['risk']={'known':False,'denominator':None}
    r=prepare_tickets(**x)
    assert not r['tickets'] and all(v['quantity']==0 and v['intended_allocation_paise'] is None for v in r['recommendations'])


@pytest.mark.parametrize('broker,expected',[(5000000,2000000),(2000000,2000000),
    (1000000,1000000),(97946,97946),(0,0)])
def test_unfunded_configured_budget_uses_verified_dhan_cash(broker,expected):
    x=inputs();p=x['plan']
    p.update(funded=False,cash_paise=0,holdings=[],vacancies=3,
             buy_candidates=[dict(symbol=s,sector=k) for s,k in [('A','Auto'),('B','IT'),('C','Textile')]])
    x.update(allocated_capital_paise=2000000,eligible_strategy_cash_paise=0,
             eligible_broker_cash_paise=broker,proposed_allocation_paise=expected)
    for s,q in list(x['quotes'].items()):
        x['quotes'][s]=Quote(q.security_id,q.segment,q.source,'100',q.trade_at,q.received_at)
    r=prepare_tickets(**x)
    assert r['equity_paise']==0 and r['strategy_ledger_cash_paise']==0
    assert r['eligible_buy_cash_paise']==expected and r['sizing_equity_paise']==expected
    assert all(v['effective_allocation_paise']==expected//3 for v in r['recommendations'])
    assert sum(t['quantity']*10200+t['fee_reserve_paise'] for t in r['tickets'])<=expected
    assert len(r['tickets'])==(3 if expected else 0)


def test_launch_cash_external_reservation_not_deducted_twice():
    x=inputs();x['plan'].update(funded=False,cash_paise=0,holdings=[],vacancies=3)
    x.update(allocated_capital_paise=2000000,eligible_strategy_cash_paise=0,
             eligible_broker_cash_paise=1500000,proposed_allocation_paise=1400000,
             reserved_buy_paise=100000,external_reserved_paise=100000)
    r=prepare_tickets(**x)
    assert r['eligible_buy_cash_paise']==1400000
    assert r['equity_paise']==0
    x['proposed_allocation_paise']=1500000
    with pytest.raises(ValueError):prepare_tickets(**x)


def test_recorded_capital_larger_than_dhan_cash_sizes_all_three_fairly():
    x=inputs();p=x['plan']
    p.update(funded=True,cash_paise=2000000,holdings=[],vacancies=3,
             buy_candidates=[dict(symbol=s,sector=k) for s,k in [('A','Auto'),('B','IT'),('C','Textile')]])
    x.update(allocated_capital_paise=2000000,eligible_strategy_cash_paise=2000000,
             eligible_broker_cash_paise=97946)
    for s,q in list(x['quotes'].items()):
        x['quotes'][s]=Quote(q.security_id,q.segment,q.source,'100',q.trade_at,q.received_at)
    r=prepare_tickets(**x)
    assert r['strategy_ledger_cash_paise']==2000000 and r['equity_paise']==2000000
    assert r['eligible_buy_cash_paise']==r['sizing_equity_paise']==97946
    assert len(r['tickets'])==3
    assert all(v['effective_allocation_paise']==32648 for v in r['recommendations'])
    assert all(t['quantity']==3 for t in r['tickets'])


def test_adjusted_advisory_preserves_ticket_terms():
    x=inputs();baseline=prepare_tickets(**x)
    x['plan']['adjustedSymbols']=['INDPRUD']
    result=prepare_tickets(**x)
    assert result['adjustedSymbols']==['INDPRUD']
    assert result['tickets']==baseline['tickets']
    assert result['eligible_buy_cash_paise']==baseline['eligible_buy_cash_paise']
