"""Phase 09 isolated scheduled verification, never real network or production ledger."""
from datetime import datetime,timedelta,timezone
from hashlib import sha256
from pathlib import Path
import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import sys

import httpx
import pytest
from fastapi.testclient import TestClient
from cryptography.exceptions import InvalidTag
from executor.account_store import AccountStore
from executor.app import create_app,PREFIX
from executor.auth import SessionAuth
from executor.execution import ExecutionJournal
from executor.jobs import Operations,rehearsal_root,rehearsal_tick,reviewed_sessions
from executor.tickets import IST
from test_phase02 import headers,ORIGIN

NOW=datetime(2026,12,15,15,10,tzinfo=IST)
SESSIONS=frozenset(('2026-12-14','2026-12-15','2026-12-16','2026-12-17','2026-12-18','2026-12-21','2026-12-31','2027-01-04'))

@pytest.fixture
def rehearsal(tmp_path):
    root=rehearsal_root(tmp_path/'rehearsal'/'executor',create=True)
    for u in ('udit','aman'):AccountStore(root,u).set_mode('Automatic')
    return root


def go(root,now,*,scenarios=None,days=SESSIONS,resolve=None,send=None):
    return rehearsal_tick(root,days,clock=lambda:now,scenarios=scenarios or {'udit':'partial-sell','aman':'no-signal'},resolve=resolve,send=send)


def records(root,user,kind):
    store=AccountStore(root,user)
    with store._connection() as db:return [json.loads(x[0]) for x in db.execute('SELECT body FROM job_runs WHERE user=? AND kind=?',(user,kind))]


def test_three_sessions_restart_zero_real_calls(rehearsal,monkeypatch,tmp_path):
    def deny(*args,**kwargs):raise AssertionError('Network attempted in rehearsal')
    monkeypatch.setattr(socket.socket,'connect',deny);monkeypatch.setattr(httpx.Client,'request',deny)
    sentinel=tmp_path/'actual-portfolio.sqlite3';sentinel.write_bytes(b'untouched')
    alerts=[];dest=lambda u:'101' if u=='udit' else '202'
    def send(chat,text):alerts.append((chat,text))
    for i in range(3):
        start=NOW+timedelta(days=i)
        cases={'udit':'partial-sell','aman':'buy' if i==0 else 'no-signal'}
        for minute,sec in [(10,0),(19,0),(20,0),(24,59),(25,0),(25,1),(30,0),(31,0)]:
            results=go(rehearsal,start.replace(minute=minute,second=sec),scenarios=cases,resolve=dest,send=send)
            assert all(r['dry_run'] and r['real_broker_calls']==0 and r['reason']=='Verification only' for r in results)
        # new journal/engine instance for each tick (and persisted receipts)
    u=ExecutionJournal(AccountStore(rehearsal,'udit'));a=ExecutionJournal(AccountStore(rehearsal,'aman'))
    assert len(u.orders())==3 and all(r['filled']==70 and r['state']=='CANCELLED' for r in u.orders())
    assert len(a.orders())==1 and a.orders()[0]['filled']==0 and a.orders()[0]['state']=='CANCELLED'
    assert all(r['place_calls']==1 and r['cancel_calls']==1 for r in records(rehearsal,'udit','fixture')+records(rehearsal,'aman','fixture'))
    assert sum('SELL incomplete' in t for _,t in alerts)==3
    assert all('TEST MODE' in text and (('Udit' in text and chat=='101') or ('Aman' in text and chat=='202')) for chat,text in alerts)
    assert sentinel.read_bytes()==b'untouched' and not list(rehearsal.rglob('portfolio.sqlite3'))


def test_no_catchup_pause_and_missing_calendar(rehearsal):
    AccountStore(rehearsal,'aman').set_pause(True)
    cases={'udit':'partial-sell','aman':'buy'}
    go(rehearsal,NOW.replace(minute=20),scenarios=cases) # missed preview
    assert not ExecutionJournal(AccountStore(rehearsal,'udit')).orders()
    go(rehearsal,NOW,scenarios=cases);go(rehearsal,NOW.replace(minute=20),scenarios=cases)
    assert not ExecutionJournal(AccountStore(rehearsal,'aman')).orders()
    out=go(rehearsal,NOW.replace(minute=25),days=set(),scenarios=cases)
    assert all(r['reason']=='Session or prior reviewed date unavailable' for r in out)
    assert ExecutionJournal(AccountStore(rehearsal,'udit')).orders()[0]['state']=='CANCEL_PENDING'
    go(rehearsal,NOW+timedelta(days=1),days=set(),scenarios=cases)
    assert ExecutionJournal(AccountStore(rehearsal,'udit')).orders()[0]['state']=='CANCELLED'
    assert AccountStore(rehearsal,'aman').settings()['mode']=='Paused'


