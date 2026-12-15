"""Existing Trinity quotes are never executable broker price evidence."""
from datetime import datetime, timedelta, timezone
import httpx
from executor.tickets import fetch_trinity_indicative_quotes, verified_price, Quote, IST
from executor.instruments import Instrument
from decimal import Decimal
import pytest


def test_existing_quote_service_is_indicative_and_batched():
    now=datetime(2026,12,15,15,10,tzinfo=IST)
    calls=[]
    def handler(req):
        assert req.url.host=='127.0.0.1' and req.url.port==8765
        assert req.url.path=='/api/free-quotes'
        names=req.url.params['symbols'].split(',')
        calls.append(names)
        return httpx.Response(200,json={'marketOpen':True,'quotes':{
            s:dict(price=100.05,source='Yahoo Finance',quoteAt=(now-timedelta(seconds=30)).isoformat(),receivedAt=now.isoformat())
            for s in names}})
    out=fetch_trinity_indicative_quotes(['A','B','C','D','E'],clock=lambda:now,transport=httpx.MockTransport(handler))
    assert calls==[['A','B','C','D'],['E']]
    assert out['A']['indicative'] is True and out['A']['source']=='Yahoo Finance'
    q=Quote(1,'NSE_EQ','Yahoo Finance',out['A']['price'],now,now)
    with pytest.raises(ValueError,match='Executable Dhan quote unavailable'):
        verified_price(Instrument('A',1,Decimal('0.05')),q,now,5)


@pytest.mark.parametrize('source,age', [('Dhan',1),('Google Finance',181),('Yahoo Finance',-60)])
def test_bad_or_stale_quote_omitted(source,age):
    now=datetime(2026,12,15,15,10,tzinfo=IST)
    transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'marketOpen':True,'quotes':{
        'A':dict(price=100,source=source,quoteAt=(now-timedelta(seconds=age)).isoformat(),receivedAt=now.isoformat())}}))
    assert fetch_trinity_indicative_quotes(['A'],clock=lambda:now,transport=transport)=={}
