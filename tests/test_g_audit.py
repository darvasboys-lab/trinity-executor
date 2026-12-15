"""G01–G12 independent audit regressions, no production network or ledger."""
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3

import httpx
import pytest
from executor.account_store import AccountStore
from executor.dhan import AccountRoute,DhanReader,DhanError,refresh_token,reader_for_account,totp,obtain_token,routed
from executor.execution import DhanOrderFixtureAdapter,ExecutionJournal
from executor.instruments import Instrument
from executor.jobs import Operations,execution_candidates,production_job
from executor.paths import initialize
from executor.portfolio import cnc_fee_estimate,uncertain_closed_sign
from executor.tickets import Quote,verified_price,TicketJournal
from test_execution import env,ticket,send,SEND,CUT
from test_ticket_journal import stores,prepare
from test_tickets import NOW
from test_portfolio import ledgers,execution,import_rows
from test_operations import env as operations_env


def route_config(store,mode='direct',**fields):
    defaults={'mode':mode,'client_id':'101' if store.db.parent.name=='udit' else '202','expected_ip':'8.8.4.4' if store.db.parent.name=='udit' else '1.1.1.1'}
    p=store.db.parent/'route.local.json';p.write_text(json.dumps(dict(defaults,**fields)));p.chmod(0o600)


@pytest.mark.parametrize('skew,age,good',[(2,1,True),(3,1,True),(4,1,False),(-60,1,True),(-60,6,False)])
def test_g01_receipt_freshness_and_skew(skew,age,good):
    received=SEND-timedelta(seconds=age)
    q=Quote(10,'NSE_EQ','Dhan','100',received+timedelta(seconds=skew),received)
    inst=Instrument('A',10,Decimal('.1'))
    if good:assert verified_price(inst,q,SEND,5)==Decimal(100)
    else:
        with pytest.raises(ValueError):verified_price(inst,q,SEND,5)


@pytest.mark.parametrize('scheme',['http','https'])
def test_g02_authenticated_proxy_encrypted(stores,monkeypatch,scheme):
    root,_,j=stores;store=j.store
    route_config(store,'connect_proxy',egress_proxy_url=f'{scheme}://proxy.example.test:8080')
    store.save_credentials(b'{"client_id":"202","access_token":"fake-token"}')
    admin=load_admin();admin.configure_proxy(store,{'proxy_username':'fixture-user','proxy_password':'fixture-pass'})
    cfg=json.loads(store.load_credentials());route=routed(store,cfg,None)
    assert 'fixture-pass' not in repr(route) and b'fixture-pass' not in store.db.read_bytes()
    assert b'fixture-user' not in (store.db.parent/'route.local.json').read_bytes()
    selected=[];monkeypatch.setattr(httpx,'HTTPTransport',lambda **kw:selected.append(kw))
    route.transport();proxy=selected[0]['proxy']
    assert str(proxy.url)==f'{scheme}://proxy.example.test:8080' and proxy.auth==('fixture-user','fixture-pass')
    assert selected[0]['trust_env'] is False and selected[0]['verify'] is True
    # Raw credential-bearing URLs still rejected in plaintext operator config.
    with pytest.raises(DhanError):AccountRoute.parse('aman',dict(mode='connect_proxy',client_id='202',expected_ip='1.1.1.1',proxy='http://u:p@proxy.example.test:80'))


def test_g03_echo_outage_does_not_block_renewal(stores,monkeypatch):
    _,j,_=stores;store=j.store;route_config(store);store.save_credentials(b'{"client_id":"101","access_token":"old"}')
    calls=[]
    def handler(req):
        calls.append(req.url.host+req.url.path)
        if req.url.host=='api.ipify.org':raise httpx.ConnectError('offline echo')
        if req.url.path.endswith('/RenewToken'):return httpx.Response(200,json={'dhanClientId':'101','accessToken':'new'})
        assert req.headers['access-token']=='new'
        return httpx.Response(200,json={'dhanClientId':'101','availableBalance':1})
    monkeypatch.setattr(AccountRoute,'transport',lambda self:httpx.MockTransport(handler))
    result=refresh_token(store)
    assert calls[0].endswith('/RenewToken') and result['token_issued'] and result['connected']
    assert result['egress_warning']=='egress_observation_failed' and result['observed_egress'] is None
    assert json.loads(store.load_credentials())['access_token']=='new'


