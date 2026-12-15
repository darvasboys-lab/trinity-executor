"""Phase 09 read-only Dhan books, explicitly authorized mock order contract, timers."""
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
import hashlib
import json
import subprocess
import sys

import httpx
import pytest

from executor.account_store import AccountStore
from executor.dhan import DhanReader,DhanError,normalize_delivery,external_commitments
from executor.execution import ExecutionJournal,OfflineExecutor,DefiniteRejection,payload
from executor.instruments import Instrument
from executor.jobs import live_eligibility,reconcile_daybook,rehearsal_root,Operations,production_cli
from executor.portfolio import cnc_fee_estimate,delivery_quantity
from test_execution import ticket,send,SEND,CUT
from test_g_audit import route_config
from test_ticket_journal import stores,prepare
from test_portfolio import ledgers,execution,import_rows
from test_prestaging_readonly import FUNDS
from test_tickets import NOW

MASTER={s:{Instrument(s,i,Decimal('.10'))} for i,s in enumerate('ABC',1)}
INSTR={s:next(iter(v)) for s,v in MASTER.items()}


def holding(symbol='A',sid=1,dp=30,t1=0,available=30,collateral=0):
    return dict(exchange='ALL',tradingSymbol=symbol,securityId=str(sid),totalQty=dp+t1,dpQty=dp,t1Qty=t1,availableQty=available,collateralQty=collateral)


def position(buys,sells):
    return dict(dhanClientId='101',tradingSymbol='A',securityId='1',exchangeSegment='NSE_EQ',productType='CNC',dayBuyQty=buys,daySellQty=sells,netQty=buys-sells,carryForwardBuyQty=0,carryForwardSellQty=0)


def order(oid='EXTERNAL1',corr='ext1',symbol='B',sid=2,side='BUY',quantity=10,filled=2,status='PART_TRADED',price=1020):
    return dict(dhanClientId='101',orderId=oid,correlationId=corr,tradingSymbol=symbol,securityId=str(sid),transactionType=side,exchangeSegment='NSE_EQ',productType='CNC',validity='DAY',orderType='LIMIT' if side=='BUY' else 'MARKET',afterMarketOrder=False,quantity=quantity,filledQty=filled,remainingQuantity=quantity-filled,orderStatus=status,price=price if side=='BUY' else 0)


def trade(row,qty=2,ref='T1',price=1000):
    return {**{k:row[k] for k in ('dhanClientId','orderId','securityId','tradingSymbol','transactionType','exchangeSegment','productType','orderType')},'exchangeOrderId':'EXCH-'+row['orderId'],'exchangeTradeId':ref,'tradedQuantity':qty,'tradedPrice':price,'exchangeTime':'2026-12-15 15:21:00'}


def reader_for(*,holdings=(),positions=(),orders=(),trades=(),funds=FUNDS,fail=(),seen=None):
    records={'/v2/profile':{'dhanClientId':'101'},'/v2/holdings':list(holdings),'/v2/positions':list(positions),'/v2/orders':list(orders),'/v2/trades':list(trades),'/v2/fundlimit':funds}
    def handler(req):
        assert req.method=='GET' and req.headers['client-id']=='101'
        if seen is not None:seen.append(req.url.path)
        if req.url.path in fail:return httpx.Response(503,json={})
        return httpx.Response(200,json=records[req.url.path])
    return DhanReader({'client_id':'101','access_token':'fixture'},httpx.MockTransport(handler))


@pytest.mark.parametrize('h,p,expected,total',[(holding(),[],30,30),(holding(available=2),[position(0,28)],2,2),(holding(available=30),[position(5,0)],30,35),(holding(available=30),[position(28,28)],2,30),(holding(dp=28,t1=2,available=30,collateral=3),[],25,30)])
def test_delivery_normalization_no_btst_or_double_subtraction(h,p,expected,total):
    d,t=normalize_delivery([h],p,INSTR)
    assert delivery_quantity(d['A'])==expected and d['A']['basis']=='net' and d['A']['movement']==0 and t['A']==total


def test_delivery_rejects_inconsistent_instrument_and_signed_movement():
    assert normalize_delivery([holding(sid=99)],[],INSTR)==({}, {})
    assert normalize_delivery([holding()],[dict(position(0,28),netQty=28)],INSTR)==({}, {})
    assert normalize_delivery([holding(),holding()],[],INSTR)==({}, {})


def test_external_reservation_exactly_once_and_market_unknown():
    r=order();other=order('OTHER','other','X',99,quantity=3,filled=0)
    sell=order('S','sell','A',1,'SELL',quantity=5,filled=0)
    known=[dict(correlation='ext1',order_id='EXTERNAL1',client_id='101',security_id=2,side='BUY',quantity=10,state='ACK',filled=2,order_type='LIMIT')]
    b,s,c,k=external_commitments([r,other,sell],known,INSTR,dict(A='Auto',B='IT',C='X'),cnc_fee_estimate)
    assert b=={} and s=={'A'} and c==3*102000+cnc_fee_estimate('BUY',99,3,102000) and k
    b,s,c,k=external_commitments([r],[],INSTR,dict(A='Auto',B='IT',C='X'),cnc_fee_estimate)
    assert b=={'B':'IT'} and c==8*102000+cnc_fee_estimate('BUY',2,8,102000)
    assert not external_commitments([dict(r,orderType='MARKET',price=0)],[],INSTR,dict(A='Auto',B='IT',C='X'),cnc_fee_estimate)[3]
    with pytest.raises(ValueError):external_commitments([dict(r,securityId='3')],known,INSTR,{},cnc_fee_estimate)


