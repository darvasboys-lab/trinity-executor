import json
import httpx
import pytest
from executor.dhan import DhanReader,DhanError,conservative_cnc_cash_cap
from executor.execution import phase10_authorization,ExecutionJournal
from executor.jobs import cap_reviewed_cash,production_job
from test_g_audit import route_config,stores
from test_ticket_journal import prepare
from test_execution import SEND

FUNDS=dict(dhanClientId='101',availabelBalance='1200.259',withdrawableBalance='1000',collateralAmount='200',receiveableAmount='100',blockedPayoutAmount='50')

@pytest.mark.parametrize('changes,expected', [({},85025),({'withdrawableBalance':'100'},10000),({'collateralAmount':'2000'},0),({'receiveableAmount':None},None),({'collateralAmount':'-1'},None),({'blockedPayoutAmount':'NaN'},None),({'availableBalance':'999'},None),({'withdrawableBalance':False},None)])
def test_cash_cap(changes,expected):
    assert conservative_cnc_cash_cap(dict(FUNDS,**changes))==expected


def test_read_only_snapshot_and_endpoint_lock():
    seen=[]
    def handle(req):
        key=(req.method,req.url.path);seen.append(key)
        if key==('GET','/v2/profile'):return httpx.Response(200,json={'dhanClientId':'101'})
        if key==('GET','/v2/fundlimit'):return httpx.Response(200,json=FUNDS)
        if key in [('GET','/v2/holdings'),('GET','/v2/positions')]:return httpx.Response(200,json=[])
        if key==('POST','/v2/marketfeed/quote'):return httpx.Response(200,json={'status':'success','data':{'NSE_EQ':{'1':{'last_price':100,'last_trade_time':'15/12/2026 15:10:00'}}}})
        pytest.fail('unexpected transport call')
    r=DhanReader({'client_id':'101','access_token':'fixture'},httpx.MockTransport(handle))
    result=r.read_only_snapshot([1]);assert result['funds']['value']['cnc_cash_cap_paise']==85025
    assert result['holdings']['value']==[] and result['positions']['value']==[] and result['quotes']['value']
    before=list(seen)
    for method,path in [('POST','/orders'),('PUT','/orders/1'),('DELETE','/orders/1'),('POST','/positions/convert'),('GET','/profile/../orders')]:
        with pytest.raises(DhanError,match='read_only_endpoint_required'):r._read(method,path)
    assert seen==before


def test_cash_failure_does_not_infer_ownership_or_block_verified_sell():
    eligible={'eligible_broker_cash_paise':200000,'verified_sellable':{'A':2}}
    def handle(req):return httpx.Response(503,json={})
    r=DhanReader({'client_id':'101','access_token':'fixture'},httpx.MockTransport(handle))
    out=cap_reviewed_cash(eligible,r);assert out['eligible_broker_cash_paise'] is None and out['verified_sellable']=={'A':2}
    r=DhanReader({'client_id':'101','access_token':'fixture'},httpx.MockTransport(lambda _:httpx.Response(200,json=FUNDS)))
    assert cap_reviewed_cash(eligible,r)['eligible_broker_cash_paise']==85025
    assert cap_reviewed_cash(dict(eligible,eligible_broker_cash_paise=1000),r)['eligible_broker_cash_paise']==1000
    assert cap_reviewed_cash(dict(eligible,eligible_broker_cash_paise=None),r)['eligible_broker_cash_paise'] is None
    r=DhanReader({'client_id':'101','access_token':'fixture'},httpx.MockTransport(lambda _:httpx.Response(200,json=dict(FUNDS,dhanClientId='202'))))
    with pytest.raises(DhanError,match='account_identity_mismatch'):cap_reviewed_cash(eligible,r)


def test_authorization_file_cannot_unlock_phase09(stores):
    _,u,a=stores
    route_config(u.store);u.store.save_credentials(b'{"client_id":"101","access_token":"fixture"}')
    route_config(a.store,'connect_proxy',egress_proxy_url='https://proxy.example.test:8080');a.store.save_credentials(b'{"client_id":"202","access_token":"fixture"}')
    assert phase10_authorization(u.store)['authorization_evidence']=='ABSENT'
    data=dict(phase=10,user='udit',client_id='101',release_sha='a'*40,approved=True)
    path=u.store.db.parent/'phase10.authorization.local.json';path.write_text(json.dumps(data));path.chmod(0o600)
    peer=a.store.db.parent/path.name;peer.write_text(json.dumps(data));peer.chmod(0o600)
    assert phase10_authorization(u.store)['authorization_evidence']=='PRESENT_UNREVIEWED'
    assert phase10_authorization(a.store)['authorization_evidence']=='INVALID'
    for j in (u,a):
        j.store.set_mode('Automatic');prepare(j)
        for job in ('execute','cutoff'):
            out=production_job(j.store,job,clock=lambda:SEND,sessions={'2026-12-15'})
            assert not out['live_enabled'] and not out['live_authorization']['enabled'] and out['real_order_mutations']==0
        assert not ExecutionJournal(j.store).orders()
    path.chmod(0o644);assert phase10_authorization(u.store)['authorization_evidence']=='INVALID'


def test_phase09_private_notice_is_labelled(stores):
    from executor.jobs import Operations
    _,u,_=stores;ops=Operations(u.store);sent=[]
    ops.settings_notice({'mode':'Paused'},{'mode':'Automatic'},SEND)
    ops.flush_notices(SEND,resolve=lambda _:'101',send=lambda _,text:sent.append(text),dry_run=True)
    assert len(sent)==1 and sent[0].startswith('[TEST MODE] ')
    ops.flush_notices(SEND,resolve=lambda _:'101',send=lambda _,text:sent.append(text),dry_run=True)
    assert len(sent)==1
