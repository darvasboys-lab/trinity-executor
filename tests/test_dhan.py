import csv
import io
import json
from decimal import Decimal
import httpx
import pytest
from executor.dhan import DhanReader,DhanError,totp,obtain_token,refresh_token,test_connection as check_connection
from executor.instruments import parse_master,resolve,refresh_master
from executor.paths import initialize
from executor.account_store import AccountStore

CONFIG={'client_id':'101','access_token':'fake-token'}


def test_reads_only():
    seen=[]
    def broker(req):
        seen.append((req.method,req.url.path))
        assert req.headers['access-token']=='fake-token'
        assert req.headers['client-id']=='101'
        if req.url.path.endswith('/fundlimit'):
            return httpx.Response(200,json={'dhanClientId':'101','availabelBalance':1200.25,'collateralAmount':500})
        if req.url.path.endswith('/holdings'):
            return httpx.Response(200,json=[{'securityId':'10','totalQty':2}])
        if req.url.path.endswith('/positions'):
            return httpx.Response(200,json=[])
        assert json.loads(req.content)=={'NSE_EQ':[10]}
        return httpx.Response(200,json={'status':'success','data':{'NSE_EQ':{'10':{'last_price':100.05}}}})
    reader=DhanReader(CONFIG,httpx.MockTransport(broker))
    assert reader.funds()['available_trading_balance']=='1200.25'
    assert reader.holdings()[0]['totalQty']==2
    assert reader.positions()==[]
    assert reader.ltp([10,10])['prices']=={'10':'100.05'}
    assert seen==[('GET','/v2/fundlimit'),('GET','/v2/holdings'),('GET','/v2/positions'),('POST','/v2/marketfeed/ltp')]
    assert not hasattr(reader,'place_order')


@pytest.mark.parametrize('status,code',[(401,'authentication_or_permission_failed'),(429,'rate_limited'),(500,'broker_unavailable')])
def test_errors_no_secret_echo(status,code):
    reader=DhanReader(CONFIG,httpx.MockTransport(lambda r:httpx.Response(status,json={'errorMessage':'fake-token'})))
    with pytest.raises(DhanError,match=code) as exc:
        reader.funds()
    assert 'fake-token' not in str(exc.value)


def test_wrong_identity_blocks_holdings():
    reader=DhanReader(CONFIG,httpx.MockTransport(lambda r:httpx.Response(200,json={'dhanClientId':'other','availabelBalance':1})))
    with pytest.raises(DhanError,match='account_identity_mismatch'):
        reader.holdings()


def test_totp_and_token_generation():
    secret='GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'
    assert totp(secret,59)=='287082'
    def broker(req):
        assert req.method=='POST' and req.url.host=='auth.dhan.co'
        assert req.url.params['totp']=='287082'
        return httpx.Response(200,json={'dhanClientId':'101','accessToken':'new-token','expiryTime':'example'})
    out=obtain_token(dict(CONFIG,pin='1234',totp_secret=secret),httpx.MockTransport(broker),now=59)
    assert out['access_token']=='new-token' and out['pin']=='1234'


def test_renew_and_separate_storage(tmp_path):
    root=tmp_path/'executor'
    initialize(root,('udit','aman'))
    u,a=AccountStore(root,'udit'),AccountStore(root,'aman')
    u.save_credentials(json.dumps(CONFIG).encode())
    a.save_credentials(b'{"client_id":"202","access_token":"other"}')
    def broker(req):
        if req.url.path.endswith('/RenewToken'):
            assert req.headers['dhanClientId']=='101'
            return httpx.Response(200,json={'accessToken':'new-token','dhanClientId':'101'})
        assert req.headers['access-token']=='new-token'
        return httpx.Response(200,json={'dhanClientId':'101','availabelBalance':1})
    assert refresh_token(u,httpx.MockTransport(broker))['connected']
    assert json.loads(u.load_credentials())['access_token']=='new-token'
    assert json.loads(a.load_credentials())['access_token']=='other'


HEADER='SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_SERIES,SEM_LOT_UNITS\n'
ROW='NSE,E,10,EQUITY,ABC,5,EQ,1\n'

