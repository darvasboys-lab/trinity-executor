from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from copy import deepcopy
import json
import pytest

from executor.account_store import AccountStore
from executor.paths import initialize
from executor.execution import ExecutionJournal, OfflineExecutor, DefiniteRejection
from executor.tickets import TicketConflict, Quote
from test_tickets import inputs, NOW
from test_ticket_journal import prepare

SEND=NOW.replace(minute=20)
CUT=NOW.replace(minute=25)


class FakeBroker:
    def __init__(self,user='udit'):
        self.user=user;self.client_id='101' if user=='udit' else '202'
        self.calls=[];self.reports={};self.fail=None;self.cancel_fail=False

    def place(self,p):
        self.calls.append(('place',p))
        if self.fail=='reject':raise DefiniteRejection()
        self.reports[p['correlationId']]=dict(client_id=self.client_id,correlation=p['correlationId'],order_id='OID-'+p['correlationId'],security_id=int(p['securityId']),side=p['transactionType'],quantity=p['quantity'],filled=0,status='OPEN',trades=[])
        if self.fail=='lost':raise TimeoutError()
        return self.reports[p['correlationId']]['order_id']

    def lookup(self,corr):
        self.calls.append(('lookup',corr));return deepcopy(self.reports.get(corr))

    def cancel(self,oid):
        self.calls.append(('cancel',oid))
        if self.cancel_fail:raise TimeoutError()
        return True

    def fill(self,corr,qty,ref,status='OPEN'):
        report=self.reports[corr];report['trades'].append(dict(ref=ref,quantity=qty,price_paise=100000));report['filled']+=qty;report['status']=status


@pytest.fixture
def env(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    j=ExecutionJournal(AccountStore(root,'udit'));broker=FakeBroker();clock=[SEND];alerts=[]
    engine=OfflineExecutor(j,broker,lambda user,event:alerts.append((user,event)),lambda:clock[0])
    return root,j,broker,engine,clock,alerts


def ticket(j,side='BUY'):
    x=inputs();p=x.pop('plan')
    for key in ('user','mode','now'):x.pop(key)
    if side=='SELL':
        p['holdings'][0].update(quantity=100,action='SELL');p['buy_candidates']=[];x['verified_sellable']={'A':100}
    result=j.prepare(p,now=NOW,observed_at=NOW,settings_generation=j.context()['settings_generation'],**x)
    t=result['tickets'][0];j.approve(t['version'],NOW);return t


def send(engine,t,**changes):
    args=dict(tick=Decimal('0.10'),eligible_cash=60000000,sellable=100);args.update(changes)
    return engine.submit(t['version'],t,**args)


def test_b01_t01_ack_and_concurrent_claim(env):
    root,j,b,e,_,_=env;t=ticket(j)
    def worker(_):
        try:send(e,t);return 'sent'
        except TicketConflict:return 'blocked'
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(worker,range(2)))
    assert sorted(results)==['blocked','sent'];assert sum(c[0]=='place' for c in b.calls)==1
    assert j.orders()[0]['state']=='ACK' and j.orders()[0]['filled']==0
    with j.store._connection() as db:assert db.execute('SELECT COUNT(*) FROM fills').fetchone()[0]==0
    p=b.calls[0][1];assert p['productType']=='CNC' and p['orderType']=='LIMIT' and p['validity']=='DAY' and not p['afterMarketOrder']
    assert Decimal(p['price'])%Decimal('0.10')==0


def test_b02_lost_response_and_restart(env):
    root,j,b,e,clock,alerts=env;t=ticket(j);b.fail='lost';send(e,t)
    assert j.orders()[0]['state']=='UNKNOWN';corr=j.orders()[0]['correlation']
    saved=b.reports.pop(corr);new=OfflineExecutor(ExecutionJournal(AccountStore(root,'udit')),b,lambda u,x:alerts.append(x),lambda:clock[0]);new.poll()
    assert new.journal.orders()[0]['state']=='UNKNOWN'
    b.reports[corr]=saved;new.poll();assert new.journal.orders()[0]['state']=='ACK'
    with pytest.raises(TicketConflict):send(new,t)
    assert sum(c[0]=='place' for c in b.calls)==1


