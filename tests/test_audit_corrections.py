"""R01-R07 reproduced defects and the revised manual/freshness contract."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Event
import time
import pytest
from executor.account_store import AccountStore
from executor.execution import ExecutionJournal, OfflineExecutor
from executor.paths import initialize
from executor.tickets import Quote, TicketConflict, prepare_tickets
from executor.dhan import AccountRoute,DhanError
from test_execution import env,ticket,send,SEND,CUT
from test_ticket_journal import prepare
from test_tickets import inputs,NOW
from test_portfolio import ledgers,execution,import_rows


def current_inputs(price='1000',received=SEND-timedelta(seconds=1),trade=None):
    x=inputs();plan=x.pop('plan')
    for k in ('user','now','mode'):x.pop(k)
    x['quotes']={s:Quote(q.security_id,q.segment,q.source,price if s=='B' else q.price,
                        trade or received-timedelta(seconds=15),received) for s,q in x['quotes'].items()}
    return plan,dict(x,observed_at=SEND)


def test_r01_restart_between_cancel_claim_and_transport(env):
    root,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t);clock[0]=CUT
    assert j.cancel_claim(t['version']) and not any(c[0]=='cancel' for c in b.calls)
    reopened=OfflineExecutor(ExecutionJournal(AccountStore(root,'udit')),b,lambda u,event:alerts.append(event),lambda:clock[0]);reopened.cutoff();reopened.cutoff()
    assert j.orders()[0]['cancel_state']=='ACKNOWLEDGED'
    assert sum(c[0]=='cancel' for c in b.calls)==1 and sum(c[0]=='place' for c in b.calls)==1


def test_r02_slow_lookup_and_alert_cannot_block_cancel(env):
    _,j,b,e,clock,_=env;t=ticket(j,'SELL');send(e,t);clock[0]=CUT
    release=Event();cancelled=Event();alert_started=Event();lookup_started=Event();original=b.lookup;cancel=b.cancel
    def lookup(c):
        lookup_started.set();assert release.wait(3);return original(c)
    def alert(*args):
        alert_started.set();assert release.wait(3)
    def do_cancel(oid):
        cancelled.set();return cancel(oid)
    b.lookup=lookup;b.cancel=do_cancel;e.notify=alert
    with ThreadPoolExecutor(max_workers=1) as pool:
        f=pool.submit(e.cutoff)
        try:
            assert lookup_started.wait(1) and alert_started.wait(1) and cancelled.wait(1)
        finally:release.set()
        f.result(timeout=3)
    assert j.orders()[0]['alert_sent'] and j.orders()[0]['cancel_state']=='ACKNOWLEDGED'


def test_r03_quiet_stock_with_fresh_fetch_accepted(env):
    _,j,b,e,clock,_=env;t=ticket(j);plan,x=current_inputs(trade=SEND-timedelta(seconds=40))
    e.submit_current(t['version'],load_current=lambda *_:plan,collect_inputs=lambda *_:x)
    assert j.orders()[0]['state']=='ACK'


def test_r03_slow_ledger_read_expires_quote_before_claim(env):
    _,j,b,e,clock,_=env;t=ticket(j);plan,x=current_inputs();reads=[0]
    def load(*_):
        reads[0]+=1
        if reads[0]==2:clock[0]+=timedelta(seconds=10)
        return plan
    with pytest.raises(TicketConflict,match='expired'):e.submit_current(t['version'],load_current=load,collect_inputs=lambda *_:x)
    assert not j.orders() and not b.calls


def test_r03_delay_after_claim_does_not_transmit(env):
    _,j,b,e,clock,_=env;t=ticket(j);plan,x=current_inputs();old=j.preflight
    def preflight(*a):
        answer=old(*a);clock[0]+=timedelta(seconds=6);return answer
    j.preflight=preflight
    e.submit_current(t['version'],load_current=lambda *_:plan,collect_inputs=lambda *_:x)
    assert j.orders()[0]['state']=='NOT_SENT' and not b.calls


def test_r04_definite_failed_alert_recovered_after_full_fill(env):
    root,j,b,e,clock,alerts=env;t=ticket(j,'SELL');send(e,t);corr=j.orders()[0]['correlation'];b.fill(corr,60,'F1');e.poll();clock[0]=CUT
    def reject(*a):raise OSError('offline')
    e.notify=reject;e.cutoff();assert j.orders()[0]['alert_error']
    b.fill(corr,40,'F2','FILLED');e.poll()
    new=OfflineExecutor(ExecutionJournal(AccountStore(root,'udit')),b,lambda u,event:alerts.append(event),lambda:clock[0]);new.cutoff();new.cutoff()
    assert len(alerts)==1 and alerts[0]['filled']==60 and alerts[0]['latest_filled']==100 and alerts[0]['latest_status']=='FILLED'
    assert j.orders()[0]['alert_sent'] and sum(c[0]=='cancel' for c in b.calls)==1


def test_r05_ledger_only_sale_detected_both_directions(ledgers):
    j=ledgers[3]['udit'];import_rows(j,[execution(qty=28)],total={'A':28});j.sync_pending()
    snap=j.ledger.snapshot();j.ledger.submit(dict(id='manual-unlinked-sale',revision=snap['revision'],event=dict(type='sell',date='2026-12-16',symbol='A',quantity=28,price=100000,fees=1000,reference='manual-unlinked')))
    snap=j.ledger.snapshot();assert not snap['positions']
    assert j.ownership(snap)['pending_symbols']==['A']
    eligible=j.eligibility(broker_cash=100000000,strategy_cash=100000000,broker_delivery={},personal_quantity={})
    assert eligible['eligible_strategy_cash_paise'] is None and not eligible['verified_sellable']


@pytest.mark.parametrize('mode,price,blocked',[('Automatic','1001',False),('Manual Approval','1002',False),('Manual Approval','1030',True)])
def test_r06_current_reprice_respects_manual_envelope(env,mode,price,blocked):
    _,j,b,e,clock,_=env;j.store.set_mode(mode)
    t=prepare(j)['tickets'][0]
    if mode=='Manual Approval':j.approve(t['version'],NOW)
    plan,x=current_inputs(price)
    if blocked:
        with pytest.raises(TicketConflict,match='2%'):e.submit_current(t['version'],load_current=lambda *_:plan,collect_inputs=lambda *_:x)
        assert not j.orders() and not b.calls
        new=j.view(SEND)['tickets'][0];assert new['version']!=t['version'] and new['state']=='PREVIEW'
    else:
        e.submit_current(t['version'],load_current=lambda *_:plan,collect_inputs=lambda *_:x)
        order=j.orders()[0];assert order['state']=='ACK' and Decimal(order['limit_price'])>Decimal(t['limit_price'])
        assert sum(c[0]=='place' for c in b.calls)==1
        if mode=='Manual Approval':
            assert order['quantity']<=t['quantity'] and order['approved_terms']['terms_version']==t['terms_version']
            assert order['quantity']*Decimal(order['limit_price'])*100+order['fee_reserve_paise']<=t['quantity']*Decimal(t['limit_price'])*100+t['fee_reserve_paise']


def test_r06_manual_normal_drift_retains_original_approval_on_preview(env):
    _,j,_,_,_,_=env;t=prepare(j)['tickets'][0];j.approve(t['version'],NOW)
    now=NOW+timedelta(seconds=2);x=inputs();quotes={s:Quote(q.security_id,q.segment,q.source,'1001' if s=='B' else q.price,now-timedelta(seconds=20),now-timedelta(seconds=1)) for s,q in x['quotes'].items()}
    fresh=prepare(j,now=now,quotes=quotes)['tickets'][0]
    assert fresh['version']==t['version'] and fresh['state']=='APPROVED'


def test_r07_concurrent_first_open_uses_one_key_and_database(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    def open_account(_):
        s=AccountStore(root,'udit');return s.key.read_bytes(),s.db.stat().st_ino
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(open_account,range(32)))
    assert len(set(results))==1 and AccountStore(root,'udit').db.stat().st_nlink==1


def test_route_aliases_and_ambiguous_values():
    base=dict(mode='bind',expected_ip='1.1.1.1',client_id='202')
    a=AccountRoute.parse('aman',dict(base,source_ip='10.1.0.2'));assert a.local_address=='10.1.0.2'
    a=AccountRoute.parse('aman',dict(base,mode='https_proxy',egress_proxy_url='https://proxy.example.test:443'));assert a.proxy=='https://proxy.example.test:443'
    with pytest.raises(DhanError):AccountRoute.parse('aman',dict(base,source_ip='10.1.0.2',local_address='10.1.0.2'))


def test_d_reviewed_capture_replays_verified_strategy_without_network(tmp_path,monkeypatch):
    import json,socket,httpx
    from hashlib import sha256
    from executor.jobs import recorded_provider,rehearsal_root,rehearsal_tick
    from test_strategy import fixture
    from test_regression_phase03 import HEADER
    def deny(*a,**k):raise AssertionError('No real network in recorded replay')
    monkeypatch.setattr(socket.socket,'connect',deny);monkeypatch.setattr(httpx.Client,'request',deny)
    root=rehearsal_root(tmp_path/'rehearsal'/'executor',create=True)
    for user in ('udit','aman'):AccountStore(root,user).set_mode('Automatic')
    snapshot,panel,status,archive,trade,_=fixture(held=[],index=0)
    snapshot['cash']=70000000;snapshot['funded']=panel['date'];snapshot['revision']=7
    now=NOW.replace(day=int(trade[-2:]));send_time=now.replace(minute=20)
    master=HEADER+''.join(f'NSE,E,{i},EQUITY,{symbol},10.0000,EQ,1\n' for i,symbol in enumerate('ABCDE',1))
    def sample(at,price):
        return dict(observed_at=at.isoformat(),quote_snapshot={'segment':'NSE_EQ','received_at':(at-timedelta(seconds=1)).isoformat(),'quotes':{str(i):{'last_price':price,'last_trade_time':(at-timedelta(seconds=21)).strftime('%d/%m/%Y %H:%M:%S')} for i in range(1,6)}},trade_timezone='Asia/Kolkata',eligible_strategy_cash_paise=70000000,eligible_broker_cash_paise=60000000,reserved_buy_paise=0,open_buys={},open_sells=[],verified_sellable={},fee_fixed_paise=1000,fee_per_share_paise=10)
    row=dict(snapshot=snapshot,panel=panel,status=status,archive=archive,samples=[sample(now,'1000'),sample(send_time,'1001')])
    other={**row,'snapshot':{**snapshot,'cash':0,'funded':None}}
    capture=root.parent/'capture.local.json';raw=json.dumps({'version':1,'master_csv':master,'sessions':{trade:{'udit':row,'aman':other}}}).encode();capture.write_bytes(raw);capture.chmod(0o600)
    days={panel['date'],trade};provider=recorded_provider(root,capture,sha256(raw).hexdigest(),days)
    with pytest.raises(ValueError,match='hash'):recorded_provider(root,capture,'0'*64,days)
    scenarios={'udit':'buy','aman':'no-signal'}
    for clock in (now,send_time,now.replace(minute=25),now.replace(minute=30)):
        results=rehearsal_tick(root,days,clock=lambda:clock,scenarios=scenarios,provider=provider)
        assert all(r['reason']=='Verification only' and r['real_broker_calls']==0 for r in results)
    u=ExecutionJournal(AccountStore(root,'udit'));a=ExecutionJournal(AccountStore(root,'aman'))
    assert u.orders() and not a.orders()
    assert all(Decimal(r['limit_price'])==Decimal('1021.10') and r['state']=='CANCELLED' for r in u.orders())
    assert capture.read_bytes()==raw and not list(root.rglob('portfolio.sqlite3'))