def test_exact_instrument_resolution():
    master=parse_master(HEADER+ROW+'BSE,E,11,EQUITY,ABC,5,EQ,1\nNSE,D,12,FUTSTK,ABC,5,EQ,1\n')
    assert resolve(master,'abc').security_id==10
    assert resolve(master,'ABC').tick_size==Decimal('0.05')
    with pytest.raises(ValueError):
        resolve(master,'AB')
    ambiguous=parse_master(HEADER+ROW+'NSE,E,11,EQUITY,ABC,1,EQ,1\n')
    with pytest.raises(ValueError):
        resolve(ambiguous,'ABC')


def test_invalid_download_preserves_master(tmp_path):
    path=tmp_path/'scrip_master.csv'
    path.write_text('prior')
    with pytest.raises(ValueError):
        refresh_master(path,httpx.MockTransport(lambda r:httpx.Response(200,text='not a csv')))
    assert path.read_text()=='prior'


@pytest.mark.parametrize('bad', [
    {'dhanClientId':'202','availableBalance':1},
    {'dhanClientId':'101','availableBalance':'NaN'},
    {'dhanClientId':'101','availableBalance':1,'collateralAmount':'invalid'},
])
def test_a02_failed_recheck_invalidates_previous_identity(bad):
    calls = []
    def broker(req):
        calls.append(req.url.path)
        if req.url.path.endswith('/holdings'):
            return httpx.Response(200,json=[{'dhanClientId':'101','totalQty':2}])
        if req.url.path.endswith('/profile'):
            return httpx.Response(200,json={'dhanClientId':bad['dhanClientId']})
        assert req.url.path.endswith('/fundlimit')
        return httpx.Response(200, json=bad if len(calls)>1 else
                              {'dhanClientId':'101','availableBalance':0})
    reader = DhanReader(CONFIG, httpx.MockTransport(broker))
    assert reader.funds()['available_trading_balance'] == '0'
    with pytest.raises(DhanError):
        reader.funds()
    if bad['dhanClientId']!='101':
        with pytest.raises(DhanError):reader.holdings()
        assert calls[-1].endswith('/profile')
    else:
        assert reader.holdings()==[{'dhanClientId':'101','totalQty':2}]
        assert calls[-1].endswith('/holdings')
    assert len(calls) == 3


@pytest.mark.parametrize('method', ['positions','holdings'])
def test_t07_foreign_row_rejected_even_after_valid_funds(method):
    def broker(req):
        if req.url.path.endswith(('/fundlimit','/profile')):
            return httpx.Response(200,json={'dhanClientId':'101','availableBalance':1})
        return httpx.Response(200,json=[{'dhanClientId':'101'},{'dhanClientId':'202'}])
    reader = DhanReader(CONFIG,httpx.MockTransport(broker))
    with pytest.raises(DhanError,match='account_identity_mismatch'):
        getattr(reader,method)()


@pytest.mark.parametrize('payload', [None, {}, [None], []])
def test_c05_empty_is_distinct_from_unreadable(payload):
    def broker(req):
        if req.url.path.endswith(('/fundlimit','/profile')):
            return httpx.Response(200,json={'dhanClientId':'101','availableBalance':1})
        return httpx.Response(200,json=payload)
    reader = DhanReader(CONFIG,httpx.MockTransport(broker))
    if payload == []:
        assert reader.holdings() == []
    else:
        with pytest.raises(DhanError):
            reader.holdings()


def test_token_expiry_display_only():
    import base64
    from executor.dhan import token_expiry
    enc=base64.urlsafe_b64encode(b'{"exp":1800000000}').decode().rstrip('=')
    assert token_expiry({'access_token':'e30.'+enc+'.fixture'})=='2027-01-15T08:00:00+00:00'
    assert token_expiry({'access_token':'opaque','expiry_time':'2026-12-16T17:00:00+05:30'})=='2026-12-16T11:30:00+00:00'
    assert token_expiry({'access_token':'opaque','expiry_time':'example'}) is None
    assert token_expiry({'access_token':'a.!.b'}) is None


