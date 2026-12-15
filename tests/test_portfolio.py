"""Isolated existing Trinity ledger integration. No live account or broker access."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from zoneinfo import ZoneInfo
import json
from decimal import Decimal
import os
import sqlite3
import sys

import pytest

from executor.account_store import AccountStore
from executor.paths import initialize
from executor.execution import OfflineExecutor
from executor.instruments import Instrument
from executor.tickets import Quote
from executor.portfolio import PortfolioJournal, AccountingPending, delivery_quantity
from test_execution import FakeBroker, ticket, send, SEND, CUT

REFERENCE = Path(os.environ.get('TRINITY_LEDGER_SOURCE', str(Path(__file__).resolve().parents[2]/'trinity_ledger.py')))
IST = ZoneInfo('Asia/Kolkata')


@pytest.fixture
def ledgers(tmp_path, monkeypatch):
    auth = REFERENCE.with_name('trinity_auth.py')
    if not REFERENCE.is_file() or not auth.is_file():
        pytest.skip('Existing Trinity ledger/auth source unavailable; set TRINITY_LEDGER_SOURCE')
    module = ModuleType('trinity_ledger_phase07_fixture')
    module.__file__ = str(REFERENCE)
    monkeypatch.syspath_prepend(str(REFERENCE.parent))
    monkeypatch.delitem(sys.modules, 'trinity_auth', raising=False)
    exec(compile(REFERENCE.read_bytes(), str(REFERENCE), 'exec'), module.__dict__)
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026,12,31,18,tzinfo=IST).astimezone(tz) if tz else datetime(2026,12,31,18)
    module.datetime = FixtureClock
    base=tmp_path/'accounts';base.mkdir(mode=0o700)
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    out={}
    for user in ('udit','aman'):
        ledger=module.UserLedger(user,base=base)
        ledger.submit(dict(id='starting-capital-'+user,revision=0,event=dict(type='capital',date='2026-12-14',amount=300000000,reference='capital')))
        out[user]=PortfolioJournal(AccountStore(root,user),ledger)
    return root,base,module,out


def session(day):return day.weekday()<5 and day.isoformat()!='2026-12-25'


def execution(ref='L1',*,user='udit',side='BUY',symbol='A',qty=100,price=100000,fees=1000,final=True,day='2026-12-15',**extra):
    return dict(ref=ref,user=user,client_id='101' if user=='udit' else '202',verified=True,side=side,symbol=symbol,quantity=qty,price_paise=price,fees=fees,fee_final=final,exchange_time=day+' 15:20:00',trade_timezone='Asia/Kolkata',sector='Auto',signal_date='2026-12-14',purchase_close='1000',security_id=1,segment='NSE_EQ',product='CNC',**extra)


def import_rows(j, rows, *, personal=(), total=None, empty=False):
    instruments={r['symbol']:Instrument(r['symbol'],1,Decimal('0.10')) for r in [*rows,*personal]}
    return j.import_verified(rows,client_id='101' if j.user=='udit' else '202',personal_lots=personal,broker_total=total or {'A':102},instruments=instruments,is_session=session,verified_empty=empty)


def reopen(ledgers,user='udit'):
    root,base,module,_=ledgers
    return PortfolioJournal(AccountStore(root,user),module.UserLedger(user,base=base))


def stage_order(j,b,e,t,qty,ref,status='FILLED',fees=1000,final=True):
    corr=j.orders()[0]['correlation'];b.fill(corr,qty,ref,status)
    b.reports[corr]['trades'][-1]['exchange_time']=t['trade_date']+' 15:20:00'
    e.poll()
    j.stage_fill(ref,fees=fees,fee_final=final,trade_timezone='Asia/Kolkata')


def engine(j,now=SEND):
    b=FakeBroker(j.user);return b,OfflineExecutor(j,b,lambda *_:None,lambda:now)

def next_day_sell(j,symbol,qty):
    from test_tickets import inputs,NOW
    now=NOW+timedelta(days=1);x=inputs();plan=x.pop('plan')
    for k in ('user','mode','now'):x.pop(k)
    plan.update(holdings=[dict(symbol=symbol,sector='Auto',quantity=qty,action='SELL')],buy_candidates=[],trade_date='2026-12-16',signal_date='2026-12-15',ledger_revision=j.ledger.snapshot()['revision'])
    x['instruments']={symbol:Instrument(symbol,1,Decimal('0.10'))}
    x['quotes']={symbol:Quote(1,'NSE_EQ','Dhan','1000',now-timedelta(seconds=2),now-timedelta(seconds=1))}
    x['verified_sellable']={symbol:qty}
    t=j.prepare(plan,now=now,observed_at=now,settings_generation=j.context()['settings_generation'],**x)['tickets'][0]
    j.approve(t['version'],now);return t


def test_t02_import_aman_existing_ledger_no_duplicate(ledgers):
    _,_,_,allj=ledgers;a,u=allj['aman'],allj['udit'];trade=execution(user='aman',qty=28,existing_id='existing-manual-buy-001')
    existing=dict(type='buy',date='2026-12-15',symbol='A',quantity=28,price=100000,fees=1000,reference='manual-confirmed',sector='Auto',signalDate='2026-12-14')
    a.ledger.submit(dict(id=trade['existing_id'],revision=1,event=existing));before=a.ledger.snapshot()
    digest=import_rows(a,[trade],total={'A':28});assert a.sync_pending()=={'synced':1,'pending':[]}
    assert a.ledger.snapshot()==before
    a=reopen(ledgers,'aman');assert import_rows(a,[trade],total={'A':28})==digest
    assert a.sync_pending()=={'synced':0,'pending':[]};assert a.ownership()['owned']=={'A':28}
    assert u.ledger.snapshot()['positions']==[] and u.ownership()['owned']=={}
    assert a.ledger.snapshot()['inception']=='2026-12-15'


def test_import_missing_purchase_close_and_duplicate_manifest(ledgers):
    j=ledgers[3]['udit'];r=execution();r['purchase_close']=None
    import_rows(j,[r]);assert j.sync_pending()['pending']==[]
    assert j.ledger.snapshot()['positions'][0]['quantity']==100
    with j.store._connection() as db:
        assert db.execute("SELECT purchase_close FROM owned_lots WHERE trade_ref='L1'").fetchone()==(None,)
    with pytest.raises(AccountingPending,match='already recorded'):import_rows(j,[execution('L2')])
    assert j.ledger.snapshot()['revision']==2


@pytest.mark.parametrize('problem',['foreign','unverified','too_many','calendar','duplicate','wrong_id','wrong_segment','mtf'])
def test_invalid_import_leaves_ledger_unchanged(ledgers,problem):
    j=ledgers[3]['udit'];r=execution();rows=[r];total={'A':102}
    if problem=='foreign':r['user']='aman'
    if problem=='unverified':r['verified']=False
    if problem=='too_many':total={'A':99}
    if problem=='calendar':r['exchange_time']='2026-12-19 15:20:00'
    if problem=='duplicate':rows.append(dict(r))
    if problem=='wrong_id':r['security_id']=999
    if problem=='wrong_segment':r['segment']='BSE_EQ'
    if problem=='mtf':r['product']='MTF'
    with pytest.raises((AccountingPending,ValueError)):import_rows(j,rows,total=total)
    assert j.ledger.snapshot()['revision']==1 and j.ownership()['owned']=={}


def test_explicit_empty_import_persists(ledgers):
    j=ledgers[3]['udit'];d=import_rows(j,[],empty=True)
    assert import_rows(reopen(ledgers),[],empty=True)==d
    assert j.ledger.snapshot()['revision']==1 and j.view(SEND)['accounting']['import_confirmed']


def test_c01_c02_personal_lots_and_28_strategy_shares(ledgers):
    j=ledgers[3]['udit'];p=[execution('P1',symbol='YESBANK',qty=1,day='2026-12-14'),execution('P2',symbol='YESBANK',qty=1,day='2026-12-14')]
    for r in p:r.pop('sector');r.pop('signal_date');r['purchase_close']=None
    import_rows(j,[execution('S1',symbol='YESBANK',qty=28)],personal=p,total={'YESBANK':30})
    assert j.sync_pending()['pending']==[]
    j=reopen(ledgers);assert j.ownership()['personal_imported']=={'YESBANK':2}
    ev=j.eligibility(broker_cash=100000000,strategy_cash=100000000,broker_delivery={'YESBANK':dict(settled=30,movement=0,blocked=0,basis='net')},personal_quantity={'YESBANK':2})
    assert ev['verified_sellable']=={'YESBANK':28}
    # No unrelated personal allocation can be mapped to the strategy ledger.
    assert len(j.ledger.snapshot()['positions'])==1 and j.ledger.snapshot()['positions'][0]['quantity']==28
    # Next-session confirmed delivery SELL, same strategy symbol.
    t=next_day_sell(j,'YESBANK',ev['verified_sellable']['YESBANK'])
    b,e=engine(j,SEND+timedelta(days=1));send(e,t,sellable=28);stage_order(j,b,e,t,28,'SELL28')
    assert j.sync_pending()['pending']==[]
    j=reopen(ledgers);assert j.ledger.snapshot()['positions']==[]
    assert j.ownership()['owned']=={'YESBANK':0} and j.ownership()['personal_imported']=={'YESBANK':2}
    assert len(j.ledger.snapshot()['strategy']['sold'])==1
    with j.store._connection() as db:assert db.execute("SELECT COUNT(*) FROM owned_lots WHERE kind='PERSONAL'").fetchone()[0]==2
    assert delivery_quantity(dict(settled=30,movement=-28,blocked=0,basis='before_movement'))==2
    assert delivery_quantity(dict(settled=2,movement=0,blocked=0,basis='net'))==2


@pytest.mark.parametrize('row,expected',[(dict(settled=30,movement=-28,blocked=0,basis='before_movement'),2),(dict(settled=30,movement=28,blocked=3,basis='before_movement'),27),(dict(settled=2,movement=0,blocked=1,basis='net'),1)])
def test_c03_signed_movement_never_absolute(row,expected):assert delivery_quantity(row)==expected


def test_c05_missing_or_unsettled_delivery_not_sellable(ledgers):
    j=ledgers[3]['udit'];import_rows(j,[execution(qty=28)],total={'A':30});j.sync_pending()
    with pytest.raises(ValueError):delivery_quantity(dict(settled=2,movement=-28,blocked=0,basis='net'))
    def get(rows,personal):return j.eligibility(broker_cash=None,strategy_cash=100,broker_delivery=rows,personal_quantity=personal)['verified_sellable']
    assert get({}, {'A':2})=={} and get({'A':{}},{'A':2})=={}
    assert get({'A':dict(settled=30,movement=0,blocked=5,basis='net')},{'A':2})=={'A':23}
    assert get({'A':dict(settled=30,movement=0,blocked=0,basis='net')},{})=={}


def test_b01_ack_no_accounting_and_buy_reserve_released_after_sync(ledgers):
    j=ledgers[3]['udit'];import_rows(j,[],empty=True);t=ticket(j);b,e=engine(j);send(e,t)
    before=j.ledger.snapshot();assert j.sync_pending()=={'synced':0,'pending':[]};assert j.ledger.snapshot()==before
    stage_order(j,b,e,t,t['quantity'],'B1',fees=999)
    with j.store._connection() as db:assert db.execute('SELECT reserved_paise FROM order_intents').fetchone()[0]>0
    assert j.sync_pending()['pending']==[]
    snap=j.ledger.snapshot();assert snap['cash']==before['cash']-t['quantity']*100000-999
    assert snap['positions'][0]['quantity']==t['quantity']
    with j.store._connection() as db:assert db.execute('SELECT reserved_paise FROM order_intents').fetchone()[0]==0
    assert j.view(SEND)['accounting']['pending_count']==0


def test_c06_commit_response_lost_and_restart_no_broker_replay(ledgers,monkeypatch):
    j=ledgers[3]['udit'];t=ticket(j);b,e=engine(j);send(e,t);stage_order(j,b,e,t,t['quantity'],'B1')
    submit=j.ledger.submit
    def lost(op):submit(op);raise TimeoutError('response lost after local commit')
    monkeypatch.setattr(j.ledger,'submit',lost)
    with pytest.raises(AccountingPending):j.sync_one('B1',attempts=1)
    assert j.ledger.snapshot()['revision']==2
    j=reopen(ledgers);assert j.sync_pending()['pending']==[]
    assert j.ledger.snapshot()['revision']==2
    assert sum(c[0]=='place' for c in b.calls)==1


def test_c06_concurrent_same_allocation_and_equal_distinct_fills(ledgers):
    j=ledgers[3]['udit'];t=ticket(j);b,e=engine(j);send(e,t)
    qty=t['quantity']//2;stage_order(j,b,e,t,qty,'B1',status='OPEN');stage_order(j,b,e,t,qty,'B2',status='FILLED' if qty*2==t['quantity'] else 'OPEN')
    with ThreadPoolExecutor(max_workers=2) as pool:assert list(pool.map(lambda _:reopen(ledgers).sync_one('B1'),range(2)))==[True,True]
    assert j.sync_pending()['pending']==[]
    assert j.ledger.snapshot()['positions'][0]['quantity']==2*qty
    assert j.ledger.snapshot()['revision']==3


def test_revision_conflict_and_fee_amendment_real_ledger(ledgers,monkeypatch):
    j=ledgers[3]['udit'];r=execution(qty=28,fees=500,final=False);import_rows(j,[r],total={'A':28})
    real=j.ledger.submit;once=[True]
    def conflict(op):
        if once[0]:
            once[0]=False
            real(dict(id='concurrent-deposit-01',revision=op['revision'],event=dict(type='deposit',date='2026-12-15',amount=1000,reference='deposit')))
        return real(op)
    monkeypatch.setattr(j.ledger,'submit',conflict)
    assert j.sync_pending()['pending']==[];snap=j.ledger.snapshot();assert snap['charges']==500
    assert j.view(SEND)['accounting']['provisional_fee_symbols']==['A']
    j.correct_fees('L1',150);assert j.sync_pending()['pending']==[]
    new=j.ledger.snapshot();assert new['charges']==150 and new['cash']==snap['cash']+350
    assert len(new['positions'])==1 and new['positions'][0]['quantity']==28
    assert len(new['transactions'])==3 and new['revision']==4
    assert j.view(SEND)['accounting']['provisional_fee_symbols']==[]
    j.correct_fees('L1',150);assert j.sync_pending()['synced']==0


def test_locked_ledger_keeps_pending_and_reservation(ledgers,monkeypatch):
    j=ledgers[3]['udit'];t=ticket(j);b,e=engine(j);send(e,t);stage_order(j,b,e,t,t['quantity'],'B1')
    lock=sqlite3.connect(j.ledger.file);lock.execute('BEGIN IMMEDIATE')
    original=j.ledger.connect
    def quick():
        db=original();db.execute('PRAGMA busy_timeout=10');return db
    # Real UserLedger.connect executes CREATE IF NOT EXISTS; DB is already initialized.
    monkeypatch.setattr(j.ledger,'connect',quick)
    try:assert j.sync_pending()['pending']==['B1']
    finally:lock.rollback();lock.close()
    with j.store._connection() as db:assert db.execute('SELECT reserved_paise FROM order_intents').fetchone()[0]>0
    j=reopen(ledgers);assert j.sync_pending()['pending']==[];assert j.ledger.snapshot()['revision']==2
    assert sum(c[0]=='place' for c in b.calls)==1


def test_t04_partial_late_and_manual_completion_accounted(ledgers):
    j=ledgers[3]['udit'];import_rows(j,[execution(qty=100,day='2026-12-15')]);j.sync_pending()
    t=next_day_sell(j,'A',100);b,e=engine(j,SEND+timedelta(days=1));send(e,t);stage_order(j,b,e,t,60,'S60',status='OPEN',fees=100)
    assert j.sync_pending()['pending']==[] and j.ledger.snapshot()['positions'][0]['quantity']==40
    m=execution('MAN30',side='SELL',qty=30,fees=100,price=100000,day='2026-12-16')
    with pytest.raises(AccountingPending):j.stage_manual_sell(t['version'],m,client_id='101',is_session=session)
    stage_order(j,b,e,t,10,'S10',status='CANCELLED',fees=100)
    assert j.sync_pending()['pending']==[] and j.ledger.snapshot()['positions'][0]['quantity']==30
    # No completed loss until the full position is sold.
    assert j.ledger.snapshot()['strategy']['sold']==[]
    j.stage_manual_sell(t['version'],m,client_id='101',is_session=session)
    j.stage_manual_sell(t['version'],m,client_id='101',is_session=session)
    assert j.sync_pending()['pending']==[] and j.ledger.snapshot()['positions']==[]
    assert len(j.ledger.snapshot()['strategy']['sold'])==1 and j.ledger.snapshot()['strategy']['sold'][0]['netPnl']<0
    assert j.ownership()['owned']=={'A':0}
    with pytest.raises(AccountingPending):j.stage_manual_sell(t['version'],execution('EXTRA',side='SELL',qty=1,day='2026-12-16'),client_id='101',is_session=session)
    assert sum(c[0]=='place' for c in b.calls)==1


def test_confirmed_fill_estimates_fees_and_recovers_from_journal(ledgers):
    j=ledgers[3]['udit'];import_rows(j,[],empty=True);t=ticket(j);b,e=engine(j);send(e,t)
    corr=j.orders()[0]['correlation'];b.fill(corr,t['quantity'],'B1','FILLED')
    b.reports[corr]['trades'][0]['exchange_time']='2026-12-15 15:20:00';e.poll()
    from executor.portfolio import cnc_fee_estimate
    assert j.sync_confirmed({},trade_timezone='Asia/Kolkata')['pending_evidence']==[]
    assert j.ledger.snapshot()['revision']==2 and j.view(SEND)['accounting']['pending_count']==0
    assert j.ledger.snapshot()['charges']==cnc_fee_estimate('BUY',t['security_id'],t['quantity'],100000)
    assert j.sync_confirmed({},trade_timezone='Asia/Kolkata')['synced']==0
    assert j.view(SEND)['accounting']['provisional_fee_symbols']==[t['symbol']]
    j=reopen(ledgers)
    assert j.sync_confirmed({'B1':{'fees':250,'final':True}},trade_timezone='Asia/Kolkata')['pending']==[]
    assert j.ledger.snapshot()['charges']==250 and j.ledger.snapshot()['revision']==3
    assert j.sync_confirmed({'B1':{'fees':250,'final':True}},trade_timezone='Asia/Kolkata')['synced']==0
    assert j.sync_confirmed({'B1':{'fees':251,'final':True}},trade_timezone='Asia/Kolkata')['pending_evidence']==['B1']


def test_provisional_closed_loss_not_used_for_new_buy_until_corrected(ledgers):
    from executor.strategy import risk_for
    j=ledgers[3]['udit'];import_rows(j,[execution(qty=28,fees=500,final=False)],total={'A':28});j.sync_pending()
    t=next_day_sell(j,'A',28);b,e=engine(j,SEND+timedelta(days=1));send(e,t,sellable=28);stage_order(j,b,e,t,28,'S1',fees=0)
    j.sync_pending();snap=j.ledger.snapshot();assert snap['strategy']['sold'][0]['netPnl']==-5
    def eligible():return j.eligibility(broker_cash=1000000,strategy_cash=1000000,broker_delivery={},personal_quantity={})['eligible_strategy_cash_paise']
    assert eligible() is None
    j.correct_fees('L1',0);assert j.sync_pending()['pending']==[]
    snap=j.ledger.snapshot();assert snap['strategy']['sold'][0]['netPnl']==0 and eligible()==1000000
    risk=risk_for(snap['strategy'],['2026-12-14','2026-12-15','2026-12-16'],'2026-12-16')
    assert risk['known'] and risk['streak']==0


def test_missing_or_wrong_exchange_timestamp_remains_pending(ledgers):
    j=ledgers[3]['udit'];t=ticket(j);b,e=engine(j);send(e,t)
    corr=j.orders()[0]['correlation'];b.fill(corr,t['quantity'],'B1','FILLED')
    b.reports[corr]['trades'][0]['exchange_time']='2026-12-14 15:20:00';e.poll()
    assert j.sync_confirmed({'B1':{'fees':500,'final':True}},trade_timezone='Asia/Kolkata')['pending_evidence']==['B1']
    assert j.ledger.snapshot()['revision']==1


def test_foreign_actual_ledger_and_ambiguous_manual_trade(ledgers):
    j,a=ledgers[3]['udit'],ledgers[3]['aman']
    with pytest.raises(ValueError):PortfolioJournal(j.store,a.ledger)
    existing=dict(type='buy',date='2026-12-15',symbol='A',quantity=28,price=100000,fees=1000,reference='manual-unmapped',sector='Auto',signalDate='2026-12-14')
    j.ledger.submit(dict(id='existing-manual-buy-001',revision=1,event=existing));before=j.ledger.snapshot()
    import_rows(j,[execution(qty=28)],total={'A':28})
    assert j.sync_pending()['pending']==['L1'] and j.ledger.snapshot()==before
    assert not j.view(SEND)['accounting']['import_confirmed']
    j.link_existing('L1','existing-manual-buy-001')
    assert j.sync_pending()['pending']==[] and j.ledger.snapshot()==before
    assert j.view(SEND)['accounting']['import_confirmed']


def test_existing_ledger_charges_not_replaced_by_unverified_estimate(ledgers):
    j=ledgers[3]['udit']
    existing=dict(type='buy',date='2026-12-15',symbol='A',quantity=28,price=100000,fees=200,reference='manual-confirmed',sector='Auto',signalDate='2026-12-14')
    j.ledger.submit(dict(id='existing-manual-buy-002',revision=1,event=existing));before=j.ledger.snapshot()
    import_rows(j,[execution(qty=28,fees=1000,final=False,existing_id='existing-manual-buy-002')],total={'A':28})
    assert j.sync_pending()['pending']==['L1'] and j.ledger.snapshot()==before
    j.correct_fees('L1',200)
    assert j.sync_pending()['pending']==[] and j.ledger.snapshot()==before


def test_market_sell_close_card_requires_synced_ledger(ledgers):
    j=ledgers[3]['udit'];import_rows(j,[execution(qty=28,price=90000)],total={'A':28});j.sync_pending()
    t=next_day_sell(j,'A',28);b,e=engine(j,SEND+timedelta(days=1));send(e,t,sellable=28)
    stage_order(j,b,e,t,28,'SELL-CARD-28')
    assert j.closing_execution(j.orders()[0]) is None
    assert not j.sync_pending()['pending']
    result=j.closing_execution(j.orders()[0]);assert result['position_closed'] and result['open_quantity']==0
    assert result['entry_price']=='900.00' and result['gross_realized_paise']==280000 and result['filled']==28


def test_web_starting_holdings_link_existing_and_exclude_personal(ledgers):
    j=ledgers[3]['udit']
    existing=dict(type='buy',date='2026-12-15',symbol='A',quantity=28,price=100000,fees=1000,reference='manual-confirmed',sector='Auto',signalDate='2026-12-14')
    j.ledger.submit(dict(id='web-existing-buy-001',revision=1,event=existing))
    before=j.ledger.snapshot()
    snap={'digest':'a'*64,'rows':[{'symbol':'A','quantity':30}],'ledger_revision':before['revision']}
    with pytest.raises(AccountingPending):j.confirm_starting_holdings(snap,{'A':30})
    digest=j.confirm_starting_holdings(snap,{'A':28})
    assert j.confirm_starting_holdings(snap,{'A':28})==digest
    assert j.ledger.snapshot()==before
    assert j.ownership(before)['owned']=={'A':28}
    assert j.ownership(before)['personal_imported']=={'A':2}


def test_web_confirm_empty_does_not_create_trade(ledgers):
    j=ledgers[3]['udit'];before=j.ledger.snapshot()
    snap={'digest':'a'*64,'rows':[],'ledger_revision':before['revision']}
    with pytest.raises(ValueError):j.confirm_starting_holdings(snap,{})
    j.confirm_starting_holdings(snap,{},confirm_empty=True)
    assert j.ledger.snapshot()==before and j.view(SEND)['accounting']['import_confirmed']