@pytest.mark.parametrize('funds_response',[500,200])
def test_g04_profile_verified_reads_independent_of_funds(funds_response):
    calls=[]
    def handler(req):
        path=req.url.path;calls.append(path)
        if path.endswith('/fundlimit'):return httpx.Response(funds_response,json={'dhanClientId':'101','availableBalance':'bad'})
        if path.endswith('/profile'):return httpx.Response(200,json={'dhanClientId':'101'})
        if path.endswith(('/holdings','/positions')):return httpx.Response(200,json=[{'securityId':'10','totalQty':28}])
        return httpx.Response(200,json={'status':'success','data':{'NSE_EQ':{'10':{'last_price':100,'last_trade_time':'15/12/2026 15:20:00'}}}})
    r=DhanReader({'client_id':'101','access_token':'fake'},httpx.MockTransport(handler))
    with pytest.raises(DhanError):r.funds()
    assert r.holdings()[0]['totalQty']==28 and r.positions()
    assert r.ltp([10])['prices']['10']=='100' and r.quote_snapshot([10])['quotes']['10']['last_price']=='100'
    assert calls.count('/v2/fundlimit')==1 and calls.count('/v2/profile')==(1 if funds_response==500 else 0)
    calls.clear()
    independent=DhanReader({'client_id':'101','access_token':'fake'},httpx.MockTransport(handler))
    assert independent.holdings() and independent.positions() and independent.quote_snapshot([10])['quotes']
    assert '/v2/fundlimit' not in calls and calls[0]=='/v2/profile'
    wrong=DhanReader({'client_id':'101','access_token':'fake'},httpx.MockTransport(lambda req:httpx.Response(200,json={'dhanClientId':'202'})))
    with pytest.raises(DhanError,match='account_identity_mismatch'):wrong.holdings()


@pytest.mark.parametrize('status',[200,202])
def test_g05_cancel_ack_and_unknown_status(env,status):
    _,j,_,_,_,_=env;t=ticket(j,'SELL')
    order={'dhanClientId':'101','orderId':'OID','exchangeSegment':'NSE_EQ','productType':'CNC','orderType':'MARKET','validity':'DAY','securityId':'1','transactionType':'SELL','quantity':100,'filledQty':0,'orderStatus':'NEW_VENDOR_STATE'}
    def handler(req):
        if req.method=='POST':
            order['correlationId']=json.loads(req.content)['correlationId'];return httpx.Response(200,json={'orderId':'OID'})
        if req.method=='DELETE':return httpx.Response(status)
        if '/trades/' in req.url.path:return httpx.Response(200,json=[])
        return httpx.Response(200,json=order)
    from executor.execution import OfflineExecutor
    b=DhanOrderFixtureAdapter('udit','101',httpx.MockTransport(handler));e=OfflineExecutor(j,b,lambda *_:None,lambda:SEND)
    send(e,t);e.poll();assert j.orders()[0]['state']=='UNKNOWN' and j.orders()[0]['filled']==0
    assert b.cancel('OID') is True and j.orders()[0]['state']=='UNKNOWN'


def test_g06_service_environment():
    unit=(Path(__file__).resolve().parents[1]/'deploy/trinity-executor.service.example').read_text()
    assert 'TRINITY_PUBLIC_ORIGIN=@PUBLIC_HTTPS_ORIGIN@' in unit
    assert 'TRINITY_AUTH_DIR=@HOME@/Trinity/v2/auth' in unit and 'TRINITY_EXECUTOR_ROOT=' in unit


def test_g07_token_renewal_preserves_approved_ticket(stores):
    _,j,_=stores;store=j.store;store.save_credentials(b'{"client_id":"101","access_token":"old"}')
    t=prepare(j)['tickets'][0];j.approve(t['version'],NOW);before=j.context()
    def handler(req):
        if req.url.path.endswith('/RenewToken'):return httpx.Response(200,json={'dhanClientId':'101','accessToken':'new'})
        return httpx.Response(200,json={'dhanClientId':'101','availableBalance':1})
    assert refresh_token(store,httpx.MockTransport(handler))['connected']
    assert j.context()==before and j.view(SEND)['tickets'][0]['state']=='APPROVED'
    store.configure(mode='Manual Approval');assert j.context()==before
    store.set_capital(100);assert j.context()['settings_generation']==before['settings_generation']+1
    assert not j.view(SEND)['actionable']


