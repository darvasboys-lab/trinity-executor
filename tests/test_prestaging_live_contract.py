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
from executor.execution import DhanLiveOrderAdapter,ExecutionJournal,OfflineExecutor,DefiniteRejection,payload,cnc_authorization,route_fingerprint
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


@pytest.fixture
def authorized(tmp_path):
    parent=tmp_path/'rehearsal';parent.mkdir(mode=0o700)
    root=rehearsal_root(parent/'executor',create=True);store=AccountStore(root,'udit')
    route_config(store);store.save_credentials(b'{"client_id":"101","access_token":"fixture"}')
    p=store.db.parent/'LIVE_CNC_APPROVED.local.json';p.write_text(json.dumps(dict(phase=10,user='udit',client_id='101',route_sha256=route_fingerprint(store),release_sha='a'*40,approved=True)));p.chmod(0o600)
    return store


def test_mock_authorized_lifecycle_with_fallback_and_market_sell(authorized):
    calls=[];data={};rows=[];clock=[SEND];cancel=[False]
    def handler(req):
        calls.append((req.method,req.url.path));assert req.headers['client-id']=='101'
        if req.method=='POST':
            request=json.loads(req.content);assert request['orderType']=='MARKET' and request['price']==0
            data.update(order('OID1',request['correlationId'],'A',1,'SELL',quantity=request['quantity'],filled=0,status='PENDING'))
            return httpx.Response(200,json={'orderId':'OID1','orderStatus':'PENDING'})
        if '/correlation/' in req.url.path or '/external/' in req.url.path:return httpx.Response(404)
        if req.url.path=='/v2/orders':return httpx.Response(200,json=[data])
        if req.method=='DELETE':cancel[0]=True;return httpx.Response(202)
        if req.url.path=='/v2/trades/OID1':return httpx.Response(200,json=rows)
        pytest.fail('Unexpected transport request')
    adapter=DhanLiveOrderAdapter(authorized,httpx.MockTransport(handler),fixture_release='a'*40)
    journal=ExecutionJournal(authorized);alerts=[];e=OfflineExecutor(journal,adapter,lambda u,r:alerts.append(r),lambda:clock[0])
    t=ticket(journal,'SELL');send(e,t)
    assert journal.orders()[0]['state']=='ACK'
    data.update(orderStatus='PART_TRADED',filledQty=60,remainingQuantity=40);rows.append(trade(data,60,'T1',999));e.poll()
    assert journal.orders()[0]['filled']==60
    clock[0]=CUT;e.cutoff();assert cancel[0] and alerts[0]['remaining']==40
    data.update(orderStatus='CANCELLED',filledQty=70,remainingQuantity=30);rows.append(trade(data,10,'T2',998));e.poll()
    r=journal.orders()[0];assert r['state']=='CANCELLED' and r['filled']==70 and r['cancel_state']=='CONFIRMED'
    assert sum(m=='POST' for m,_ in calls)==1 and sum(m=='DELETE' for m,_ in calls)==1


@pytest.mark.parametrize('code,body,expected',[(200,{'orderStatus':'REJECTED'},DefiniteRejection),(400,{'orderStatus':'REJECTED'},DefiniteRejection),(503,{'orderStatus':'REJECTED'},RuntimeError),(200,{'errorCode':'DH-999'},RuntimeError)])
def test_explicit_rejection_vs_unknown_no_retry(authorized,code,body,expected):
    calls=[]
    def handle(req):calls.append(req.method);return httpx.Response(code,json=body)
    adapter=DhanLiveOrderAdapter(authorized,httpx.MockTransport(handle),fixture_release='a'*40)
    p=payload(dict(product='CNC',side='BUY',quantity=2,security_id=1,limit_price='1020.0'),'corr','101',Decimal('.10'))
    with pytest.raises(expected):adapter.place(p)
    assert calls==['POST']


