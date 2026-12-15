"""Offline MTF integration checks. No real broker transport."""
import json
from decimal import Decimal
from datetime import timedelta

import httpx
import pytest

from executor.account_store import AccountStore
from executor.paths import initialize
from executor.execution import (
    LIVE_CNC_RELEASE, LIVE_MTF_RELEASE, DhanLiveOrderAdapter,
    cnc_authorization, mtf_authorization, payload, route_fingerprint,
)
from executor.portfolio import PortfolioJournal
from executor import jobs
from executor.tickets import paise
from test_phase11_mtf import inputs, evidence, NOW
from test_prestaging_live_contract import authorized, order, trade


def test_mtf_independent_mock_gate(authorized):
    release='a'*40
    assert LIVE_CNC_RELEASE is None and LIVE_MTF_RELEASE is None
    assert cnc_authorization(authorized,fixture_release=release)['enabled']
    assert not mtf_authorization(authorized,fixture_release=release)['enabled']
    calls=[]
    def handler(request):
        calls.append(request.method)
        assert request.method=='POST'
        body=json.loads(request.content)
        assert body['productType']=='MTF' and body['orderType']=='LIMIT'
        assert Decimal(str(body['price']))==Decimal('1020')
        return httpx.Response(200,json={'orderId':'mock-mtf','orderStatus':'TRANSIT'})
    adapter=DhanLiveOrderAdapter(authorized,httpx.MockTransport(handler),fixture_release=release,product='MTF')
    request=payload(dict(product='MTF',side='BUY',quantity=2,security_id=1,limit_price='1020.0'),'corr','101',Decimal('.10'))
    with pytest.raises(PermissionError):adapter.place(request)
    assert not calls
    marker=authorized.db.parent/'LIVE_MTF_APPROVED.local.json'
    marker.write_text(json.dumps(dict(phase=11,user=authorized.db.parent.name,client_id='101',route_sha256=route_fingerprint(authorized),release_sha=release,approved=True)))
    marker.chmod(0o600)
    assert mtf_authorization(authorized,fixture_release=release)['enabled']
    assert not mtf_authorization(authorized)['enabled']
    assert not cnc_authorization(authorized)['enabled']
    adapter.place(request)
    assert calls==['POST']
    sell=payload(dict(product='MTF',side='SELL',quantity=2,security_id=1,limit_price=None),'sellcorr','101',Decimal('.10'))
    assert sell['productType']=='MTF' and sell['orderType']=='MARKET' and sell['price']==0
    wrong=json.loads(marker.read_text());wrong['user']='aman'
    marker.write_text(json.dumps(wrong))
    assert not mtf_authorization(authorized,fixture_release=release)['enabled']


def test_mtf_fill_stays_outside_cnc_ledger(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit',))
    store=AccountStore(root,'udit');store.set_product('MTF')
    class Ledger:
        home=tmp_path/'udit'
        def snapshot(self):
            return dict(positions=[],strategy=dict(sold=[]),transactions=[],audit=[],revision=7)
        def submit(self,*args,**kwargs):
            raise AssertionError('MTF must not write the CNC ledger')
    j=PortfolioJournal(store,Ledger())
    x=inputs();plan=x.pop('plan');x.pop('user');x.pop('mode');now=x.pop('now')
    view=j.prepare(plan,now=now,observed_at=now,settings_generation=j.context()['settings_generation'],mtf_evidence=evidence(),**x)
    t=view['tickets'][0];j.approve(t['version'],now)
    request=j.claim(t['version'],t,now+timedelta(minutes=10),client_id='101',tick=Decimal('.10'),eligible_cash=6000000,sellable=None)
    assert request['productType']=='MTF'
    report=dict(product='MTF',client_id='101',correlation=request['correlationId'],order_id='mtf-1',security_id=2,side='BUY',quantity=t['quantity'],filled=t['quantity'],status='FILLED',trades=[dict(ref='mtf-trade',quantity=t['quantity'],price_paise=paise(t['limit_price']),exchange_time='2026-12-15 15:20:00')])
    with pytest.raises(ValueError):j.reconcile(t['version'],dict(report,product='CNC'))
    j.reconcile(t['version'],report)
    result=j.sync_confirmed({},trade_timezone='Asia/Kolkata')
    assert 'mtf-trade' in result['pending']
    assert j.ownership()['owned']=={}
    with store._connection() as db:
        assert db.execute('SELECT product FROM owned_lots').fetchone()==('MTF',)
        assert db.execute('SELECT synced FROM owned_lots').fetchone()==(0,)


@pytest.mark.parametrize('enabled',[False,True])
def test_live_notice_label_follows_gate(tmp_path,monkeypatch,enabled):
    root=tmp_path/'executor';initialize(root,('udit',))
    store=AccountStore(root,'udit');calls=[]
    monkeypatch.setattr(jobs,'job_authorizations',lambda s:{'CNC':{'enabled':enabled},'MTF':{'enabled':False}})
    for name in ('closing_message','flush_notices','order_notices'):
        def capture(self,*args,_name=name,**kwargs):
            calls.append((_name,kwargs['dry_run']))
        monkeypatch.setattr(jobs.Operations,name,capture)
    result=jobs.production_job(store,'reconcile',clock=lambda:NOW.replace(minute=30),sessions=set(),
        reconcile=lambda s:{'pending':[]},send=lambda *a:None)
    assert result['outcome']=='OK' and result['real_order_mutations']==0
    assert calls==[(name,not enabled) for name in ('closing_message','flush_notices','order_notices')]
