"""Explicit TEST/LIVE preference; no network or actual broker transport."""
import json
import httpx
import pytest
from fastapi.testclient import TestClient
from executor import execution
from executor.account_store import AccountStore
from executor.app import create_app,PREFIX
from executor.auth import SessionAuth
from executor.paths import initialize
from executor.tickets import TicketJournal
from test_g_audit import route_config

RELEASE='a'*64

@pytest.fixture
def account(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    store=AccountStore(root,'udit')
    route_config(store)
    store.save_credentials(b'{"client_id":"101","access_token":"fixture"}')
    path=store.db.parent/'LIVE_CNC_APPROVED.local.json'
    def marker(mode=None, **extra):
        data=dict(phase=10,user='udit',client_id='101',route_sha256=execution.route_fingerprint(store),release_sha=RELEASE,approved=True)
        if mode is not None:data['mode']=mode
        data.update(extra)
        path.write_text(json.dumps(data));path.chmod(0o600)
    marker()
    def session(req):
        user=req.headers['cookie'].split('=',1)[1]
        return httpx.Response(200,json={'authenticated':True,'user':user,'csrf':user+'-csrf'})
    client=TestClient(create_app(root,SessionAuth('https://trinity.example.test',transport=httpx.MockTransport(session))))
    def headers(user='udit'):
        return {'Cookie':'__Host-trinity='+user,'Sec-Fetch-Site':'same-origin','Origin':'https://trinity.example.test',
                'X-Trinity-CSRF':user+'-csrf','X-Trinity-Action':'executor-v1'}
    return root,store,marker,client,headers

def test_current_release_cannot_be_armed(account):
    root,store,marker,client,headers=account
    assert execution.LIVE_CNC_RELEASE is None and execution.LIVE_MTF_RELEASE is None
    assert store.selected_live_release() is None
    r=client.get(PREFIX+'/status',headers=headers())
    assert r.status_code==200 and r.json()['execution_environment']=='TEST' and not r.json()['live_available']
    r=client.post(PREFIX+'/execution-mode',headers=headers(),json={'environment':'LIVE','confirmed':True})
    assert r.status_code==409 and store.selected_live_release() is None
    store.set_live_release(RELEASE)
    assert not execution.cnc_authorization(store)['enabled']

def test_reviewed_gate_requires_separate_user_opt_in(account,monkeypatch):
    root,store,marker,client,headers=account
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE',RELEASE)
    assert execution.cnc_authorization(store)['available'] and not execution.cnc_authorization(store)['enabled']
    assert client.post(PREFIX+'/execution-mode',headers=headers(),json={'environment':'LIVE'}).status_code==409
    before=TicketJournal(store).context()['settings_generation']
    r=client.post(PREFIX+'/execution-mode',headers=headers(),json={'environment':'LIVE','confirmed':True})
    assert r.status_code==200, r.text
    assert r.json()['execution_environment']=='LIVE' and r.json()['live_enabled']
    assert TicketJournal(store).context()['settings_generation']==before+1
    assert AccountStore(root,'aman').selected_live_release() is None
    r=client.post(PREFIX+'/execution-mode',headers=headers(),json={'environment':'TEST'})
    assert r.status_code==200 and r.json()['execution_environment']=='TEST'
    assert store.selected_live_release() is None and not execution.cnc_authorization(store)['enabled']
    assert TicketJournal(store).context()['settings_generation']==before+2

def test_automatic_requires_explicit_mode_review_and_new_opt_in(account,monkeypatch):
    _,store,marker,_,_=account
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE',RELEASE)
    store.set_live_release(RELEASE)
    assert execution.cnc_authorization(store)['enabled']
    store.set_mode('Automatic')
    assert store.selected_live_release() is None
    assert not execution.cnc_authorization(store)['available']
    marker('Automatic')
    assert execution.cnc_authorization(store)['available'] and not execution.cnc_authorization(store)['enabled']
    store.set_live_release(RELEASE)
    assert execution.cnc_authorization(store)['enabled']
    store.set_pause(True)
    assert store.selected_live_release() is None and not execution.cnc_authorization(store)['enabled']
    store.set_pause(False)
    assert store.settings()['mode']=='Automatic' and not execution.cnc_authorization(store)['enabled']

def test_identity_and_product_change_clear_live_selection(account,monkeypatch):
    _,store,marker,_,_=account
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE',RELEASE)
    store.set_live_release(RELEASE)
    store.save_credentials(b'{"client_id":"101","access_token":"renewed"}')
    assert store.selected_live_release()==RELEASE
    store.configure(product='MTF')
    assert store.selected_live_release() is None and not execution.cnc_authorization(store)['enabled']
    store.configure(product='CNC');store.set_live_release(RELEASE)
    store.save_credentials(b'{"client_id":"other","access_token":"fixture"}')
    assert store.selected_live_release() is None and not execution.cnc_authorization(store)['enabled']


@pytest.mark.parametrize('value,expected', [(None,None),('',None),('a'*40,'a'*40),('b'*64,'b'*64),('A'*40,None),('a'*39,None),('g'*64,None),(' '+ 'a'*40,None)])
def test_deployment_release_identity(monkeypatch,value,expected):
    if value is None:
        monkeypatch.delenv('TRINITY_EXECUTOR_CNC_RELEASE',raising=False)
    else:
        monkeypatch.setenv('TRINITY_EXECUTOR_CNC_RELEASE',value)
    assert execution.configured_cnc_release()==expected


def test_deployment_release_does_not_arm_accounts(account,monkeypatch):
    root,store,marker,client,headers=account
    monkeypatch.setenv('TRINITY_EXECUTOR_CNC_RELEASE',RELEASE)
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE',execution.configured_cnc_release())
    assert execution.cnc_authorization(store)['available']
    assert not execution.cnc_authorization(store)['enabled']
    assert not execution.cnc_authorization(AccountStore(root,'aman'))['enabled']
    assert client.post(PREFIX+'/execution-mode',headers=headers(),json={'environment':'LIVE','confirmed':True}).status_code==200
    assert execution.cnc_authorization(store)['enabled']
    assert not execution.cnc_authorization(AccountStore(root,'aman'))['enabled']


def test_multi_mode_marker_allows_webui_switch_without_new_marker(account,monkeypatch):
    _,store,marker,client,headers=account
    marker(modes=['Manual Approval','Automatic'])
    path=store.db.parent/'LIVE_CNC_APPROVED.local.json'
    original=path.read_bytes()
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE',RELEASE)
    assert client.post(PREFIX+'/execution-mode',headers=headers(),
                       json={'environment':'LIVE','confirmed':True}).status_code==200
    assert execution.cnc_authorization(store)['enabled']
    for mode in ('Automatic','Manual Approval'):
        response=client.post(PREFIX+'/setup',headers=headers(),json={'mode':mode})
        assert response.status_code==200, response.text
        # Existing account-store policy clears LIVE on mode change. Authorization
        # remains available without new operator approval; explicit UI opt-in remains.
        assert store.selected_live_release() is None
        assert execution.cnc_authorization(store)['available']
        assert not execution.cnc_authorization(store)['enabled']
        response=client.post(PREFIX+'/execution-mode',headers=headers(),
                             json={'environment':'LIVE','confirmed':True})
        assert response.status_code==200, response.text
        assert execution.cnc_authorization(store)['enabled']
        assert path.read_bytes()==original


@pytest.mark.parametrize('fields',[{'modes':['Manual Approval']},{'mode':'Manual Approval'},{}])
def test_manual_only_markers_block_automatic(account,monkeypatch,fields):
    _,store,marker,client,headers=account
    marker(**fields)
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE',RELEASE)
    store.set_live_release(RELEASE)
    assert execution.cnc_authorization(store)['enabled']
    assert client.post(PREFIX+'/setup',headers=headers(),json={'mode':'Automatic'}).status_code==200
    result=execution.cnc_authorization(store)
    assert not result['available'] and not result['enabled']
    assert client.post(PREFIX+'/execution-mode',headers=headers(),
                       json={'environment':'LIVE','confirmed':True}).status_code==409
    # Even an already selected release cannot bypass the mode restriction.
    store.set_live_release(RELEASE)
    assert not execution.cnc_authorization(store)['enabled']


@pytest.mark.parametrize('fields',[
    {'modes':[]}, {'modes':['Paused']}, {'modes':['Manual Approval','unknown']},
    {'modes':'Manual Approval'}, {'modes':None}, {'modes':42},
    {'modes':{'Manual Approval':True}}, {'modes':[['Manual Approval']]},
    {'modes':['Manual Approval','Manual Approval']},
    {'modes':['Automatic','Automatic']},
    {'mode':'Manual Approval','modes':['Manual Approval','Automatic']},
])
def test_malformed_multi_mode_markers_fail_closed(account,monkeypatch,fields):
    _,store,marker,_,_=account
    marker(**fields)
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE',RELEASE)
    store.set_live_release(RELEASE)
    result=execution.cnc_authorization(store)
    assert not result['available'] and not result['enabled']
    assert result['authorization_evidence']=='INVALID'
