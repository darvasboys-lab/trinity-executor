import json
import sqlite3
import httpx
import pytest
from fastapi.testclient import TestClient
from executor.app import create_app, PREFIX
from executor.auth import SessionAuth, SESSION_URL
from executor.account_store import AccountStore
from executor.paths import initialize
from cryptography.fernet import InvalidToken

ORIGIN = 'https://trinity.example.test'
SECRET = 'test-only-token-not-real'


@pytest.fixture
def env(tmp_path):
    root = tmp_path / 'executor'
    initialize(root, ('udit', 'aman'))
    def upstream(request):
        assert str(request.url) == SESSION_URL
        assert request.headers['host'] == '127.0.0.1:8765'
        assert request.headers['sec-fetch-site'] == 'same-origin'
        user = request.headers['cookie'].split('=', 1)[1]
        if user == 'offline':
            raise httpx.ConnectError('offline')
        if user == 'expired':
            return httpx.Response(200, json={'authenticated': False})
        return httpx.Response(200, json={'authenticated': True, 'user': user, 'csrf': user+'-csrf'})
    app = create_app(root, SessionAuth(ORIGIN, transport=httpx.MockTransport(upstream)))
    return root, TestClient(app)


def headers(user='udit', **extra):
    return {'Cookie': '__Host-trinity='+user, 'Sec-Fetch-Site':'same-origin',
            'Origin':ORIGIN, 'X-Trinity-CSRF':user+'-csrf', 'X-Trinity-Action':'executor-v1', **extra}


def test_isolation_and_write_only_credentials(env):
    root, client = env
    u = client.post(PREFIX+'/setup', headers=headers(), json={'mode':'Automatic','capital_paise':12345,'credentials':{'client_id':'example','access_token':SECRET}})
    assert u.status_code == 200, u.text
    assert u.json()['credentials_saved'] and SECRET not in u.text
    assert u.headers['cache-control'] == 'private, no-store'
    a = client.get(PREFIX+'/status', headers=headers('aman', **{'X-Trinity-User':'udit'}))
    assert a.json()['user']=='aman' and a.json()['mode']=='Manual Approval'
    assert not a.json()['credentials_saved'] and a.json()['capital_paise'] is None
    one, two = AccountStore(root,'udit'), AccountStore(root,'aman')
    assert json.loads(one.load_credentials())['access_token']==SECRET
    assert SECRET.encode() not in one.db.read_bytes() and two.load_credentials() is None
    with sqlite3.connect(one.db) as c:
        cipher=c.execute('SELECT ciphertext FROM secrets').fetchone()[0]
    with pytest.raises(InvalidToken):
        two._cipher().decrypt(cipher)
    assert one.db.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize('changes,expected', [({'X-Trinity-CSRF':'bad'},403),({'Origin':'https://elsewhere.test'},403),({'Sec-Fetch-Site':'cross-site'},403),({'X-Trinity-Action':'wrong'},403),({'Cookie':'__Host-trinity=expired'},401),({'Cookie':'__Host-trinity=offline'},503),({'Cookie':'__Host-trinity=unknown'},403)])
def test_denied_requests_do_not_save(env,changes,expected):
    root, client=env
    r=client.post(PREFIX+'/setup',headers=headers(**changes),json={'mode':'Automatic'})
    assert r.status_code==expected
    assert not (root/'users'/'udit'/'executor.sqlite3').exists()


@pytest.mark.parametrize('body',[{'user':'aman'},{'product':'INTRADAY'},{'mode':'DRY_RUN'},{'capital_paise':True},{'capital_paise':-1},{'credentials':{'client_id':'test','access_token':{'secret':SECRET}}},{'credentials':{'client_id':'test'}}])
def test_bad_input_not_echoed(env,body):
    _,client=env
    r=client.post(PREFIX+'/setup',headers=headers(),json=body)
    assert r.status_code==422 and SECRET not in r.text


def test_pause_resumes_previous_mode(env):
    root,client=env
    client.post(PREFIX+'/setup',headers=headers(),json={'mode':'Automatic'})
    for _ in range(2):
        assert client.post(PREFIX+'/pause',headers=headers(),json={'paused':True}).json()['mode']=='Paused'
    assert client.post(PREFIX+'/pause',headers=headers(),json={'paused':False}).json()['mode']=='Automatic'
    assert AccountStore(root,'udit').settings()['mode']=='Automatic'


def test_no_session_no_trades(env):
    _,client=env
    assert client.get(PREFIX+'/status',headers={'Sec-Fetch-Site':'same-origin'}).status_code==401
    assert client.get(PREFIX+'/plan',headers={'Sec-Fetch-Site':'same-origin'}).status_code==401
    assert client.post(PREFIX+'/approve',headers={'Sec-Fetch-Site':'same-origin'},json={'version':'a'*64}).status_code!=200
    assert client.post(PREFIX+'/orders',headers=headers(),json={}).status_code==404