@pytest.mark.parametrize('code,body,expected',[(200,{},True),(202,None,True),(200,{'errorCode':'DH-999'},False),(200,{'status':'failure'},False)])
def test_cancel_acknowledgement_not_confirmation(authorized,code,body,expected):
    adapter=DhanLiveOrderAdapter(authorized,httpx.MockTransport(lambda _:httpx.Response(code,json=body) if body is not None else httpx.Response(code)),fixture_release='a'*40)
    adapter._observed.add('OID1');assert adapter.cancel('OID1') is expected


def test_direct_adapter_lock_even_with_authorization(authorized,monkeypatch):
    from executor.dhan import AccountRoute
    def never(*a,**k):pytest.fail('Real route must not be opened')
    monkeypatch.setattr(AccountRoute,'transport',never)
    a=DhanLiveOrderAdapter(authorized)
    p=payload(dict(product='CNC',side='BUY',quantity=2,security_id=1,limit_price='1020.0'),'corr','101',Decimal('.10'))
    with pytest.raises(PermissionError):a.place(p)
    with pytest.raises(PermissionError):a.cancel('OID1')
    with pytest.raises(PermissionError):a._call('POST','/orders', '{}')
    with pytest.raises(ValueError):DhanLiveOrderAdapter(authorized,fixture_release='a'*40)
    m=DhanLiveOrderAdapter(authorized,httpx.MockTransport(never),fixture_release='b'*40)
    with pytest.raises(PermissionError):m.place(p)


def test_production_cli_execute_cutoff_locked(stores,tmp_path,monkeypatch,capsys):
    from executor import jobs
    from executor.dhan import AccountRoute
    from argparse import Namespace
    root,u,a=stores;route_config(u.store);u.store.save_credentials(b'{"client_id":"101","access_token":"fixture"}')
    route_config(a.store,'connect_proxy',egress_proxy_url='https://proxy.example.test:8080');a.store.save_credentials(b'{"client_id":"202","access_token":"fixture"}')
    for j in (u,a):
        p=j.store.db.parent/'LIVE_CNC_APPROVED.local.json';p.write_text(json.dumps(dict(phase=10,user=j.user,client_id='101' if j.user=='udit' else '202',route_sha256=route_fingerprint(j.store),release_sha='a'*40,approved=True)));p.chmod(0o600)
        j.store.set_mode('Automatic');prepare(j)
    cal=tmp_path/'2026.json';cal.write_text('["2026-12-14","2026-12-15"]');cal.chmod(0o600)
    class Clock(datetime):
        at=SEND
        @classmethod
        def now(cls,tz=None):return cls.at.astimezone(tz) if tz else cls.at.replace(tzinfo=None)
    monkeypatch.setattr(jobs,'datetime',Clock)
    monkeypatch.setattr(AccountRoute,'transport',lambda *_:pytest.fail('Production locked job called broker'))
    for job,now in [('execute',SEND),('cutoff',CUT)]:
        Clock.at=now
        args=Namespace(job=job,root=root,calendar=[cal],calendar_sha256=[hashlib.sha256(cal.read_bytes()).hexdigest()],send_private=False)
        with pytest.raises(SystemExit):production_cli(args)
        result=json.loads(capsys.readouterr().out)
        assert all(not r['live_enabled'] and r['real_order_mutations']==0 and not r['live_authorization']['enabled'] for r in result)
    assert not ExecutionJournal(u.store).orders() and not ExecutionJournal(a.store).orders()


@pytest.mark.parametrize('job,when',[('prepare','15:10:00'),('execute','15:20:00'),('cutoff','15:25:00'),('reconcile','15:30:00'),('maintenance','17:00:00'),('backup','18:00:00')])
def test_timer_and_service_templates(job,when):
    root=Path(__file__).resolve().parents[1]/'deploy';name='trinity-executor-'+job
    timer=(root/(name+'.timer.example')).read_text();service=(root/(name+'.service.example')).read_text()
    exp=next(x.split('=',1)[1] for x in timer.splitlines() if x.startswith('OnCalendar='))
    assert exp==('*-*-*' if job in ('backup','maintenance') else 'Mon..Fri *-*-*')+' '+when+' Asia/Kolkata'
    assert 'Persistent=false' in timer and 'AccuracySec=1s' in timer and 'Unit='+name+'.service' in timer
    subprocess.run(['systemd-analyze','calendar',exp],check=True,capture_output=True)
    assert 'User=@USER@' in service and 'UMask=0077' in service and 'NoNewPrivileges=true' in service
    assert ('scripts/backup.py daily' if job=='backup' else '-m executor.jobs '+job) in service