def test_g08_fee_estimate_and_closed_sign():
    # ₹100,000 notional, both sides: tax/levies positive; SELL includes DP.
    buy=cnc_fee_estimate('BUY',10,100,100000);sell=cnc_fee_estimate('SELL',10,100,100000)
    assert buy>=11800 and sell>=11500
    provisional=[{'symbol':'A','date':'2026-12-15','fees':buy,'type':'buy','quantity':100,'price':100000}]
    def snapshot(net):return {'strategy':{'sold':[dict(symbol='A',bought='2026-12-15',date='2026-12-16',netPnl=net)]}}
    assert not uncertain_closed_sign(snapshot(500),provisional)
    assert not uncertain_closed_sign(snapshot(-500),provisional)
    assert uncertain_closed_sign(snapshot(-1),provisional)
    assert not uncertain_closed_sign(snapshot(0),provisional)


def load_admin():
    path=Path(__file__).resolve().parents[1]/'scripts/portfolio_admin.py'
    spec=importlib.util.spec_from_file_location('portfolio_admin_fixture',path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


def test_g09_explicit_empty_and_import_fee_cli_core(ledgers):
    _,_,_,accounts=ledgers;admin=load_admin();u=accounts['udit'];a=accounts['aman']
    for j,cid in ((u,'101'),(a,'202')):
        j.store.save_credentials(json.dumps({'client_id':cid,'access_token':'fake'}).encode())
    route_config(u.store);route_config(a.store,'bind',source_ip='10.1.0.2')
    master={'A':{Instrument('A',1,Decimal('.1'))}}
    empty=dict(action='import',verified=True,user='udit',client_id='101',verified_empty=True,trades=[],broker_total={})
    assert admin.apply_manifest(u.store,u.ledger,empty,master=master,sessions=set())['pending']==[]
    assert admin.apply_manifest(u.store,u.ledger,empty,master=master,sessions=set())['synced']==0
    with pytest.raises(ValueError):admin.apply_manifest(a.store,a.ledger,empty,master=master,sessions=set())
    row=execution(user='aman',qty=28,final=False,fees=1000)
    capture=dict(action='import',verified=True,user='aman',client_id='202',trades=[row],broker_total={'A':28})
    assert admin.apply_manifest(a.store,a.ledger,capture,master=master,sessions={'2026-12-14','2026-12-15'})['synced']==1
    assert admin.apply_manifest(a.store,a.ledger,capture,master=master,sessions={'2026-12-14','2026-12-15'})['synced']==0
    fee=dict(action='final-fees',verified=True,user='aman',client_id='202',fees=[dict(ref='L1',fees=400,verified=True,contract_note_reference='fixture-note')])
    assert admin.apply_manifest(a.store,a.ledger,fee)['pending']==[]
    assert a.ledger.snapshot()['charges']==400 and a.ledger.snapshot()['positions'][0]['quantity']==28
    assert not u.ledger.snapshot()['positions']


def test_g10_reprice_delivery_digest_and_stale_send(operations_env):
    _,auth,u,_=operations_env;calls=[];resolve=lambda _: '101';send_fn=lambda c,t:calls.append((c,t))
    plan=dict(user='udit',trade_date='2026-12-15',mode='Automatic',tickets=[dict(version='a',side='BUY',symbol='A',quantity=10,limit_price='100',state='PREVIEW')])
    assert u.ticket_message(plan,NOW,resolve=resolve,send=send_fn)
    assert u.ticket_message(plan,NOW+timedelta(seconds=1),resolve=resolve,send=send_fn)
    plan['tickets'][0].update(version='b',limit_price='101')
    assert u.ticket_message(plan,NOW+timedelta(minutes=1),resolve=resolve,send=send_fn)
    assert len(calls)==2
    # Crash after durable SENDING, before recorded outcome. No blind replay.
    with u.store._connection() as db:
        db.execute("INSERT INTO job_runs VALUES(?,?, 'delivery',?,'SENDING',?,?,1)",('udit','crashed',json.dumps({'text':'old'}),NOW.isoformat(timespec='microseconds'),hashlib.sha256(b'101').hexdigest()))
    later=NOW+timedelta(seconds=31)
    assert not u.deliver('crashed','old',later,resolve=resolve,send=send_fn)
    with u.store._connection() as db:assert db.execute("SELECT state FROM job_runs WHERE key='crashed'").fetchone()[0]=='UNKNOWN'
    assert len(calls)==2
    u.resolve_delivery('crashed',later,delivered=False)
    assert u.deliver('crashed','old',later,resolve=resolve,send=send_fn) and len(calls)==3


@pytest.mark.parametrize('mode',['Manual Approval','Automatic','Paused'])
def test_g10_production_execute_remains_locked(stores,mode):
    _,j,_=stores;store=j.store;store.set_mode(mode)
    view=prepare(j)
    if mode=='Manual Approval':j.approve(view['tickets'][0]['version'],NOW)
    before=j.view(SEND);out=production_job(store,'execute',clock=lambda:SEND,sessions={'2026-12-15'})
    assert out['live_enabled'] is False and out['real_order_mutations']==0
    assert out['eligible_tickets']==(0 if mode=='Paused' else 1) and out['reason'].startswith('LOCKED')
    assert not ExecutionJournal(store).orders() and j.view(SEND)['tickets']==before['tickets']


@pytest.mark.parametrize('http_status,at,adjacent',[(400,59,89),(401,61,31),(200,61,31)])
def test_g11_single_adjacent_retry_no_ambiguous_replay(http_status,at,adjacent):
    secret='GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ';cfg=dict(client_id='101',pin='1234',totp_secret=secret);codes=[]
    def handler(req):
        codes.append(req.url.params['totp'])
        if len(codes)==1:return httpx.Response(http_status,json={'status':'error','message':'Invalid TOTP'})
        return httpx.Response(200,json={'accessToken':'new','dhanClientId':'101'})
    assert obtain_token(cfg,httpx.MockTransport(handler),now=at)['access_token']=='new'
    assert codes==[totp(secret,at),totp(secret,adjacent)]
    codes.clear()
    def timeout(req):codes.append('attempt');raise httpx.ReadTimeout('unknown')
    with pytest.raises(DhanError):obtain_token(cfg,httpx.MockTransport(timeout),now=59)
    assert codes==['attempt']


@pytest.mark.parametrize('state',['CANCELLED','EXPIRED'])
def test_g12_terminal_zero_buy_releases_immediately(env,state):
    root,j,b,e,_,_=env;t=ticket(j);send(e,t);corr=j.orders()[0]['correlation'];b.reports[corr]['status']=state;e.poll()
    with j.store._connection() as db:
        assert db.execute('SELECT reserved_paise FROM order_intents WHERE version=?',(t['version'],)).fetchone()[0]==0
        db.execute('UPDATE order_intents SET reserved_paise=123 WHERE version=?',(t['version'],))
    reopened=ExecutionJournal(AccountStore(root,'udit'))
    with reopened.store._connection() as db:assert db.execute('SELECT reserved_paise FROM order_intents WHERE version=?',(t['version'],)).fetchone()[0]==0


def test_g08_provisional_closed_winner_does_not_block_other_buy(ledgers):
    from test_portfolio import next_day_sell,engine,stage_order
    j=ledgers[3]['udit'];import_rows(j,[execution(qty=28,fees=500,final=False)],total={'A':28});j.sync_pending()
    t=next_day_sell(j,'A',28);b,e=engine(j,SEND+timedelta(days=1));send(e,t,sellable=28)
    corr=j.orders()[0]['correlation'];b.fill(corr,28,'S1','FILLED');b.reports[corr]['trades'][0].update(price_paise=110000,exchange_time='2026-12-16 15:20:00');e.poll()
    assert j.sync_confirmed({},trade_timezone='Asia/Kolkata')['pending']==[]
    snap=j.ledger.snapshot();assert snap['strategy']['sold'][0]['netPnl']>0
    result=j.eligibility(broker_cash=1000000,strategy_cash=1000000,broker_delivery={},personal_quantity={})
    assert result['eligible_strategy_cash_paise']==1000000
    assert j.view(SEND)['accounting']['pending_count']==0


@pytest.mark.parametrize('job',['prepare','execute','cutoff','reconcile','maintenance'])
def test_g10_cli_dispatch(job,monkeypatch,tmp_path):
    import sys
    from executor import jobs
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    seen=[];monkeypatch.setattr(jobs,'production_cli',lambda args:seen.append((args.job,args.root)))
    monkeypatch.setattr(sys,'argv',['jobs',job,'--root',str(root)]);jobs.main()
    assert seen==[(job,root)]


def test_g10_prepare_reconcile_maintenance_dispatch(stores):
    _,j,_=stores;store=j.store;calls=[]
    def prep(s):calls.append('prepare');return prepare(j)
    def recon(s):calls.append('reconcile');return {'synced':0,'pending':[],'pending_evidence':[]}
    def maint(s):calls.append('maintenance');return {'token_refreshed':True,'pending':[]}
    sessions={'2026-12-15'}
    p=production_job(store,'prepare',clock=lambda:NOW,sessions=sessions,prepare=prep)
    assert p['outcome']=='OK' and p['tickets']==1
    out=production_job(store,'cutoff',clock=lambda:CUT,sessions=set());assert out['reason'].startswith('LOCKED') and out['real_order_mutations']==0
    assert production_job(store,'reconcile',clock=lambda:NOW.replace(minute=30),sessions=set(),reconcile=recon)['outcome']=='OK'
    assert production_job(store,'maintenance',clock=lambda:NOW.replace(hour=17,minute=0),sessions=set(),maintain=maint)['outcome']=='OK'
    assert calls==['prepare','reconcile','maintenance']


def test_g09_cli_requires_apply_and_private_manifest(ledgers,monkeypatch,tmp_path,capsys):
    import sys
    root,_,_,js=ledgers;j=js['udit'];admin=load_admin();j.store.save_credentials(b'{"client_id":"101","access_token":"fixture"}');route_config(j.store)
    manifest=dict(action='import',verified=True,user='udit',client_id='101',verified_empty=True,trades=[],broker_total={})
    file=tmp_path/'manifest.local.json';file.write_text(json.dumps(manifest));file.chmod(0o600)
    master=tmp_path/'master.csv';master.write_text('SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_SERIES,SEM_LOT_UNITS\nNSE,E,1,EQUITY,A,10,EQ,1\n');master.chmod(0o600)
    cal=tmp_path/'2026.json';cal.write_text('["2026-12-14","2026-12-15"]');cal.chmod(0o600)
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    args=['portfolio_admin','import','--root',str(root),'--user','udit','--input',str(file),'--sha256',digest(file),'--master',str(master),'--master-sha256',digest(master),'--calendar',str(cal),'--calendar-sha256',digest(cal)]
    monkeypatch.setattr(admin,'existing_ledger',lambda *args:j.ledger)
    monkeypatch.setattr(sys,'argv',args)
    with pytest.raises(SystemExit):admin.main()
    assert not j.view(NOW)['accounting']['import_confirmed']
    monkeypatch.setattr(sys,'argv',args+['--apply']);admin.main()
    assert json.loads(capsys.readouterr().out)['ok']
    assert j.view(NOW)['accounting']['import_confirmed']


def test_g02_proxy_secret_not_exposed_by_http(stores,monkeypatch):
    from fastapi.testclient import TestClient
    from executor.app import create_app,PREFIX
    from executor.auth import SessionAuth
    from test_phase02 import headers,ORIGIN
    root,_,j=stores;store=j.store;route_config(store,'connect_proxy',egress_proxy_url='http://proxy.example.test:80')
    store.save_credentials(b'{"client_id":"202","access_token":"fixture"}');load_admin().configure_proxy(store,{'proxy_username':'secret-user','proxy_password':'secret-pass'})
    auth=SessionAuth(ORIGIN,transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'authenticated':True,'user':'aman','csrf':'aman-csrf'})))
    client=TestClient(create_app(root,auth,clock=lambda:NOW))
    resp=client.post(PREFIX+'/setup',headers=headers('aman'),json={'credentials':{'client_id':'202','access_token':'renewed'}})
    assert resp.status_code==200 and 'secret-user' not in resp.text and 'secret-pass' not in resp.text
    assert json.loads(store.load_credentials())['proxy_password']=='secret-pass'
    assert 'secret-pass' not in client.get(PREFIX+'/status',headers=headers('aman')).text


