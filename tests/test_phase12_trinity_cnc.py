"""Phase 12 isolated CNC reference pricing; no real broker mutation."""
from datetime import timedelta
from decimal import Decimal
import json
import httpx
import pytest
from executor.execution import (LIVE_CNC_RELEASE,LIVE_MTF_RELEASE,cnc_authorization,
    DhanLiveOrderAdapter,ExecutionJournal,payload,route_fingerprint)
from executor.tickets import (collect_trinity_inputs,fetch_trinity_indicative_quotes,
    prepare_tickets,verified_price,TRINITY_REFERENCE_MAX_AGE_SECONDS)
from executor.jobs import authorized_cnc_job
from test_prestaging_live_contract import authorized,order,trade,MASTER
from test_execution import SEND
from test_tickets import inputs,NOW

RELEASE='a'*64


def approve_sha(store,sha=RELEASE):
    p=store.db.parent/'LIVE_CNC_APPROVED.local.json'
    data=json.loads(p.read_text());data['release_sha']=sha
    p.write_text(json.dumps(data))


def collect(plan,at,*,age=2,received_age=1,opened=True):
    def handler(req):
        assert req.method=='GET' and req.url.host=='127.0.0.1'
        assert req.url.path=='/api/free-quotes'
        return httpx.Response(200,json={'marketOpen':opened,'quotes':{
            s:dict(price=1000.0001,source='Yahoo Finance',
                   quoteAt=(at-timedelta(seconds=age)).isoformat(),
                   receivedAt=(at-timedelta(seconds=received_age)).isoformat())
            for s in req.url.params['symbols'].split(',')}})
    x=inputs()
    eligible={k:x[k] for k in ('eligible_strategy_cash_paise','eligible_broker_cash_paise',
                'reserved_buy_paise','open_buys','open_sells','verified_sellable')}
    eligible['verified_sellable']={'A':100}
    return collect_trinity_inputs(plan,master=MASTER,eligible=eligible,fee_reserve=x['fee_reserve'],
        clock=lambda:at,quote_fetch=lambda symbols,clock:fetch_trinity_indicative_quotes(
            symbols,clock=clock,transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize('sha,valid',[('a'*40,True),('a'*64,True),('A'*64,False),('g'*64,False),('a'*63,False)])
def test_release_hash_and_hard_lock(authorized,sha,valid):
    approve_sha(authorized,sha)
    assert LIVE_CNC_RELEASE is None and LIVE_MTF_RELEASE is None
    assert cnc_authorization(authorized,fixture_release=sha)['enabled'] is valid
    assert not cnc_authorization(authorized)['enabled']
    assert not cnc_authorization(authorized,fixture_release='b'*64)['enabled']
    calls=[]
    adapter=DhanLiveOrderAdapter(authorized,httpx.MockTransport(lambda r:calls.append(r)),fixture_release=None)
    with pytest.raises(PermissionError):
        adapter.place(payload(dict(product='CNC',side='BUY',quantity=1,security_id=1,limit_price='1020'),'fixture','101',Decimal('.10')))
    assert calls==[]


@pytest.mark.parametrize('age,receipt,opened,valid',[(2,1,True,True),(5,1,True,True),(6,1,True,True),
    (7,6,True,True),(58,16,True,True),(120,60,True,True),(180,60,True,True),
    (181,60,True,False),(-1,0,True,False),(2,-1,True,False),(2,1,False,False),(1,2,True,False)])
def test_reference_freshness(age,receipt,opened,valid):
    p=inputs()['plan'];x=collect(p,NOW,age=age,received_age=receipt,opened=opened)
    assert bool(x['quotes']) is valid
    if valid:
        q=x['quotes']['A'];assert q.trade_at is None and q.reference_at is not None
        assert verified_price(x['instruments']['A'],q,NOW,TRINITY_REFERENCE_MAX_AGE_SECONDS)==Decimal('1000')
    else:assert x['quotes']=={}


def test_zero_capital_no_buy():
    p=inputs()['plan'];p.update(funded=False,cash_paise=0,holdings=[],buy_candidates=[],vacancies=3)
    x=collect(p,NOW);x.pop('observed_at')
    r=prepare_tickets(p,user='udit',now=NOW,mode='Automatic',**x)
    assert r['tickets']==[] and r['equity_paise']==0
    assert 'Awaiting capital' in r['reasons']['account']


@pytest.mark.parametrize('side',['BUY','SELL'])
@pytest.mark.parametrize('age,receipt',[(2,1),(58,16),(120,60)])
def test_trinity_cnc_fixture_lifecycle(authorized,side,age,receipt):
    approve_sha(authorized)
    journal=ExecutionJournal(authorized)
    p=inputs()['plan']
    if side=='SELL':
        p['holdings'][0].update(quantity=100,action='SELL')
        p['buy_candidates']=[]
    else:
        p['buy_candidates']=p['buy_candidates'][:1]
    view=journal.prepare(p,now=NOW,settings_generation=journal.context()['settings_generation'],**collect(p,NOW,age=age,received_age=receipt))
    ticket=view['tickets'][0];assert ticket['side']==side
    assert ticket['quote_source']=='Trinity:Yahoo Finance'
    assert ticket['quote_time_kind']=='provider_reference_not_exchange_trade'
    journal.approve(ticket['version'],NOW)
    calls=[];book={};fills=[]
    def handler(req):
        calls.append((req.method,req.url.path))
        if req.method=='POST':
            body=json.loads(req.content)
            assert body['transactionType']==side
            assert body['orderType']==('LIMIT' if side=='BUY' else 'MARKET')
            assert body['price']==(1020 if side=='BUY' else 0)
            book.update(order('ACK12',body['correlationId'],ticket['symbol'],ticket['security_id'],
                side=side,quantity=body['quantity'],filled=0,status='PENDING',price=body['price']))
            return httpx.Response(200,json={'orderId':'ACK12','orderStatus':'PENDING'})
        if '/correlation/' in req.url.path:return httpx.Response(200,json=book) if book else httpx.Response(404)
        if '/external/' in req.url.path:return httpx.Response(404)
        if req.url.path=='/v2/orders':return httpx.Response(200,json=[book] if book else [])
        if req.url.path=='/v2/trades/ACK12':return httpx.Response(200,json=fills)
        pytest.fail('Unexpected HTTP request '+req.url.path)
    def adapter():return DhanLiveOrderAdapter(authorized,httpx.MockTransport(handler),fixture_release=RELEASE)
    kw=dict(clock=lambda:SEND,sessions={'2026-12-15'},load_current=lambda u,d:p,collect_inputs=lambda u,p:collect(p,SEND,age=age,received_age=receipt))
    authorized_cnc_job(journal,adapter(),'execute',**kw)
    assert journal.orders()[0]['state']=='ACK'
    book.update(orderStatus='TRADED',filledQty=ticket['quantity'],remainingQuantity=0)
    fills.append(trade(book,ticket['quantity'],price=1000))
    reopened=ExecutionJournal(authorized)
    authorized_cnc_job(reopened,adapter(),'execute',**kw)
    assert reopened.orders()[0]['state']=='FILLED'
    assert sum(m=='POST' for m,_ in calls)==1
    assert not any('marketfeed' in path for _,path in calls)