def test_manual_mode_no_fake_submission_without_approval(rehearsal):
    AccountStore(rehearsal,'udit').set_mode('Manual Approval')
    go(rehearsal,NOW);go(rehearsal,NOW.replace(minute=20))
    assert not ExecutionJournal(AccountStore(rehearsal,'udit')).orders()


def test_dry_api_no_dhan_no_approval_no_setup(rehearsal,monkeypatch):
    def blocked(*a,**k):raise AssertionError('Dhan invoked')
    monkeypatch.setattr('executor.app.test_connection',blocked)
    AccountStore(rehearsal,'udit').set_mode('Manual Approval');go(rehearsal,NOW)
    def session(req):return httpx.Response(200,json={'authenticated':True,'user':'udit','csrf':'udit-csrf'})
    client=TestClient(create_app(rehearsal,SessionAuth(ORIGIN,transport=httpx.MockTransport(session)),clock=lambda:NOW))
    h=headers();plan=client.get(PREFIX+'/plan',headers=h).json()
    assert plan['dry_run'] and not plan['actionable'] and plan['tickets']
    assert client.post(PREFIX+'/approve',headers=h,json={'version':plan['tickets'][0]['version']}).status_code==409
    assert client.post(PREFIX+'/test-dhan',headers=h).status_code==409
    assert client.post(PREFIX+'/setup',headers=h,json={'mode':'Automatic'}).status_code==409
    assert client.post('/orders',json={}).status_code==404
    assert client.post(PREFIX+'/pause',headers=h,json={'paused':True}).json()['mode']=='Paused'
    assert client.get(PREFIX+'/status',headers=h).json()['live_enabled'] is False


def test_rehearsal_cannot_use_normal_root(tmp_path):
    from executor.paths import initialize
    normal=tmp_path/'executor';initialize(normal,('udit','aman'))
    with pytest.raises(ValueError):go(normal,NOW)
    with pytest.raises(ValueError):rehearsal_root(normal,create=True)


@pytest.mark.parametrize('dates',[[],['2027-01-04','2027-01-04'],['2027-01-04','2027-01-01'],['2027-01-02'],['2026-12-31']])
def test_invalid_calendar(tmp_path,dates):
    path=tmp_path/'2027.json';data=json.dumps(dates).encode();path.write_bytes(data)
    with pytest.raises(ValueError):reviewed_sessions(path,2027,sha256(data).hexdigest())


def test_calendar_hash_year_and_ist_boundary(tmp_path,rehearsal):
    path=tmp_path/'2027.json';data=b'["2027-01-04"]';path.write_bytes(data)
    assert reviewed_sessions(path,2027,sha256(data).hexdigest())=={'2027-01-04'}
    with pytest.raises(ValueError):reviewed_sessions(path,2027,'0'*64)
    # Fictional cross-year fixture, not official Jan 1 exchange schedule.
    out=go(rehearsal,datetime(2026,12,31,18,30,tzinfo=timezone.utc))
    assert all(r['reason']=='Session or prior reviewed date unavailable' for r in out)
    assert Operations(AccountStore(rehearsal,'udit')).view(datetime(2027,1,1,0,0,tzinfo=IST))['runner']['observed_at'].startswith('2027-01-01')
    for day in (datetime(2026,12,19,15,10,tzinfo=IST),datetime(2026,12,25,15,10,tzinfo=IST)):
        assert all(r['reason']=='Session or prior reviewed date unavailable' for r in go(rehearsal,day))


def backup_module():
    p=Path(__file__).resolve().parents[1]/'scripts'/'backup.py'
    spec=importlib.util.spec_from_file_location('backup_fixture',p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


def test_d09_encrypted_restore_preserves_keys_pending_and_mode(rehearsal,tmp_path):
    m=backup_module();go(rehearsal,NOW);go(rehearsal,NOW.replace(minute=20));go(rehearsal,NOW.replace(minute=25))
    u=AccountStore(rehearsal,'udit');u.set_pause(True);u.save_credentials(b'fictional-encrypted-secret')
    key=tmp_path/'recovery.key';key.write_bytes(os.urandom(32));key.chmod(0o600)
    archive=tmp_path/'backup.enc';target=tmp_path/'restored-isolation'
    with pytest.raises(ValueError):m.backup(rehearsal,archive,key)
    h=m.backup(rehearsal,archive,key,quiesced=True)
    assert h==sha256(archive.read_bytes()).hexdigest() and b'fictional-encrypted-secret' not in archive.read_bytes()
    assert m.restore(archive,target,key)==5
    restored=AccountStore(target/'executor','udit')
    assert restored.load_credentials()==b'fictional-encrypted-secret' and restored.settings()['mode']=='Paused'
    assert ExecutionJournal(restored).orders()==ExecutionJournal(u).orders()
    assert (target/'RESTORE_NOT_ACTIVE').exists()
    with pytest.raises(ValueError):m.restore(archive,target,key)
    with pytest.raises(ValueError):go(target/'executor',NOW)
    with pytest.raises(FileExistsError):m.backup(rehearsal,archive,key,quiesced=True)


def test_d09_wrong_key_and_tamper_no_restore(rehearsal,tmp_path):
    m=backup_module();go(rehearsal,NOW)
    key=tmp_path/'recovery.key';key.write_bytes(os.urandom(32));key.chmod(0o600)
    archive=tmp_path/'backup.enc';target=tmp_path/'restored-isolation';m.backup(rehearsal,archive,key,quiesced=True)
    wrong=tmp_path/'wrong.key';wrong.write_bytes(os.urandom(32));wrong.chmod(0o600)
    with pytest.raises(InvalidTag):m.restore(archive,target,wrong)
    raw=bytearray(archive.read_bytes());raw[-1]^=1;archive.write_bytes(raw)
    with pytest.raises(InvalidTag):m.restore(archive,target,key)
    assert not target.exists()


def test_d07_occupied_port_no_restart():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));s.listen();port=s.getsockname()[1]
        p=subprocess.run([sys.executable,'-m','uvicorn','executor.app:app','--host','127.0.0.1','--port',str(port)],capture_output=True,timeout=10,text=True)
    assert p.returncode!=0 and 'address already in use' in p.stderr.lower()