def test_rehearsal_cli_forwards_recorded_provider(monkeypatch,tmp_path,capsys):
    import sys
    path=Path(__file__).resolve().parents[1]/'scripts/rehearse.py';spec=importlib.util.spec_from_file_location('rehearse_fixture',path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    root=tmp_path/'rehearsal'/'executor';calls=[];provider=lambda *args:None
    monkeypatch.setattr(m,'rehearsal_root',lambda p:p)
    monkeypatch.setattr(m,'bind_delivery_mode',lambda *a,**k:None)
    monkeypatch.setattr(m,'reviewed_sessions',lambda *args:frozenset({'2026-12-15'}))
    def capture(r,p,h,s):calls.append((r,p,h,s));return provider
    monkeypatch.setattr(m,'recorded_provider',capture)
    def tick(r,s,**kwargs):
        assert kwargs['provider'] is provider
        return [dict(user=u,reason='Verification only',real_broker_calls=0,orders=[]) for u in ('udit','aman')]
    monkeypatch.setattr(m,'rehearsal_tick',tick)
    monkeypatch.setattr(sys,'argv',['rehearse','--root',str(root),'--calendar',str(tmp_path/'calendar.json'),'--calendar-sha256','a'*64,'--recorded',str(tmp_path/'recorded.local.json'),'--recorded-sha256','b'*64])
    m.main();assert len(calls)==1 and json.loads(capsys.readouterr().out)['input_mode']=='RECORDED'
