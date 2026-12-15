"""Offline handover corrections. All network traffic uses MockTransport."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json

import httpx
import pytest

from executor.account_store import AccountStore
from executor.dhan import AccountRoute, DhanError, account_route, reader_for_account, refresh_token, test_connection as check_connection
from executor.instruments import parse_master, resolve, tick_price, validate_tick_price
from executor.paths import initialize


@pytest.fixture
def accounts(tmp_path):
    root=tmp_path/'executor'
    initialize(root,('udit','aman'))
    out={}
    for user,client,route in [('udit','101',dict(mode='direct',expected_ip='8.8.4.4')),
                              ('aman','202',dict(mode='bind',expected_ip='1.1.1.1',local_address='10.1.0.2'))]:
        store=AccountStore(root,user)
        store.save_credentials(json.dumps(dict(client_id=client,access_token=user+'-test-token')).encode())
        path=store.db.parent/'route.local.json'
        path.write_text(json.dumps(dict(route,client_id=client)))
        path.chmod(0o600)
        out[user]=store
    return out


def fake_routes(monkeypatch,broken=None,wrong_ip=None,wrong_identity=None):
    calls=[]
    def factory(route):
        def handler(req):
            calls.append((route.user,req.method,req.url.path,req.url.host))
            if route.user==broken:
                raise httpx.ConnectError('private proxy failure')
            if req.url.host=='api.ipify.org':
                assert 'access-token' not in req.headers and 'client-id' not in req.headers and not req.url.query
                return httpx.Response(200,text='9.9.9.9' if route.user==wrong_ip else route.expected_ip)
            assert req.headers.get('access-token') in (route.user+'-test-token',route.user+'-renewed-token')
            if req.url.path.endswith('/RenewToken'):
                assert req.headers['dhanClientId']==route.client_id
                return httpx.Response(200,json={'accessToken':route.user+'-renewed-token','dhanClientId':route.client_id})
            assert req.headers['client-id']==route.client_id
            if req.url.path.endswith('/profile'):
                return httpx.Response(200,json={'dhanClientId':route.client_id,'tokenValidity':'2026-12-16T17:00:00+05:30'})
            if req.url.path.endswith('/fundlimit'):
                return httpx.Response(200,json={'dhanClientId':'999' if route.user==wrong_identity else route.client_id,'availableBalance':1000})
            if req.url.path.endswith('/ltp'):
                return httpx.Response(200,json={'status':'success','data':{'NSE_EQ':{'10':{'last_price':100}}}})
            assert req.url.path.endswith(('/holdings','/positions'))
            return httpx.Response(200,json=[])
        return httpx.MockTransport(handler)
    monkeypatch.setattr(AccountRoute,'transport',factory)
    return calls


def test_t07_concurrent_separate_reads_renewal_and_egress(accounts,monkeypatch):
    calls=fake_routes(monkeypatch)
    def run(user):
        store=accounts[user]
        evidence=check_connection(store)
        assert evidence['observed_egress']==evidence['intended_egress']
        assert evidence['broker_ip_registration_verified'] is None
        assert evidence['funds_identity_verified'] is True
        assert refresh_token(store)['connected']
        reader=reader_for_account(store)
        assert reader.funds()['available_trading_balance']=='1000'
        assert reader.holdings()==reader.positions()==[]
        assert reader.ltp([10])['prices']=={'10':'100'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run,accounts))
    for user,store in accounts.items():
        assert json.loads(store.load_credentials())['access_token']==user+'-renewed-token'
        assert sum(c[0]==user and c[3]=='api.ipify.org' for c in calls)==2
        assert sum(c[0]==user and c[2].endswith('/RenewToken') for c in calls)==1
    assert all(c[2] in ('/','/v2/fundlimit','/v2/holdings','/v2/positions','/v2/marketfeed/ltp','/v2/RenewToken','/v2/profile') for c in calls)


@pytest.mark.parametrize('problem',['missing','proxy_outage','wrong_egress','wrong_identity','switched_credentials'])
def test_no_fallback_and_peer_survives(accounts,monkeypatch,problem):
    a=accounts['aman'];p=a.db.parent/'route.local.json'
    if problem=='missing':p.unlink()
    if problem=='proxy_outage':p.write_text(json.dumps(dict(mode='https_proxy',expected_ip='1.1.1.1',client_id='202',proxy='https://proxy.example.test:443')))
    if problem=='switched_credentials':a.save_credentials(accounts['udit'].load_credentials())
    calls=fake_routes(monkeypatch,broken='aman' if problem=='proxy_outage' else None,
                      wrong_ip='aman' if problem=='wrong_egress' else None,
                      wrong_identity='aman' if problem=='wrong_identity' else None)
    with pytest.raises(DhanError):check_connection(a)
    assert all(c[0]=='aman' for c in calls)
    if problem in ('missing','switched_credentials'):assert calls==[]
    if problem in ('proxy_outage','wrong_egress'):assert all(c[3]=='api.ipify.org' for c in calls)
    assert check_connection(accounts['udit'])['connected']


def test_route_selection_ignores_env_and_no_direct_aman(accounts,monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY','http://wrong.example.test:9')
    monkeypatch.setenv('DHAN_ACCESS_TOKEN','stale-test-override')
    selected=[]
    monkeypatch.setattr(httpx,'HTTPTransport',lambda **kwargs:selected.append(kwargs))
    account_route(accounts['udit']).transport()
    account_route(accounts['aman']).transport()
    assert selected[0]==dict(verify=True,trust_env=False,retries=0,local_address=None,proxy=None)
    assert selected[1]==dict(verify=True,trust_env=False,retries=0,local_address='10.1.0.2',proxy=None)
    with pytest.raises(DhanError):AccountRoute.parse('aman',dict(mode='direct',expected_ip='1.1.1.1',client_id='202'))
    with pytest.raises(DhanError):AccountRoute.parse('aman',dict(mode='https_proxy',expected_ip='1.1.1.1',client_id='202',proxy='https://user:password@proxy.test:443'))


def test_duplicate_route_and_explicit_wrong_route(accounts):
    p=accounts['aman'].db.parent/'route.local.json'
    data=json.loads(p.read_text());data['expected_ip']='8.8.4.4';p.write_text(json.dumps(data))
    with pytest.raises(DhanError,match='account_routes_not_distinct'):account_route(accounts['aman'])
    data['expected_ip']='1.1.1.1';p.write_text(json.dumps(data))
    with pytest.raises(DhanError,match='account_route_identity_mismatch'):
        reader_for_account(accounts['aman'],account_route(accounts['udit']))


def test_broker_error_code_is_observed_not_assumed(accounts):
    transport=httpx.MockTransport(lambda req:httpx.Response(403,json={'errorCode':'DH-999','errorMessage':'Rejected token udit-test-token https://example.test/path'}))
    with pytest.raises(DhanError) as exc:reader_for_account(accounts['udit'],transport).funds()
    assert exc.value.broker_code=='DH-999'
    assert 'udit-test-token' not in str(exc.value.details()) and 'https://' not in str(exc.value.details())


HEADER='SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_SERIES,SEM_LOT_UNITS\n'
ROWS='NSE,E,2493,EQUITY,ORIENTHOT,1.0000,EQ,1\nNSE,E,27839,EQUITY,SAILIFE,10.0000,EQ,1\nNSE,E,5751,EQUITY,SANSERA,10.0000,EQ,1\nNSE,E,10,EQUITY,SYNTHETIC,5,EQ,1\n'

@pytest.mark.parametrize('symbol,security_id,tick,valid,invalid',[
    ('ORIENTHOT',2493,'0.01','100.01','100.005'),('SAILIFE',27839,'0.10','1000.10','1000.05'),
    ('SANSERA',5751,'0.10','2000.20','2000.05'),('SYNTHETIC',10,'0.05','100.05','100.03')])
def test_a08_real_tick_fixtures(symbol,security_id,tick,valid,invalid):
    instrument=resolve(parse_master(HEADER+ROWS),symbol)
    assert instrument.security_id==security_id and instrument.tick_size==Decimal(tick)
    assert Decimal(validate_tick_price(valid,instrument.tick_size))==Decimal(valid)
    with pytest.raises(ValueError):validate_tick_price(invalid,instrument.tick_size)
    for side in ('BUY','SELL'):
        result=tick_price(invalid,instrument.tick_size,side)
        assert Decimal(result)%instrument.tick_size==0
        assert (Decimal(result)>=Decimal(invalid)) if side=='BUY' else (Decimal(result)<=Decimal(invalid))
        assert validate_tick_price(result,instrument.tick_size)==result