def test_signed_realized_money():
    assert Operations._signed_money(73575)=='+₹735.75'
    assert Operations._signed_money(-50000)=='-₹500.00'
    assert Operations._signed_money(0)=='₹0.00'


def test_route_bound_gate_and_read_only_status(authorized,tmp_path):
    from test_g_audit import load_admin
    p=authorized.db.parent/'LIVE_CNC_APPROVED.local.json'
    assert cnc_authorization(authorized,fixture_release='a'*40)['enabled']
    assert not cnc_authorization(authorized)['enabled']
    assert not cnc_authorization(authorized,fixture_release='b'*40)['enabled']
    data=json.loads(p.read_text());data['route_sha256']='0'*64;p.write_text(json.dumps(data))
    assert not cnc_authorization(authorized,fixture_release='a'*40)['enabled']
    module=load_admin();root=authorized.db.parent.parent.parent
    before={x:x.read_bytes() for x in root.rglob('*') if x.is_file()}
    out=module.phase10_status(root,'udit')
    assert out['credentials_present'] and out['route_configured'] and not out['live_enabled'] and not out['import_confirmed']
    assert before=={x:x.read_bytes() for x in root.rglob('*') if x.is_file()}
    assert not module.phase10_status(tmp_path/'missing'/'executor','udit')['live_enabled']
    assert not (tmp_path/'missing').exists()


def test_authorized_runner_buy_timeout_reconcile_restart(authorized):
    from executor.jobs import authorized_cnc_job
    from test_tickets import inputs
    from executor.tickets import Quote
    from executor.execution import DhanLiveOrderAdapter
    clock=[SEND];calls=[];rows=[];book={}
    def transport(req):
        calls.append((req.method,req.url.path))
        if req.method=='POST':
            body=json.loads(req.content);assert body['transactionType']=='BUY' and body['orderType']=='LIMIT' and body['price']==1020
            book.update(order('ACK1',body['correlationId'],'B',2,quantity=body['quantity'],filled=0,status='PENDING',price=body['price']))
            raise httpx.ReadTimeout('Fixture accepted then lost response')
        if '/correlation/' in req.url.path:return httpx.Response(200,json=book) if book else httpx.Response(404)
        if '/external/' in req.url.path:return httpx.Response(404)
        if req.url.path=='/v2/orders':return httpx.Response(200,json=[book] if book else [])
        if req.url.path=='/v2/trades/ACK1':return httpx.Response(200,json=rows)
        pytest.fail('Unexpected transport request')
    j=ExecutionJournal(authorized);t=ticket(j)
    def current(user,day):return inputs()['plan']
    def collect(user,plan):
        x=inputs()
        for k in ('user','mode','now','plan'):x.pop(k)
        x['quotes']={s:Quote(q.security_id,q.segment,q.source,q.price,clock[0]-timedelta(seconds=2),clock[0]-timedelta(seconds=1)) for s,q in x['quotes'].items()}
        return dict(x,observed_at=clock[0])
    def adapter():return DhanLiveOrderAdapter(authorized,httpx.MockTransport(transport),fixture_release='a'*40)
    result=authorized_cnc_job(j,adapter(),'execute',clock=lambda:clock[0],sessions={'2026-12-15'},load_current=current,collect_inputs=collect)
    assert result['processed_candidates']==1 and j.orders()[0]['state']=='UNKNOWN'
    reopened=ExecutionJournal(AccountStore(authorized.db.parent.parent.parent,'udit'))
    book.update(orderStatus='TRADED',filledQty=t['quantity'],remainingQuantity=0);rows.append(trade(book,t['quantity']))
    authorized_cnc_job(reopened,adapter(),'execute',clock=lambda:clock[0],sessions={'2026-12-15'},load_current=current,collect_inputs=collect)
    assert reopened.orders()[0]['state']=='FILLED' and sum(m=='POST' for m,_ in calls)==1