def test_t01_crash_after_claim_before_network(env):
    root,j,b,e,_,_=env;t=ticket(j)
    j.claim(t['version'],t,SEND,client_id=b.client_id,tick=Decimal('0.10'),eligible_cash=60000000,sellable=None)
    e.poll();assert j.orders()[0]['state']=='UNKNOWN'
    with pytest.raises(TicketConflict):send(e,t)
    assert not any(c[0]=='place' for c in b.calls)


def test_b03_rejection_is_terminal(env):
    _,j,b,e,_,_=env;t=ticket(j);b.fail='reject';send(e,t);e.poll()
    assert j.orders()[0]['state']=='REJECTED'
    with pytest.raises(TicketConflict):send(e,t)
    assert sum(c[0]=='place' for c in b.calls)==1


def test_t04_partial_cutoff_late_fill_and_restart(env):
    root,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t);corr=j.orders()[0]['correlation']
    b.fill(corr,60,'F1');e.poll();assert j.orders()[0]['filled']==60
    clock[0]=CUT-timedelta(seconds=1);e.cutoff();assert not alerts
    j.store.set_pause(True);clock[0]=CUT;b.cancel_fail=True
    def notify(user,event):
        alerts.append((user,event))
    e=OfflineExecutor(ExecutionJournal(AccountStore(root,'udit')),b,notify,lambda:clock[0]);e.cutoff()
    assert alerts[0][0]=='udit' and alerts[0][1]['remaining']==40 and alerts[0][1]['filled']==60
    assert j.orders()[0]['cancel_state']=='UNKNOWN'
    b.fill(corr,10,'F2','CANCELLED');e.poll();e.cutoff()
    row=j.orders()[0];assert row['state']=='CANCELLED' and row['filled']==70 and row['quantity']-row['filled']==30
    assert row['cancel_state']=='CONFIRMED' and len(alerts)==1
    with j.store._connection() as db:assert db.execute('SELECT COUNT(*),SUM(quantity) FROM fills').fetchone()==(2,70)
    assert sum(c[0]=='place' for c in b.calls)==sum(c[0]=='cancel' for c in b.calls)==1


def test_full_fill_no_incomplete_alert(env):
    _,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t);corr=j.orders()[0]['correlation'];b.fill(corr,100,'F1','FILLED');e.poll();clock[0]=CUT;e.cutoff()
    assert j.orders()[0]['state']=='FILLED' and not alerts and not any(c[0]=='cancel' for c in b.calls)


def test_t07_foreign_evidence_and_peer_account(env):
    root,j,b,e,_,alerts=env;t=ticket(j,'SELL');send(e,t);corr=j.orders()[0]['correlation']
    b.reports[corr]['client_id']='202';b.fill(corr,60,'F1');e.poll()
    assert j.orders()[0]['filled']==0 and j.orders()[0]['reason']
    a=ExecutionJournal(AccountStore(root,'aman'))
    with pytest.raises(ValueError):OfflineExecutor(a,b,lambda *_:None,lambda:SEND)
    assert not a.orders() and not alerts


@pytest.mark.parametrize('case',['paused','late','early','repriced','cash','ownership'])
def test_t03_revalidation_rejects(env,case):
    _,j,b,e,clock,_=env;t=ticket(j,'SELL' if case=='ownership' else 'BUY')
    if case=='paused':j.store.set_pause(True)
    if case=='late':clock[0]=CUT
    if case=='early':clock[0]=SEND-timedelta(seconds=1)
    fresh=dict(t)
    if case=='repriced':fresh['limit_price']='1006.0'
    with pytest.raises(TicketConflict):send(e,fresh,eligible_cash=1 if case=='cash' else 60000000,sellable=99 if case=='ownership' else 100)
    assert not b.calls and not j.orders()


def test_c06_concurrent_same_fill_persists_once(env):
    _,j,b,e,_,_=env;t=ticket(j,'SELL');send(e,t);corr=j.orders()[0]['correlation'];b.fill(corr,60,'F1')
    report=b.reports[corr]
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda _:j.reconcile(t['version'],report),range(2)))
    with j.store._connection() as db:assert db.execute('SELECT COUNT(*),SUM(quantity) FROM fills').fetchone()==(1,60)


