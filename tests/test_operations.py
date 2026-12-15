from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from pathlib import Path
import sqlite3
import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient
from executor.account_store import AccountStore
from executor.app import create_app,PREFIX
from executor.auth import SessionAuth
from executor.jobs import Operations,pairing,TelegramSender,DeliveryRejected,DeliveryUnknown
from executor.paths import initialize
from executor.tickets import IST,TicketJournal

NOW=datetime(2026,12,15,15,10,tzinfo=IST)

@pytest.fixture
def env(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    auth=tmp_path/'auth';auth.mkdir(mode=0o700);db=auth/'users.sqlite3'
    with sqlite3.connect(db) as c:
        c.execute('CREATE TABLE users(id TEXT PRIMARY KEY,pw BLOB,chat TEXT UNIQUE)')
        c.executemany('INSERT INTO users VALUES(?,?,?)',[('udit',b'test','101'),('aman',b'test','202')])
    db.chmod(0o600)
    return root,auth,Operations(AccountStore(root,'udit')),Operations(AccountStore(root,'aman'))


def test_pairing_private_read_only(env):
    _,auth,_,_=env;db=auth/'users.sqlite3';before=db.read_bytes()
    assert pairing(auth,'udit')=='101' and pairing(auth,'aman')=='202'
    assert before==db.read_bytes()
    with pytest.raises(ValueError):pairing(auth,'../aman')
    db.chmod(0o644)
    with pytest.raises(PermissionError):pairing(auth,'udit')


def test_d04_actual_runner_stale_not_http(env):
    _,_,u,a=env
    assert u.view(NOW)['runner']['state']=='NOT_OBSERVED'
    u.heartbeat(NOW,NOW+timedelta(minutes=10),job='prepare',outcome='OK')
    assert u.view(NOW)['runner']['state']=='OK'
    later=NOW+timedelta(minutes=11)
    assert u.view(later)['runner']['state']=='STALE'
    assert u.view(later)['runner']['observed_at']==NOW.isoformat(timespec='microseconds')
    assert a.view(later)['runner']['state']=='NOT_OBSERVED'


def test_d05_definite_failure_retry_only_notification(env):
    _,auth,u,a=env;calls=[]
    def resolve(user):return pairing(auth,user)
    def send(chat,text):
        calls.append((chat,text))
        if len(calls)==1:raise DeliveryRejected('failed')
    assert not u.deliver('test:1','private Udit',NOW,resolve=resolve,send=send)
    assert u.view(NOW)['telegram']['deliveries'][0]['state']=='FAILED'
    reopened=Operations(u.store)
    assert reopened.deliver('test:1','changed',NOW,resolve=resolve,send=send)
    assert reopened.deliver('test:1','changed',NOW,resolve=resolve,send=send)
    assert calls==[('101','private Udit'),('101','private Udit')]
    assert a.view(NOW)['telegram']['deliveries']==[]


def test_d01_changed_pairing_never_moves_pending_delivery(env):
    _,auth,u,_=env;ctx=TicketJournal(u.store).context();calls=[]
    def send(chat,text):calls.append(chat);raise DeliveryRejected()
    resolve=lambda user:pairing(auth,user)
    assert not u.deliver('test:1','original',NOW,resolve=resolve,send=send)
    with sqlite3.connect(auth/'users.sqlite3') as db:db.execute("UPDATE users SET chat='303' WHERE id='udit'")
    assert not u.deliver('test:1','original',NOW,resolve=resolve,send=send)
    assert calls==['101'] and resolve('udit')=='303'
    assert u.view(NOW,True)['telegram']['deliveries'][0]['state']=='PAIRING_CHANGED'
    assert TicketJournal(u.store).context()==ctx


def test_ambiguous_and_concurrent_delivery_no_replay(env):
    _,auth,u,_=env;calls=[];lock=threading.Lock()
    def send(chat,text):
        with lock:calls.append(chat)
        raise DeliveryUnknown()
    def attempt(_):return Operations(u.store).deliver('test:1','private',NOW,resolve=lambda user:pairing(auth,user),send=send)
    with ThreadPoolExecutor(max_workers=2) as pool:assert list(pool.map(attempt,range(2)))==[False,False]
    assert calls==['101'] and u.view(NOW)['telegram']['deliveries'][0]['state']=='UNKNOWN'
    assert not attempt(0) and calls==['101']


def test_t04_messages_and_dry_run_namespace(env):
    _,auth,u,a=env;calls=[];resolve=lambda user:pairing(auth,user);send=lambda c,t:calls.append((c,t))
    plan=dict(user='udit',trade_date='2026-12-15',mode='Manual Approval',tickets=[dict(side='SELL',symbol='ABC',quantity=100,limit_price='99.95',state='PREVIEW')])
    assert u.ticket_message(plan,NOW,resolve=resolve,send=send,dry_run=True)
    assert 'TEST MODE' in calls[-1][1] and 'no approval or order' in calls[-1][1]
    assert u.ticket_message(plan,NOW,resolve=resolve,send=send)
    event=dict(user='udit',symbol='ABC',order_ref='order1',filled=60,remaining=40,timestamp='2026-12-15T15:25:00+05:30',status='PARTIAL',cancel_state='NOT_REQUESTED')
    cutoff=NOW+timedelta(minutes=15)
    u.incomplete_sell(event,cutoff,resolve=resolve,send=send)
    assert 'Filled 60/100' in calls[-1][1] and 'Remaining 40' in calls[-1][1] and 'Cancellation NOT_REQUESTED' in calls[-1][1]
    with pytest.raises(ValueError):a.incomplete_sell(event,cutoff,resolve=resolve,send=send)
    with pytest.raises(ValueError):u.incomplete_sell({**event,'remaining':0},cutoff,resolve=resolve,send=send)
    plan.update(orders=[dict(side='SELL',symbol='ABC',quantity=100,filled=70,state='CANCELLED',cancel_state='CONFIRMED')],accounting=dict(pending_count=1,provisional_fee_symbols=['ABC']))
    assert u.closing_message(plan,NOW+timedelta(minutes=20),resolve=resolve,send=send)
    assert 'filled 70/100' in calls[-1][1] and 'Accounting pending: 1' in calls[-1][1]
    assert all(c=='101' for c,_ in calls)


def test_telegram_http_contract_no_secret_echo():
    token='123:test-token';calls=[]
    def handler(req):
        calls.append(req);assert req.method=='POST' and req.url.host=='api.telegram.org'
        assert json.loads(req.content)['chat_id']=='101'
        return httpx.Response(200,json={'ok':True,'result':{'chat':{'id':101,'type':'private'}}})
    TelegramSender(token,httpx.MockTransport(handler))('101','hello')
    assert len(calls)==1
    with pytest.raises(DeliveryRejected):TelegramSender(token,httpx.MockTransport(lambda r:httpx.Response(403,json={'ok':False})))('101','hello')
    with pytest.raises(DeliveryUnknown) as e:TelegramSender(token,httpx.MockTransport(lambda r:httpx.Response(200,json={'ok':True,'result':{'chat':{'id':202,'type':'private'}}})))('101','hello')
    assert token not in str(e.value)


def test_a04_status_local_and_account_isolated(env,monkeypatch):
    root,auth,u,a=env
    u.observe(NOW,signal_date='2026-12-14',broker_checked_at=NOW,connected=True,funds={'equity_paise':1234,'secret':'never-echo'},holdings=[{'symbol':'ABC','quantity':28,'personal_quantity':2,'secret':'never-echo'}],history=[],reason='Verified')
    u.heartbeat(NOW,NOW+timedelta(minutes=1),job='prepare',outcome='OK')
    def session(req):
        user=req.headers['cookie'].split('=',1)[1]
        return httpx.Response(200,json={'authenticated':True,'user':user,'csrf':user+'-csrf'})
    app=create_app(root,SessionAuth('https://trinity.example.test',transport=httpx.MockTransport(session)),clock=lambda:NOW+timedelta(minutes=2),auth_dir=auth)
    client=TestClient(app)
    monkeypatch.setattr('executor.app.test_connection',lambda *_:pytest.fail('UI status called Dhan'))
    def headers(user):return {'Cookie':'__Host-trinity='+user,'Sec-Fetch-Site':'same-origin'}
    for _ in range(10):
        r=client.get(PREFIX+'/status',headers=headers('udit'));assert r.status_code==200
        o=r.json()['operations'];assert o['runner']['state']=='STALE' and o['telegram']['paired'] is True
        assert o['observation']['holdings'][0]['quantity']==28 and 'never-echo' not in r.text
        assert r.json()['live_enabled'] is False
        assert client.get(PREFIX+'/plan',headers=headers('udit')).status_code==200
    assert client.get(PREFIX+'/status',headers=headers('aman')).json()['operations']['observation'] is None
    assert client.get(PREFIX+'/status',headers={'Sec-Fetch-Site':'same-origin'}).status_code==401


def test_no_signal_dry_run_and_unpaired(env):
    _,auth,u,_=env;calls=[];plan=dict(user='udit',trade_date='2026-12-15',mode='Paused',tickets=[])
    with sqlite3.connect(auth/'users.sqlite3') as db:db.execute("UPDATE users SET chat=NULL WHERE id='udit'")
    assert not u.ticket_message(plan,NOW,resolve=lambda user:pairing(auth,user),send=lambda *args:calls.append(args),dry_run=True)
    assert calls==[] and u.view(NOW)['telegram']['deliveries'][0]['state']=='UNPAIRED'


def test_pairing_lookup_failure_is_visible_and_retryable(env):
    _,auth,u,_=env;calls=[]
    def bad(user):raise sqlite3.OperationalError('locked')
    assert not u.deliver('test:1','private',NOW,resolve=bad,send=lambda *a:calls.append(a))
    assert u.view(NOW)['telegram']['deliveries'][0]['state']=='PAIRING_UNAVAILABLE'
    assert u.deliver('test:1','private',NOW,resolve=lambda user:pairing(auth,user),send=lambda *a:calls.append(a))
    assert calls==[('101','private')]


def test_observation_uses_existing_actual_ledger(env):
    _,_,u,a=env
    from types import SimpleNamespace
    snap={'positions':[dict(symbol='ABC',sector='Auto',quantity=28,basis=3000,bought='2026-12-15')], 'transactions':[dict(date='2026-12-15',type='buy',symbol='ABC',quantity=28,price=100,fees=5)]}
    portfolio=SimpleNamespace(user='udit',ledger=SimpleNamespace(snapshot=lambda:snap))
    signal={'signal_date':'2026-12-14','adjustedSymbols':['INDPRUD'],'holdings':[{'symbol':'ABC','active_ema':20,'action':'HOLD'},{'symbol':'MODEL','active_ema':30}]}
    u.observe_account(portfolio,NOW,signal_plan=signal,broker_checked_at=None,connected=None,funds={},personal_quantities={'ABC':2,'YESBANK':2})
    out=u.view(NOW)['observation'];assert out['adjustedSymbols']==['INDPRUD'];assert len(out['holdings'])==1 and out['holdings'][0]['symbol']=='ABC'
    assert out['holdings'][0]['personal_quantity']==2 and out['history'][0]['quantity']==28
    assert out['personal_holdings']==[{'symbol':'ABC','quantity':2},{'symbol':'YESBANK','quantity':2}]
    with pytest.raises(ValueError):a.observe_account(portfolio,NOW,signal_plan=signal,broker_checked_at=None,connected=None,funds={},personal_quantities={})


def test_t04_real_cutoff_callback_notification_failure_and_retry(env):
    from test_execution import FakeBroker,ticket,send,SEND,CUT
    from executor.execution import ExecutionJournal,OfflineExecutor
    root,auth,u,a=env;j=ExecutionJournal(AccountStore(root,'udit'));b=FakeBroker();clock=[SEND];messages=[]
    def resolve(user):return pairing(auth,user)
    def deliver(chat,text):
        messages.append((chat,text))
        if len(messages)==1:
            raise DeliveryRejected()
    def callback(user,event):
        assert user=='udit';u.incomplete_sell(event,clock[0],resolve=resolve,send=deliver)
    engine=OfflineExecutor(j,b,callback,lambda:clock[0]);t=ticket(j,'SELL');send(engine,t)
    corr=j.orders()[0]['correlation'];b.fill(corr,60,'F1');engine.poll();clock[0]=CUT;b.cancel_fail=True
    engine.cutoff();assert j.orders()[0]['alert_error'] and j.orders()[0]['cancel_state']=='UNKNOWN'
    engine=OfflineExecutor(ExecutionJournal(AccountStore(root,'udit')),b,callback,lambda:clock[0]);engine.cutoff()
    assert j.orders()[0]['alert_sent'] and not j.orders()[0]['alert_error']
    assert len(messages)==2 and messages[0][0]==messages[1][0]=='101'
    assert messages[1][1].startswith(messages[0][1]) and 'Latest confirmed:' in messages[1][1]
    assert sum(c[0]=='place' for c in b.calls)==sum(c[0]=='cancel' for c in b.calls)==1
    assert a.view(CUT)['telegram']['deliveries']==[]

@pytest.mark.parametrize('kind',['group','supergroup'])
def test_negative_group_delivery(env,monkeypatch,kind):
    _,auth,u,_=env
    group='-1001234567890'
    monkeypatch.setenv('TRINITY_EXECUTOR_CHAT_ID_UDIT',group)
    calls=[]
    def handler(req):
        body=json.loads(req.content)
        calls.append(body)
        assert body['chat_id']==group
        return httpx.Response(200,json={'ok':True,'result':{'chat':{'id':int(group),'type':kind}}})
    sender=TelegramSender('123:fixture',httpx.MockTransport(handler))
    assert pairing(auth,'udit')==group
    assert u.deliver('group:1','group test',NOW,resolve=lambda user:pairing(auth,user),send=sender)
    assert len(calls)==1
    assert u.view(NOW)['telegram']['deliveries'][0]['state']=='SENT'


def test_group_override_precedence_registered_only_and_no_fallback(env,monkeypatch):
    _,auth,u,_=env
    original=pairing(auth,'aman')
    monkeypatch.setenv('TRINITY_EXECUTOR_CHAT_ID_UDIT','-100222')
    assert pairing(auth,'udit')=='-100222' and pairing(auth,'aman')==original
    monkeypatch.setenv('TRINITY_EXECUTOR_CHAT_ID','-100111')
    with pytest.raises(ValueError,match='Shared Telegram override unsupported'):
        pairing(auth,'aman')
    assert pairing(auth,'udit')=='-100222'
    monkeypatch.setenv('TRINITY_EXECUTOR_CHAT_ID_AMAN','-100333')
    assert pairing(auth,'aman')=='-100333'
    with sqlite3.connect(auth/'users.sqlite3') as db:
        db.execute("UPDATE users SET pw=NULL WHERE id='aman'")
    assert pairing(auth,'aman') is None
    monkeypatch.setenv('TRINITY_EXECUTOR_CHAT_ID_UDIT','invalid')
    with pytest.raises(ValueError):pairing(auth,'udit')
    calls=[]
    assert not u.deliver('group:invalid','not a DM',NOW,resolve=lambda user:pairing(auth,user),send=lambda *a:calls.append(a))
    assert calls==[]


def test_negative_database_pairing_and_group_type_validation(env):
    _,auth,u,_=env
    group='-100333'
    with sqlite3.connect(auth/'users.sqlite3') as db:
        db.execute("UPDATE users SET chat=? WHERE id='udit'",(group,))
    assert pairing(auth,'udit')==group
    for chat in ({'id':int(group),'type':'channel'},{'id':-100444,'type':'supergroup'},{'id':int(group),'type':'private'}):
        with pytest.raises(DeliveryUnknown):
            TelegramSender('123:fixture',httpx.MockTransport(lambda r:httpx.Response(200,json={'ok':True,'result':{'chat':chat}})))(group,'test')


def test_group_override_does_not_redirect_pending_dm(env,monkeypatch):
    _,auth,u,_=env
    resolve=lambda user:pairing(auth,user)
    calls=[]
    def reject(chat,text):
        calls.append(chat)
        raise DeliveryRejected()
    assert not u.deliver('group:pending','original',NOW,resolve=resolve,send=reject)
    monkeypatch.setenv('TRINITY_EXECUTOR_CHAT_ID_UDIT','-100555')
    assert not u.deliver('group:pending','original',NOW,resolve=resolve,send=reject)
    assert calls==['101']
    assert u.view(NOW)['telegram']['deliveries'][0]['state']=='PAIRING_CHANGED'


def test_shared_group_override_never_sends_or_falls_back(env,monkeypatch):
    _,auth,u,a=env
    monkeypatch.setenv('TRINITY_EXECUTOR_CHAT_ID','-100999')
    calls=[]
    for ops in (u,a):
        assert not ops.deliver('group:shared-blocked','must not send',NOW,
            resolve=lambda user:pairing(auth,user),send=lambda *args:calls.append(args))
        assert ops.view(NOW)['telegram']['deliveries'][0]['state']=='PAIRING_UNAVAILABLE'
    assert calls==[]


def test_unfunded_three_gems_telegram_message(env):
    _,auth,u,_=env;calls=[]
    plan=dict(user='udit',trade_date='2026-12-15',signal_date='2026-12-14',mode='Manual Approval',product='CNC',
              allocated_capital_paise=2000000,eligible_buy_cash_paise=0,tickets=[],reserved_buy_paise=0,
              recommendations=[dict(symbol=s,sector=k,reference_cmp='1000',intended_allocation_paise=666666,
                                    quantity=0,reason='Awaiting actual portfolio funding')
                               for s,k in [('GEM1','Auto'),('GEM2','IT'),('GEM3','Pharma')]])
    assert u.ticket_message(plan,NOW,resolve=lambda user:pairing(auth,user),send=lambda c,t:calls.append(t),dry_run=True)
    message=calls[0]
    assert 'Three Gems' in message and all(s in message for s in ('GEM1','GEM2','GEM3'))
    assert '₹20,000.00' in message and message.count('Qty 0')==3 and '₹6,666.66' in message
    assert 'Awaiting actual portfolio funding' in message and 'No eligible BUY or SELL tickets' in message


def test_adjusted_advisory_in_ticket_message_and_job_result(env):
    from executor.jobs import production_job
    from executor.account_store import AccountStore
    root,auth,u,_=env;calls=[]
    plan=dict(user='udit',trade_date='2026-12-15',mode='Manual Approval',tickets=[],
              adjustedSymbols=['INDPRUD'])
    result=production_job(AccountStore(root,'udit'),'prepare',clock=lambda:NOW,
        sessions={'2026-12-15'},prepare=lambda store:plan,
        resolve=lambda user:pairing(auth,user),send=lambda chat,body:calls.append(body))
    assert result['outcome']=='OK' and result['adjustedSymbols']==['INDPRUD']
    assert result['real_order_mutations']==0
    assert any('Adjusted-price advisory: INDPRUD' in body for body in calls)