@pytest.mark.parametrize('cmp,expected_tickets',[('100',3),('1000',0)])
def test_verified_dhan_budget_and_actual_allocation_are_separate(ledgers,monkeypatch,tmp_path,cmp,expected_tickets):
    from executor.portfolio import PortfolioJournal, AccountingPending
    from executor import execution as exec_module
    from executor.tickets import collect_trinity_inputs
    from test_tickets import inputs
    root,_,module,_=ledgers
    base=tmp_path/'unfunded-accounts';base.mkdir(mode=0o700)
    j=PortfolioJournal(AccountStore(root,'udit'),module.UserLedger('udit',base=base))
    j.store.set_capital(2000000)
    before=j.ledger.snapshot()
    plan=inputs()['plan'];plan.update(ledger_revision=before['revision'],funded=False,cash_paise=0,
        holdings=[],vacancies=3,buy_candidates=[dict(symbol=s,sector=k) for s,k in [('A','Auto'),('B','IT'),('C','Textile')]])
    funds=dict(dhanClientId='101',availabelBalance='979.46',withdrawableBalance='979.46',
               collateralAmount='0',receiveableAmount='0',blockedPayoutAmount='0')
    assert live_eligibility(j,plan,reader_for(funds=funds),MASTER,clock=lambda:NOW)['proposed_allocation_paise']==0
    import_rows(j,[],empty=True)
    eligible=live_eligibility(j,plan,reader_for(funds=funds),MASTER,clock=lambda:NOW)
    assert eligible['eligible_strategy_cash_paise']==0 and eligible['proposed_allocation_paise']==97946
    assert j.ledger.snapshot()==before
    def quotes(symbols,clock):
        return {s:dict(price=cmp,source='Yahoo Finance',quoteAt=(NOW-timedelta(seconds=2)).isoformat(),
                       receivedAt=(NOW-timedelta(seconds=1)).isoformat(),market_open=True) for s in symbols}
    x=collect_trinity_inputs(plan,master=MASTER,eligible=eligible,fee_reserve=cnc_fee_estimate,
                             clock=lambda:NOW,quote_fetch=quotes)
    view=j.prepare(plan,now=NOW,settings_generation=j.context()['settings_generation'],**x)
    assert view['eligible_buy_cash_paise']==97946 and len(view['tickets'])==expected_tickets
    assert j.ledger.snapshot()==before
    with pytest.raises(AccountingPending):j.record_prepared_cash_allocation(NOW)
    assert j.ledger.snapshot()==before
    monkeypatch.setattr(exec_module,'cnc_authorization',lambda *a,**k:{'enabled':True})
    assert j.record_prepared_cash_allocation(NOW)
    after=j.ledger.snapshot()
    assert after['cash']==after['netCapital']==97946 and after['funded'] and after['inception'] is None
    assert after['transactions'][0]['type']=='capital' and after['revision']==before['revision']+1
    with pytest.raises(AccountingPending):j.record_prepared_cash_allocation(NOW)
    assert j.ledger.snapshot()==after
    # Later genuine Dhan cash can complete the configured allocation, but
    # existing ledger cash and contributed capital must not be counted twice.
    plan.update(ledger_revision=after['revision'],funded=True,cash_paise=after['cash'])
    funds.update(availabelBalance='20000',withdrawableBalance='20000')
    eligible=live_eligibility(j,plan,reader_for(funds=funds),MASTER,clock=lambda:NOW)
    assert eligible['proposed_allocation_paise']==2000000-97946
    assert j.ledger.snapshot()==after