def test_submit_current_uses_fresh_quote_and_plan(env):
    _,j,b,e,_,_=env;t=ticket(j);x=inputs();p=x.pop('plan')
    for key in ('user','mode','now'):x.pop(key)
    x['quotes']={s:Quote(q.security_id,q.segment,q.source,q.price,SEND-timedelta(seconds=2),SEND-timedelta(seconds=1)) for s,q in x['quotes'].items()}
    e.submit_current(t['version'],load_current=lambda *args:p,collect_inputs=lambda *args:dict(x,observed_at=SEND))
    assert j.orders()[0]['state']=='ACK'


def test_dhan_mock_http_contract_and_exact_numeric_price(env):
    import httpx
    from executor.execution import DhanOrderFixtureAdapter
    root,j,_,_,clock,alerts=env;t=ticket(j,'SELL');calls=[];saved={};state=['PART_TRADED',60]
    def handle(req):
        calls.append((req.method,req.url.path))
        assert req.headers['access-token']=='fixture-only' and req.headers['client-id']=='101'
        if req.method=='POST':
            p=json.loads(req.content,parse_float=Decimal);assert p['price']==0 and p['orderType']=='MARKET'
            saved.update(dhanClientId='101',correlationId=p['correlationId'],orderId='OID1',exchangeSegment='NSE_EQ',productType='CNC',orderType='MARKET',validity='DAY',securityId=p['securityId'],transactionType='SELL',quantity=100)
            return httpx.Response(200,json={'orderId':'OID1','orderStatus':'PENDING'})
        if req.url.path.startswith('/v2/orders/external/'):
            assert req.url.path.endswith(saved['correlationId'])
            return httpx.Response(200,json=[dict(saved,orderStatus=state[0],filledQty=state[1])])
        if req.url.path=='/v2/trades/OID1':
            return httpx.Response(200,json=[dict(saved,exchangeTradeId='TR1',exchangeOrderId='EX1',tradedQuantity=60,tradedPrice=1000,exchangeTime='2026-12-15 15:20:00')])
        assert req.method=='DELETE' and req.url.path=='/v2/orders/OID1'
        return httpx.Response(202)
    broker=DhanOrderFixtureAdapter('udit','101',httpx.MockTransport(handle));engine=OfflineExecutor(j,broker,lambda u,x:alerts.append(x),lambda:clock[0])
    send(engine,t);engine.poll();assert j.orders()[0]['filled']==60
    clock[0]=CUT;engine.cutoff();assert alerts[0]['remaining']==40 and j.orders()[0]['cancel_state']=='ACKNOWLEDGED'
    state[0]='CANCELLED';engine.poll();assert j.orders()[0]['cancel_state']=='CONFIRMED'
    assert sum(method=='POST' for method,_ in calls)==sum(method=='DELETE' for method,_ in calls)==1
    with pytest.raises(ValueError):DhanOrderFixtureAdapter('udit','101',httpx.HTTPTransport())


def test_full_fill_discovered_at_cutoff_no_alert(env):
    _,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t);b.fill(j.orders()[0]['correlation'],100,'F1','FILLED');clock[0]=CUT;e.cutoff()
    assert not alerts and j.orders()[0]['state']=='FILLED'


def test_claimed_row_survives_other_preview_and_future_day(env):
    _,j,b,e,clock,_=env
    # Two independent vacancies with reduced allocation: first claim survives refresh.
    x=inputs();p=x.pop('plan');p['risk']['denominator']=6
    for k in ('user','mode','now'):x.pop(k)
    first=j.prepare(p,now=NOW,observed_at=NOW,settings_generation=j.context()['settings_generation'],**x)
    assert len(first['tickets'])==2;t=first['tickets'][0];j.approve(t['version'],NOW);send(e,t)
    stamp=SEND;x['quotes']={s:Quote(q.security_id,q.segment,q.source,q.price,stamp-timedelta(seconds=2),stamp-timedelta(seconds=1)) for s,q in x['quotes'].items()}
    renewed=j.prepare(p,now=stamp,observed_at=stamp,settings_generation=j.context()['settings_generation'],**x)
    assert [q['symbol'] for q in renewed['tickets']]==['C'] and renewed['orders'][0]['state']=='ACK'
    assert j.orders()[0]['version']==t['version']
    assert renewed['reserved_buy_paise']+t['quantity']*102000+t['fee_reserve_paise']<=60000000
    # Rejected first BUY can be reconsidered only on a new verified session.
    corr=j.orders()[0]['correlation'];b.reports[corr]['status']='REJECTED';e.poll()
    day=NOW+timedelta(days=1);p.update(signal_date=NOW.date().isoformat(),trade_date=day.date().isoformat())
    x['quotes']={s:Quote(q.security_id,q.segment,q.source,q.price,day-timedelta(seconds=2),day-timedelta(seconds=1)) for s,q in x['quotes'].items()}
    newer=j.prepare(p,now=day,observed_at=day,settings_generation=j.context()['settings_generation'],**x)
    assert 'B' in [q['symbol'] for q in newer['tickets']]
    assert all(q['version']!=t['version'] for q in newer['tickets'])


