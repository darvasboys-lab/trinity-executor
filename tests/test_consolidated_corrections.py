"""Locked release regression: no real broker requests."""
import json
import time
from datetime import datetime
from hashlib import sha256
from argparse import Namespace
from pathlib import Path
import httpx
import pytest
from executor import execution,jobs
from executor.account_store import AccountStore
from executor.dhan import AccountRoute,DhanError
from executor.execution import ExecutionJournal,OfflineExecutor,DhanLiveOrderAdapter,cnc_authorization,route_fingerprint
from executor.paths import initialize
from test_execution import env,ticket,send,SEND,CUT
from test_prestaging_live_contract import authorized,order

def test_late_order_discovered_and_cancelled_same_cutoff(env):
    _,j,b,e,clock,_=env
    t=ticket(j,'SELL');b.fail='lost';send(e,t)
    assert j.orders()[0]['state']=='UNKNOWN'
    lookup=b.lookup
    def slow(c):
        time.sleep(.25)
        return lookup(c)
    b.lookup=slow;clock[0]=CUT
    e.cutoff()
    assert j.orders()[0]['cancel_state']=='ACKNOWLEDGED'
    assert sum(c[0]=='cancel' for c in b.calls)==1

def test_route_and_identity_invalidate_but_token_preserves(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    s=AccountStore(root,'udit');j=ExecutionJournal(s)
    cfg={'client_id':'101','access_token':'old','route':{'mode':'direct','expected_ip':'8.8.4.4','client_id':'101'}}
    s.save_credentials(json.dumps(cfg).encode())
    t=ticket(j);generation=j.context()['settings_generation']
    cfg['access_token']='new';s.save_credentials(json.dumps(cfg).encode())
    assert j.context()['settings_generation']==generation
    cfg['route']['expected_ip']='1.1.1.1';s.save_credentials(json.dumps(cfg).encode())
    assert j.context()['settings_generation']==generation+1
    assert not j.view(SEND)['actionable']
    cfg['client_id']='202';cfg['route']['client_id']='202';s.save_credentials(json.dumps(cfg).encode())
    assert j.context()['settings_generation']==generation+2

def test_manual_only_real_gate_and_egress_failure(tmp_path,monkeypatch):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    s=AccountStore(root,'udit')
    s.save_credentials(json.dumps({'client_id':'101','access_token':'fixture','route':{'mode':'direct','expected_ip':'8.8.4.4','client_id':'101'}}).encode())
    p=s.db.parent/'LIVE_CNC_APPROVED.local.json'
    p.write_text(json.dumps(dict(phase=10,user='udit',client_id='101',route_sha256=route_fingerprint(s),release_sha='a'*64,approved=True)));p.chmod(0o600)
    assert not cnc_authorization(s)['enabled']
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE','a'*64)
    assert cnc_authorization(s)['available'] and not cnc_authorization(s)['enabled']
    s.set_live_release('a'*64)
    assert cnc_authorization(s)['enabled']
    s.set_mode('Automatic');assert not cnc_authorization(s)['enabled']
    s.set_mode('Manual Approval')
    assert not cnc_authorization(s)['enabled']
    s.set_live_release('a'*64)
    a=DhanLiveOrderAdapter(s)
    monkeypatch.setattr(AccountRoute,'observation',lambda *_: (_ for _ in ()).throw(DhanError('egress_mismatch')))
    monkeypatch.setattr(AccountRoute,'transport',lambda *_:pytest.fail('Broker transport must not be opened'))
    with pytest.raises(DhanError):
        jobs.authorized_cnc_job(ExecutionJournal(s),a,'execute',clock=lambda:SEND,sessions={SEND.date().isoformat()})
    assert not a._egress_verified
    with pytest.raises(PermissionError):a._call('POST','/orders','{}')

def test_route_bound_cleanup_after_marker_withdrawal(authorized):
    calls=[];book={}
    def handler(req):
        calls.append(req.method)
        if req.method=='POST':
            body=json.loads(req.content)
            book.update(order('OID1',body['correlationId'],'A',1,'SELL',quantity=body['quantity'],filled=0,status='PENDING'))
            return httpx.Response(200,json={'orderId':'OID1','orderStatus':'PENDING'})
        if req.method=='DELETE':return httpx.Response(202)
        if '/trades/' in req.url.path:return httpx.Response(200,json=[])
        return httpx.Response(200,json=book)
    j=ExecutionJournal(authorized);a=DhanLiveOrderAdapter(authorized,httpx.MockTransport(handler),fixture_release='a'*40)
    t=ticket(j,'SELL');send(OfflineExecutor(j,a,lambda *_:None,lambda:SEND),t)
    assert j.orders()[0]['route_sha256']==route_fingerprint(authorized)
    (authorized.db.parent/'LIVE_CNC_APPROVED.local.json').unlink()
    authorized.configure(product='MTF',mode='Paused')
    a=DhanLiveOrderAdapter(authorized,httpx.MockTransport(handler),fixture_release='a'*40)
    assert not a._mutation_allowed()
    with pytest.raises(PermissionError):a.cancel('FOREIGN')
    with pytest.raises(PermissionError):a._call('POST','/orders','{}')
    jobs.authorized_cnc_job(j,a,'cutoff',clock=lambda:CUT,sessions=set())
    assert j.orders()[0]['cancel_state']=='ACKNOWLEDGED'
    assert calls.count('POST')==1 and calls.count('DELETE')==1
    cfg=json.loads(authorized.load_credentials());cfg['client_id']='202'
    with pytest.raises(ValueError):authorized.save_credentials(json.dumps(cfg).encode())

def test_unconfigured_peer_not_a_failed_job(tmp_path,monkeypatch,capsys):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    AccountStore(root,'udit').save_credentials(b'{"client_id":"101","access_token":"fixture"}')
    AccountStore(root,'aman')
    cal=tmp_path/'2026.json';cal.write_text('["2026-12-14","2026-12-15"]');cal.chmod(0o600)
    called=[]
    def run(store,job,**kw):
        called.append(store.db.parent.name)
        return {'user':'udit','job':job,'outcome':'OK','live_enabled':False}
    monkeypatch.setattr(jobs,'production_job',run)
    jobs.production_cli(Namespace(root=root,job='prepare',calendar=[cal],calendar_sha256=[sha256(cal.read_bytes()).hexdigest()],send_private=False))
    rows=json.loads(capsys.readouterr().out)
    assert called==['udit']
    assert [x['outcome'] for x in rows]==['OK','NOT_CONFIGURED']

def test_service_contract():
    deploy=Path(__file__).resolve().parents[1]/'deploy'
    for job in ('prepare','execute','cutoff','reconcile'):
        unit=(deploy/('trinity-executor-'+job+'.service.example')).read_text()
        assert 'TimeoutStartSec='+('240' if job=='execute' else '180')+'s' in unit
        if job=='execute':assert '--master-sha256 $TRINITY_MASTER_SHA256' in unit