def test_on_demand_recovery_once_and_profile_expiry(tmp_path):
    from executor.dhan import reader_for_account
    root=tmp_path/'executor';initialize(root,('udit',))
    store=AccountStore(root,'udit')
    store.save_credentials(json.dumps(dict(CONFIG,pin='1234',totp_secret='GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ')).encode())
    calls=[]
    def broker(req):
        calls.append(req.url.path)
        if req.url.host=='auth.dhan.co':
            return httpx.Response(200,json={'dhanClientId':'101','accessToken':'new-token'})
        if req.headers['access-token']=='fake-token':
            return httpx.Response(401,json={'errorCode':'DH-901'})
        if req.url.path.endswith('/profile'):
            return httpx.Response(200,json={'dhanClientId':'101','tokenValidity':'16/12/2026 17:00'})
        if req.url.path.endswith('/holdings'):return httpx.Response(200,json=[])
        return httpx.Response(200,json={'dhanClientId':'101','availableBalance':1})
    evidence=check_connection(store,httpx.MockTransport(broker))
    assert evidence['expiry_time']=='2026-12-16T11:30:00+00:00'
    assert calls.count('/app/generateAccessToken')==1
    assert json.loads(store.load_credentials())['expiry_time']==evidence['expiry_time']


def test_failed_recovery_digest_cooldown(tmp_path):
    from executor.dhan import reader_for_account
    root=tmp_path/'executor';initialize(root,('udit',))
    store=AccountStore(root,'udit')
    store.save_credentials(json.dumps(dict(CONFIG,pin='1234',totp_secret='GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ')).encode())
    attempts=[]
    def broker(req):
        if req.url.host=='auth.dhan.co':
            attempts.append(1)
            return httpx.Response(400,json={'errorCode':'DH-901','errorMessage':'Invalid TOTP'})
        return httpx.Response(401,json={'errorCode':'DH-901'})
    for _ in range(2):
        with pytest.raises(DhanError):reader_for_account(store,httpx.MockTransport(broker)).funds()
    assert len(attempts)==1

@pytest.mark.parametrize('status,code,message,empty', [
    (500,'DH-1111','No holdings available',True),
    (500,'DH-1111','Service unavailable',False),
    (500,'DH-999','No holdings available',False),
    (401,'DH-1111','No holdings available',False),
    (429,'DH-1111','No holdings available',False),
    (503,None,'No holdings available',False),
])
def test_empty_holdings_broker_response(status,code,message,empty):
    seen=[]
    def broker(req):
        seen.append((req.method,req.url.path))
        if req.url.path.endswith('/profile'):
            return httpx.Response(200,json={'dhanClientId':'101'})
        return httpx.Response(status,json={'errorCode':code,'errorMessage':message})
    reader=DhanReader(CONFIG,httpx.MockTransport(broker))
    if empty:
        assert reader.holdings()==[]
        # The identical response on positions must never imply a flat book.
        with pytest.raises(DhanError):
            reader.positions()
    else:
        with pytest.raises(DhanError):
            reader.holdings()
    assert seen[:2]==[('GET','/v2/profile'),('GET','/v2/holdings')]


def test_connection_accepts_explicit_empty_delivery_book(tmp_path):
    root=tmp_path/'executor'
    initialize(root,('udit',))
    store=AccountStore(root,'udit')
    store.save_credentials(json.dumps(CONFIG).encode())
    def broker(req):
        if req.url.path.endswith('/fundlimit'):
            return httpx.Response(200,json={'dhanClientId':'101','availabelBalance':100})
        if req.url.path.endswith('/holdings'):
            return httpx.Response(500,json={'errorCode':'DH-1111','errorMessage':'No holdings available'})
        assert req.url.path.endswith('/profile')
        return httpx.Response(200,json={'dhanClientId':'101'})
    evidence=check_connection(store,httpx.MockTransport(broker))
    assert evidence['connected'] is True
    assert evidence['holding_count']==0
    assert evidence['funds_identity_verified'] is True