def test_key_loss_not_replaced(env):
    root,_=env
    one=AccountStore(root,'udit')
    one.save_credentials(b'fake')
    one.key.unlink()
    with pytest.raises(FileNotFoundError):
        AccountStore(root,'udit')
    assert not one.key.exists()

def test_dhan_connection_requires_session_and_credentials(env):
    _,client=env
    assert client.post(PREFIX+'/test-dhan',headers=headers(**{'X-Trinity-CSRF':'bad'})).status_code==403
    result=client.post(PREFIX+'/test-dhan',headers=headers())
    assert result.status_code==503 and result.json()['reason']=='credentials_missing'


def test_authenticated_first_session_provisions_only_own_account(env):
    root,client=env
    (root/'users'/'udit').rmdir()
    assert client.get(PREFIX+'/status',headers={'Sec-Fetch-Site':'same-origin'}).status_code==401
    assert not (root/'users'/'udit').exists()
    result=client.get(PREFIX+'/status',headers=headers())
    assert result.status_code==200
    own=root/'users'/'udit'
    assert own.stat().st_mode & 0o777 == 0o700
    assert (own/'credentials.key').stat().st_mode & 0o777 == 0o600
    assert (own/'executor.sqlite3').exists()
    assert not (root/'users'/'aman'/'executor.sqlite3').exists()


def test_same_client_blank_secrets_preserved_and_duplicate_rejected(env):
    root,client=env
    payload={'client_id':'12341536','access_token':SECRET,'pin':'1234','totp_secret':'fixture'}
    assert client.post(PREFIX+'/setup',headers=headers(),json={'credentials':payload}).status_code==200
    store=AccountStore(root,'udit')
    stored=json.loads(store.load_credentials());stored.update(proxy_username='proxy-user',proxy_password='proxy-secret',route={'mode':'connect_proxy','client_id':'12341536','expected_ip':'8.8.4.4','proxy':'https://proxy.example.test:443'})
    store.save_credentials(json.dumps(stored).encode())
    result=client.post(PREFIX+'/setup',headers=headers(),json={'credentials':{'client_id':'12341536','access_token':'','pin':'','totp_secret':''}})
    assert result.status_code==200
    assert json.loads(store.load_credentials())==stored
    status=result.json()['credential_status']
    assert status['client_id_masked']=='***1536' and status['saved']['access_token'] and status['saved']['proxy_password']
    assert SECRET not in result.text and 'proxy-secret' not in result.text and '12341536' not in result.text
    assert client.post(PREFIX+'/setup',headers=headers('aman'),json={'credentials':payload}).status_code==409
    assert not AccountStore(root,'aman').has_credentials()
    assert client.post(PREFIX+'/setup',headers=headers(),json={'credentials':{'client_id':'new','access_token':''}}).status_code==422
    assert json.loads(store.load_credentials())==stored


def test_encrypted_route_and_distinct_ip(env):
    from executor.dhan import account_route
    root,client=env
    def save(user,cid,ip,mode='direct',**extra):
        return client.post(PREFIX+'/setup',headers=headers(user),json={'credentials':{'client_id':cid,'access_token':SECRET},'route':{'mode':mode,'expected_ip':ip,**extra}})
    assert save('udit','101','8.8.4.4').status_code==200
    assert save('aman','202','8.8.4.4','bind',local_address='10.1.0.2').status_code==409
    assert save('aman','202','1.1.1.1','bind',local_address='10.1.0.2').status_code==200
    u=AccountStore(root,'udit')
    assert account_route(u).expected_ip=='8.8.4.4'
    assert b'8.8.4.4' not in u.db.read_bytes()
    assert not (u.db.parent/'route.local.json').exists()


def test_product_is_private_and_mtf_never_live(env):
    root,client=env
    result=client.post(PREFIX+'/setup',headers=headers(),json={'product':'MTF'})
    assert result.status_code==200 and result.json()['product']=='MTF'
    assert result.json()['live_enabled'] is False
    assert client.get(PREFIX+'/status',headers=headers('aman')).json()['product']=='CNC'
    assert client.post(PREFIX+'/approve',headers=headers(),json={'version':'a'*64}).status_code==409


@pytest.mark.parametrize('problem',['invalid_json','invalid_route','missing_key'])
def test_broken_peer_route_does_not_block_setup(env,problem):
    root,client=env
    peer=AccountStore(root,'aman')
    if problem=='missing_key':
        peer.save_credentials(b'{"client_id":"202","access_token":"fixture"}')
        peer.key.unlink()
    else:
        route=peer.db.parent/'route.local.json'
        route.write_text('{broken' if problem=='invalid_json' else '{"mode":"unsupported"}')
        route.chmod(0o600)
    result=client.post(PREFIX+'/setup',headers=headers(),json={'credentials':{'client_id':'101','access_token':SECRET},'route':{'mode':'direct','expected_ip':'8.8.4.4'}})
    assert result.status_code==200
    assert result.json()['route']['expected_ip']=='8.8.4.4'
