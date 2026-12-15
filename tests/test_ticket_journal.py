from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from executor.account_store import AccountStore
from executor.app import create_app, PREFIX
from executor.auth import SessionAuth
from executor.dhan import DhanReader
from executor.paths import initialize
from executor.tickets import TicketJournal,TicketConflict,Quote,prepare_current,prepare_dhan_current,normalize_dhan_quotes
from test_tickets import inputs,NOW
from test_phase02 import headers,ORIGIN


@pytest.fixture
def stores(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    return root,TicketJournal(AccountStore(root,'udit')),TicketJournal(AccountStore(root,'aman'))


def prepare(journal, *, now=NOW, cash=60000000, revision=7, observe=None, **changes):
    data=inputs();plan=data.pop('plan');plan['ledger_revision']=revision
    for key in ('user','now','mode'):data.pop(key)
    data['eligible_broker_cash_paise']=cash
    data['quotes']={s:Quote(q.security_id,q.segment,q.source,q.price,now-timedelta(seconds=2),now-timedelta(seconds=1)) for s,q in data['quotes'].items()}
    data.update(changes)
    return journal.prepare(plan,now=now,observed_at=observe or now,settings_generation=journal.context()['settings_generation'],**data)


def test_t01_t03_concurrent_batch_reserves_once(stores):
    root,journal,_=stores
    with ThreadPoolExecutor(max_workers=2) as pool:
        a,b=list(pool.map(lambda _:prepare(TicketJournal(AccountStore(root,'udit'))),range(2)))
    assert a==b and a['reserved_buy_paise']<=60000000
    with journal.store._connection() as db:
        assert db.execute('SELECT COUNT(*) FROM daily_plans').fetchone()[0]==1
        assert db.execute('SELECT COUNT(*),SUM(reserved_paise) FROM order_intents').fetchone()==(1,a['reserved_buy_paise'])


def test_t01_double_approval_survives_restart(stores):
    root,journal,_=stores
    v=prepare(journal)['tickets'][0]['version']
    with ThreadPoolExecutor(max_workers=2) as pool:
        a,b=list(pool.map(lambda _:journal.approve(v,NOW),range(2)))
    assert a==b
    reopened=TicketJournal(AccountStore(root,'udit'))
    assert reopened.view(NOW)['tickets'][0]['state']=='APPROVED'
    assert reopened.view(NOW)['tickets'][0]['approved_at']==a['approved_at']


def test_t03_reprice_reapprove_and_aba(stores):
    _,journal,_=stores
    first=prepare(journal)['tickets'][0]['version'];journal.approve(first,NOW)
    same=prepare(journal,now=NOW+timedelta(seconds=1))['tickets'][0]
    assert same['version']==first and same['state']=='APPROVED'
    changed=prepare(journal,now=NOW+timedelta(seconds=2),cash=50000000)['tickets'][0]
    assert changed['version']!=first and changed['state']=='PREVIEW'
    with pytest.raises(TicketConflict):journal.approve(first,NOW+timedelta(seconds=2))
    back=prepare(journal,now=NOW+timedelta(seconds=3))['tickets'][0]
    assert back['version'] not in (first,changed['version']) and back['state']=='PREVIEW'
    assert back['terms_version']==same['terms_version']


def test_reject_older_evidence_and_ledger_revision(stores):
    _,journal,_=stores
    latest=NOW+timedelta(seconds=3);prepare(journal,now=latest,revision=8)
    with pytest.raises(TicketConflict):prepare(journal,now=latest+timedelta(seconds=1),observe=NOW,revision=8)
    with pytest.raises(TicketConflict):prepare(journal,now=latest+timedelta(seconds=1),revision=7)
    assert journal.view(latest)['tickets'][0]['ledger_revision']==8


def test_pause_resume_invalidates_old_approval_and_reservation(stores):
    _,journal,_=stores
    v=prepare(journal)['tickets'][0]['version'];journal.approve(v,NOW)
    journal.store.set_pause(True)
    assert journal.view(NOW)['reserved_buy_paise']==0 and not journal.view(NOW)['actionable']
    with pytest.raises(TicketConflict):journal.approve(v,NOW)
    journal.store.set_pause(False)
    with pytest.raises(TicketConflict):journal.approve(v,NOW)
    renewed=prepare(journal,now=NOW+timedelta(seconds=1))['tickets'][0]
    assert renewed['version']!=v and renewed['state']=='PREVIEW'


def test_cutoff_and_next_day_cannot_approve(stores):
    _,journal,_=stores
    v=prepare(journal)['tickets'][0]['version'];cutoff=NOW.replace(minute=25)
    for t in (cutoff, NOW+timedelta(days=1)):
        assert journal.view(t)['reserved_buy_paise']==0 and not journal.view(t)['actionable']
        with pytest.raises(TicketConflict):journal.approve(v,t)


def test_t07_foreign_approval_and_mode_separate(stores):
    _,u,a=stores
    uv=prepare(u)['tickets'][0]['version'];av=prepare(a)['tickets'][0]['version']
    assert uv!=av
    with pytest.raises(TicketConflict):a.approve(uv,NOW)
    a.store.set_mode('Automatic')
    auto=prepare(a,now=NOW+timedelta(seconds=1))
    assert auto['mode']=='Automatic' and not auto['actionable']
    with pytest.raises(TicketConflict):a.approve(auto['tickets'][0]['version'],NOW+timedelta(seconds=1))
    assert u.approve(uv,NOW)['state']=='APPROVED'


def test_withdrawn_candidate_releases_cash_and_never_revives_version(stores):
    _,j,_=stores
    v=prepare(j)['tickets'][0]['version']
    zero=prepare(j,now=NOW+timedelta(seconds=1),cash=0)
    assert zero['tickets']==[] and zero['reserved_buy_paise']==0
    with pytest.raises(TicketConflict):j.approve(v,NOW+timedelta(seconds=1))
    assert prepare(j,now=NOW+timedelta(seconds=2))['tickets'][0]['version']!=v


def test_approval_api_private_and_no_broker_polling(stores,monkeypatch):
    root,u,a=stores
    version=prepare(u)['tickets'][0]['version']
    def upstream(request):
        assert request.url.host=='127.0.0.1'
        user=request.headers['cookie'].split('=',1)[1]
        return httpx.Response(200,json={'authenticated':True,'user':user,'csrf':user+'-csrf'})
    def forbidden(*args,**kwargs):raise AssertionError('No broker call')
    monkeypatch.setattr('executor.dhan.request',forbidden)
    client=TestClient(create_app(root,SessionAuth(ORIGIN,transport=httpx.MockTransport(upstream)),clock=lambda:NOW))
    for _ in range(15):
        assert client.get(PREFIX+'/plan',headers=headers()).json()['tickets'][0]['version']==version
    assert client.get(PREFIX+'/plan',headers=headers('aman',**{'X-Trinity-User':'udit'})).json()['tickets']==[]
    for hdr,status in ((headers('aman'),409),(headers(**{'X-Trinity-CSRF':'bad'}),403)):
        assert client.post(PREFIX+'/approve',headers=hdr,json={'version':version}).status_code==status
    assert client.post(PREFIX+'/approve',headers=headers(),json={'version':version,'quantity':999}).status_code==422
    assert client.post(PREFIX+'/approve',headers=headers(),json={'version':version}).json()['state']=='APPROVED'
    assert client.post(PREFIX+'/orders',headers=headers(),json={}).status_code==404


def test_prepare_current_rejects_ledger_change(stores,monkeypatch):
    _,j,_=stores
    x=inputs();plan=x.pop('plan');calls=[]
    def load(*args):
        calls.append(args)
        return {**plan,'ledger_revision':7+len(calls)}
    monkeypatch.setattr('executor.trinity_source.load_plan',load)
    for k in ('user','now','mode'):x.pop(k)
    with pytest.raises(TicketConflict,match='portfolio'):
        prepare_current(j,'app','accounts',collect_inputs=lambda *args:dict(x,observed_at=NOW),clock=lambda:NOW)
    assert j.view(NOW)['tickets']==[]


def test_prepare_current_rejects_setting_change(stores,monkeypatch):
    _,j,_=stores
    x=inputs();plan=x.pop('plan')
    monkeypatch.setattr('executor.trinity_source.load_plan',lambda *args:plan)
    for k in ('user','now','mode'):x.pop(k)
    def collect(*args):
        j.store.set_pause(True)
        return dict(x,observed_at=NOW)
    with pytest.raises(TicketConflict,match='Settings changed'):
        prepare_current(j,'app','accounts',collect_inputs=collect,clock=lambda:NOW)


def test_dhan_full_quote_adapter_and_missing_timestamp(stores,monkeypatch):
    _,j,_=stores
    x=inputs();plan=x['plan'];inst=x['instruments'];calls=[]
    monkeypatch.setattr('executor.trinity_source.load_plan',lambda *args:plan)
    def broker(req):
        calls.append(req.url.path)
        if req.url.path.endswith('/fundlimit'):
            return httpx.Response(200,json={'dhanClientId':'101','availableBalance':99999999})
        assert req.url.path.endswith('/marketfeed/quote')
        assert json.loads(req.content)=={'NSE_EQ':[1,2,3]}
        return httpx.Response(200,json={'status':'success','data':{'NSE_EQ':{'1':{'last_price':1000,'last_trade_time':'15/12/2026 15:09:58'},'2':{'last_price':1000,'last_trade_time':'15/12/2026 15:09:58'},'3':{'last_price':1000}}}})
    reader=DhanReader({'client_id':'101','access_token':'fake'},httpx.MockTransport(broker))
    original=reader.quote_snapshot
    def quote(ids):
        raw=original(ids);raw['received_at']=(NOW-timedelta(seconds=1)).isoformat();return raw
    monkeypatch.setattr(reader,'quote_snapshot',quote)
    def eligibility(user,plan,reader):
        assert user=='udit';reader.funds()
        return {k:x[k] for k in ('eligible_strategy_cash_paise','eligible_broker_cash_paise','reserved_buy_paise','open_buys','open_sells','verified_sellable')}
    r=prepare_dhan_current(j,'app','accounts',master={s:{i} for s,i in inst.items()},eligibility=eligibility,
                           fee_reserve=x['fee_reserve'],max_quote_age_seconds=5,trade_timezone='Asia/Kolkata',clock=lambda:NOW,reader_factory=lambda store:reader)
    assert calls==['/v2/fundlimit','/v2/marketfeed/quote']
    assert r['tickets'][0]['symbol']=='B' and 'C' in r['reasons']
    assert r['reserved_buy_paise']<=60000000