def test_cancel_rejected_and_late_full_fill(env):
    _,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t);corr=j.orders()[0]['correlation'];b.fill(corr,60,'F1');e.poll()
    b.cancel=lambda oid:False;clock[0]=CUT;e.cutoff()
    assert j.orders()[0]['cancel_state']=='REJECTED' and j.orders()[0]['state']=='CANCEL_PENDING'
    b.fill(corr,40,'F2','FILLED');e.poll();assert j.orders()[0]['state']=='FILLED' and j.orders()[0]['cancel_state']=='NOT_NEEDED'
    assert len(alerts)==1


def test_failed_notification_does_not_block_cancel(env):
    _,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t);clock[0]=CUT
    def fail(*args):raise OSError('offline')
    e.notify=fail;e.cutoff();assert j.orders()[0]['alert_error'] and j.orders()[0]['cancel_state']=='ACKNOWLEDGED'
    e.notify=lambda user,event:alerts.append(event);e.cutoff()
    assert len(alerts)==1 and j.orders()[0]['alert_sent'] and not j.orders()[0]['alert_error']
    assert sum(c[0]=='cancel' for c in b.calls)==1


def test_restart_after_cutoff_and_next_morning_still_tracks(env):
    root,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t);clock[0]=NOW+timedelta(days=1)
    new=OfflineExecutor(ExecutionJournal(AccountStore(root,'udit')),b,lambda u,x:alerts.append(x),lambda:clock[0]);new.cutoff()
    assert len(alerts)==1 and new.journal.orders()[0]['state']=='CANCEL_PENDING'
    with pytest.raises(TicketConflict):send(new,t)


@pytest.mark.parametrize('sid,symbol,tick,value',[(2493,'ORIENTHOT','0.01','100.01'),(27839,'SAILIFE','0.10','1000.10'),(5751,'SANSERA','0.10','2000.20'),(10,'SYNTHETIC','0.05','100.05')])
def test_a08_serialized_real_tick_fixtures(sid,symbol,tick,value):
    from executor.execution import payload,order_json
    p=payload(dict(product='CNC',side='BUY',security_id=sid,symbol=symbol,quantity=1,limit_price=value),'tmfixture','101',Decimal(tick))
    assert json.loads(order_json(p),parse_float=Decimal)['price']==Decimal(value)
    assert Decimal(value)%Decimal(tick)==0
    with pytest.raises(ValueError):payload(dict(product='CNC',side='BUY',security_id=sid,symbol=symbol,quantity=1,limit_price=str(Decimal(value)+Decimal(tick)/2)),'tmfixture','101',Decimal(tick))


def test_incomplete_trade_evidence_never_updates_filled(env):
    _,j,b,e,_,_=env;t=ticket(j,'SELL');send(e,t);corr=j.orders()[0]['correlation']
    b.fill(corr,60,'F1');b.reports[corr]['filled']=70;e.poll()
    assert j.orders()[0]['filled']==0 and j.orders()[0]['reason']
    with j.store._connection() as db:assert db.execute('SELECT COUNT(*) FROM fills').fetchone()[0]==0