def test_a03_failed_totp_then_recovery_once(tmp_path):
    from executor.paths import initialize
    from executor.dhan import refresh_token,DhanError
    from executor.jobs import Operations
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    u=AccountStore(root,'udit');a=AccountStore(root,'aman')
    cfg={'client_id':'101','access_token':'old','pin':'1234','totp_secret':'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'}
    u.save_credentials(json.dumps(cfg).encode());a.save_credentials(b'{"client_id":"202","access_token":"peer"}')
    calls=[]
    def broker(req):
        calls.append(req.url.path)
        if req.url.host=='auth.dhan.co':
            if len(calls)<=2:return httpx.Response(400,json={'errorCode':'DH-999','errorMessage':'Invalid TOTP'})
            return httpx.Response(200,json={'dhanClientId':'101','accessToken':'new'})
        return httpx.Response(200,json={'dhanClientId':'101','availableBalance':10})
    with pytest.raises(DhanError):refresh_token(u,httpx.MockTransport(broker))
    assert json.loads(u.load_credentials())['access_token']=='old'
    u=AccountStore(root,'udit');assert refresh_token(u,httpx.MockTransport(broker))['connected']
    assert json.loads(u.load_credentials())['access_token']=='new' and b'peer' in a.load_credentials()
    sent=[];send=lambda chat,text:sent.append((chat,text));ops=Operations(u)
    for _ in range(2):assert ops.deliver('recovery:2026-12-15','DRY RUN · Recovery verified',NOW,resolve=lambda _: '101',send=send)
    assert sent==[('101','DRY RUN · Recovery verified')]


def test_a02_token_issued_funds_unknown(tmp_path):
    from executor.paths import initialize
    from executor.dhan import refresh_token,DhanError
    root=tmp_path/'executor';initialize(root,('udit','aman'));store=AccountStore(root,'udit')
    store.save_credentials(b'{"client_id":"101","access_token":"old"}')
    def broker(req):
        if req.url.path.endswith('/RenewToken'):return httpx.Response(200,json={'accessToken':'new','dhanClientId':'101'})
        return httpx.Response(200,json={'dhanClientId':'101','availableBalance':'bad'})
    with pytest.raises(DhanError) as error:refresh_token(store,httpx.MockTransport(broker))
    assert error.value.evidence['token_issued'] is True and not error.value.evidence.get('funds_identity_verified')
    assert json.loads(store.load_credentials())['access_token']=='new'


def test_d02_http_health_not_authenticated_readiness():
    client=TestClient(create_app())
    assert client.get('/healthz').json()['version']=='0.9.0'
    assert client.get(PREFIX+'/status',headers=headers()).status_code==503


def test_d09_existing_ledger_restored(rehearsal,tmp_path):
    m=backup_module();go(rehearsal,NOW)
    accounts=tmp_path/'accounts';accounts.mkdir(mode=0o700)
    for u in ('udit','aman'):
        d=accounts/u;d.mkdir(mode=0o700);p=d/'portfolio.sqlite3'
        with sqlite3.connect(p) as db:
            db.execute('CREATE TABLE events(id TEXT PRIMARY KEY,body TEXT)');db.execute('INSERT INTO events VALUES(?,?)',(u,'fixture'))
        p.chmod(0o600)
    key=tmp_path/'key';key.write_bytes(os.urandom(32));key.chmod(0o600);archive=tmp_path/'backup.enc'
    m.backup(rehearsal,archive,key,accounts=accounts,quiesced=True)
    target=tmp_path/'restored-isolation';assert m.restore(archive,target,key)==7
    for u in ('udit','aman'):
        with sqlite3.connect(target/'accounts'/u/'portfolio.sqlite3') as db:assert db.execute('SELECT id,body FROM events').fetchall()==[(u,'fixture')]