def test_live_collector_actual_ownership_and_cash_failure(ledgers):
    j=ledgers[3]['udit'];personal=[execution('PERSONAL',qty=2,day='2026-12-14')]
    for r in personal:r.pop('sector');r.pop('signal_date');r['purchase_close']=None
    import_rows(j,[execution('OWNED',qty=28)],personal=personal,total={'A':30});assert not j.sync_pending()['pending']
    plan=dict(ledger_revision=j.ledger.snapshot()['revision'],holdings=[dict(symbol='A',sector='Auto')],buy_candidates=[dict(symbol='B',sector='IT')])
    seen=[];reader=reader_for(holdings=[holding()],orders=[order()],seen=seen)
    eligible=live_eligibility(j,plan,reader,MASTER,clock=lambda:NOW)
    assert eligible['verified_sellable']=={'A':28} and eligible['open_buys']=={'B':'IT'}
    assert eligible['eligible_broker_cash_paise']==85025 and eligible['reserved_buy_paise']>0
    assert {'/v2/profile','/v2/orders','/v2/trades','/v2/holdings','/v2/positions','/v2/fundlimit'}<=set(seen)
    reader=reader_for(holdings=[holding()],fail=['/v2/fundlimit'])
    eligible=live_eligibility(j,plan,reader,MASTER,clock=lambda:NOW)
    assert eligible['verified_sellable']=={'A':28} and eligible['eligible_broker_cash_paise'] is None
    # Unmatched personal sale: do not infer that the remaining shares are ours.
    reader=reader_for(holdings=[holding()],positions=[position(0,2)],trades=[trade(order('X','x','A',1,'SELL'),2)])
    assert live_eligibility(j,plan,reader,MASTER,clock=lambda:NOW)['verified_sellable']=={}
    reader=reader_for(holdings=[holding()],fail=['/v2/holdings'])
    out=live_eligibility(j,plan,reader,MASTER,clock=lambda:NOW)
    assert out['verified_sellable']=={} and out['eligible_broker_cash_paise'] is None
    with pytest.raises(DhanError):live_eligibility(j,plan,reader_for(orders=[dict(order(),dhanClientId='202')]),MASTER,clock=lambda:NOW)


def test_reconcile_daybook_matches_actual_ledger_and_ignores_external(ledgers):
    from test_portfolio import engine
    j=ledgers[3]['udit'];import_rows(j,[],empty=True);t=ticket(j);b,e=engine(j);send(e,t)
    r=j.orders()[0];row=order(r['order_id'],r['correlation'],t['symbol'],t['security_id'],quantity=t['quantity'],filled=t['quantity'],status='TRADED',price=t['limit_price'])
    external=order('OTHER','outside','A',1,quantity=1,filled=1,status='TRADED')
    before=j.ledger.snapshot()
    # Missing exchange fill never becomes completed accounting.
    out=reconcile_daybook(j,reader_for(orders=[row],trades=[]),trade_timezone='Asia/Kolkata')
    assert out['unresolved_orders']==1 and j.ledger.snapshot()==before
    trades=[trade(row,t['quantity']),trade(external,1,'EXT')]
    out=reconcile_daybook(j,reader_for(orders=[row,external],trades=trades),trade_timezone='Asia/Kolkata')
    assert out['unresolved_orders']==0 and out['pending']==[] and out['pending_evidence']==[]
    snap=j.ledger.snapshot();assert snap['positions'][0]['quantity']==t['quantity'] and len(snap['positions'])==1
    reconcile_daybook(j,reader_for(orders=[row,external],trades=trades),trade_timezone='Asia/Kolkata')
    assert j.ledger.snapshot()==snap


@pytest.mark.parametrize('job,when',[('prepare','15:10:00'),('execute','15:20:00'),('cutoff','15:25:00'),('reconcile','15:30:00'),('maintenance','17:00:00'),('backup','18:00:00')])
def test_timer_and_service_templates(job,when):
    root=Path(__file__).resolve().parents[1]/'deploy';name='trinity-executor-'+job
    timer=(root/(name+'.timer.example')).read_text();service=(root/(name+'.service.example')).read_text()
    exp=next(x.split('=',1)[1] for x in timer.splitlines() if x.startswith('OnCalendar='))
    assert exp==('*-*-*' if job=='backup' else 'Mon..Fri *-*-*')+' '+when+' Asia/Kolkata'
    assert 'Persistent=false' in timer and 'AccuracySec=1s' in timer and 'Unit='+name+'.service' in timer
    subprocess.run(['systemd-analyze','calendar',exp],check=True,capture_output=True)
    assert 'User=@USER@' in service and 'UMask=0077' in service and 'NoNewPrivileges=true' in service
    assert ('scripts/backup.py daily' if job=='backup' else '-m executor.jobs '+job) in service


def test_signed_realized_money():
    assert Operations._signed_money(73575)=='+₹735.75'
    assert Operations._signed_money(-50000)=='-₹500.00'
    assert Operations._signed_money(0)=='₹0.00'