def test_account_expiry_does_not_block_peer_cutoff(env):
    root,j,b,e,clock,alerts=env;u=ticket(j,'SELL');send(e,u)
    a=ExecutionJournal(AccountStore(root,'aman'));ab=FakeBroker('aman');ae=OfflineExecutor(a,ab,lambda user,event:alerts.append((user,event)),lambda:clock[0])
    at=ticket(a,'SELL');send(ae,at);ab.fill(a.orders()[0]['correlation'],60,'F1');ae.poll()
    def bad(corr):raise TimeoutError('expired fixture token')
    b.lookup=bad;clock[0]=CUT
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda runner:runner.cutoff(),(e,ae)))
    assert {user for user,event in alerts}=={'udit','aman'}
    assert next(event for user,event in alerts if user=='aman')['remaining']==40
    assert a.orders()[0]['cancel_state']=='ACKNOWLEDGED' and a.orders()[0]['filled']==60
    assert all(row['user']=='aman' for row in a.orders()) and all(row['user']=='udit' for row in j.orders())


def test_mode_change_after_claim_no_send(env):
    _,j,b,e,_,_=env;t=ticket(j)
    original=j.claim
    def claim(*args,**kwargs):
        result=original(*args,**kwargs);j.store.set_pause(True);return result
    j.claim=claim;send(e,t)
    assert j.orders()[0]['state']=='NOT_SENT' and not b.calls


def test_expired_not_confused_with_cancel_confirmation(env):
    _,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t)
    b.reports[j.orders()[0]['correlation']]['status']='EXPIRED';clock[0]=CUT;e.cutoff()
    row=j.orders()[0];assert row['state']=='EXPIRED' and row['cancel_state']=='EXPIRED'
    assert alerts[0][1]['cancel_state']=='EXPIRED' and not any(c[0]=='cancel' for c in b.calls)


def test_mtf_payload_gate_is_independent(env):
    from executor.execution import LIVE_MTF_RELEASE,mtf_payload,mtf_authorization
    root,j,*_=env
    j.store.configure(product='MTF')
    assert LIVE_MTF_RELEASE is None and not mtf_authorization(j.store)['enabled']
    with pytest.raises(PermissionError):mtf_payload(j.store,{},'fixture','101',Decimal('0.05'))


def test_mtf_fixture_payload_buy_sell_and_wrong_account(tmp_path):
    import httpx
    from executor.execution import mtf_payload,mtf_authorization,route_fingerprint
    root=tmp_path/'rehearsal'/'executor';root.parent.mkdir(mode=0o700);initialize(root,('udit',))
    store=AccountStore(root,'udit');store.configure(product='MTF')
    store.save_credentials(json.dumps({'client_id':'101','access_token':'fixture','route':{'mode':'direct','client_id':'101','expected_ip':'8.8.4.4'}}).encode())
    marker=root/'DRY_RUN';marker.write_text('trinity-isolated-verification-v1\n');marker.chmod(0o600)
    approval=store.db.parent/'LIVE_MTF_APPROVED.local.json'
    approval.write_text(json.dumps({'phase':11,'user':'udit','client_id':'101','route_sha256':route_fingerprint(store),'release_sha':'a'*40,'approved':True}))
    approval.chmod(0o600)
    transport=httpx.MockTransport(lambda req:pytest.fail('Payload construction must never transmit'))
    base={'user':'udit','product':'MTF','security_id':1,'quantity':5}
    assert mtf_authorization(store,fixture_release='a'*40)['enabled']
    buy=mtf_payload(store,dict(base,side='BUY',limit_price='102.00'),'fixture','101',Decimal('0.05'),transport=transport,fixture_release='a'*40)
    sell=mtf_payload(store,dict(base,side='SELL'),'fixture','101',Decimal('0.05'),transport=transport,fixture_release='a'*40)
    assert buy['productType']=='MTF' and buy['orderType']=='LIMIT' and Decimal(buy['price'])==Decimal('102')
    assert sell['productType']=='MTF' and sell['orderType']=='MARKET' and sell['price']==0
    with pytest.raises(PermissionError):
        mtf_payload(store,base,'fixture','101',Decimal('0.05'),transport=transport,fixture_release='b'*40)
    with pytest.raises(ValueError):
        mtf_payload(store,dict(base,user='aman',side='SELL'),'fixture','101',Decimal('0.05'),transport=transport,fixture_release='a'*40)
