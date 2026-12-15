from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import httpx
import pytest
from executor.tickets import prepare_tickets, normalize_dhan_quotes
from executor.execution import payload, order_json
from executor.jobs import Operations, TelegramSender
from test_tickets import NOW, inputs
from test_execution import env, ticket, SEND
from test_operations import env as ops_env

@pytest.mark.parametrize('cap,expected',[('1010.04','1010.00'),('1100','1020.00'),(None,'1020.00')])
def test_buy_limit_circuit_and_fee_reserve(cap,expected):
    x=inputs();x['quotes']['B']=replace(x['quotes']['B'],upper_circuit=cap)
    t=prepare_tickets(**x)['tickets'][0]
    assert t['order_type']=='LIMIT' and Decimal(t['limit_price'])==Decimal(expected)
    assert Decimal(t['limit_price'])%Decimal('.10')==0
    assert t['quantity']*int(Decimal(t['limit_price'])*100)+t['fee_reserve_paise']<=60000000
    assert t['reference_cmp']=='1000'

@pytest.mark.parametrize('cap',['NaN','999','0'])
def test_bad_circuit_evidence_does_not_create_buy(cap):
    x=inputs();x['quotes']['B']=replace(x['quotes']['B'],upper_circuit=cap)
    assert all(t['symbol']!='B' for t in prepare_tickets(**x)['tickets'])

def test_market_sell_manual_approval_allows_price_drift_and_lower_fill(env):
    _,j,b,e,clock,_=env;t=ticket(j,'SELL');x=inputs();p=x.pop('plan')
    for k in ('user','mode','now'):x.pop(k)
    p['holdings'][0].update(quantity=100,action='SELL');p['buy_candidates']=[];x['verified_sellable']={'A':100}
    x['quotes']={s:replace(q,price='900',trade_at=SEND-timedelta(seconds=30),received_at=SEND-timedelta(seconds=1)) for s,q in x['quotes'].items()};x['observed_at']=SEND
    e.submit_current(t['version'],load_current=lambda *_:p,collect_inputs=lambda *_:x)
    request=b.calls[0][1];assert request['orderType']=='MARKET' and json.loads(order_json(request))['price']==0
    r=j.orders()[0];assert r['reference_cmp']=='900' and r['limit_price'] is None and r['quantity']==100
    report=b.reports[r['correlation']];report.update(filled=100,status='FILLED',trades=[dict(ref='fill-market',quantity=100,price_paise=85000)])
    e.poll();assert j.orders()[0]['state']=='FILLED'

def test_quote_normalization_preserves_upper_circuit():
    x=inputs();snap={'segment':'NSE_EQ','received_at':NOW.isoformat(),'quotes':{'2':{'last_price':'1000','last_trade_time':'15/12/2026 15:09:50','upper_circuit_limit':'1010.10'}}}
    q=normalize_dhan_quotes(snap,x['instruments'],trade_timezone='Asia/Kolkata')['B']
    assert q.upper_circuit=='1010.10'

def test_html_templates_escape_and_truthfully_report_ack(ops_env):
    _,_,u,a=ops_env;sent=[];send=lambda chat,text:sent.append((chat,text));resolve=lambda user:'101' if user=='udit' else '202'
    plan=dict(user='udit',trade_date='2026-12-15',mode='Automatic',tickets=[dict(side='SELL',symbol='<bad&>',quantity=2,reference_cmp='100',order_type='MARKET',limit_price=None,state='PREVIEW',version='a')])
    assert u.ticket_message(plan,NOW,resolve=resolve,send=send,dry_run=True)
    assert '[TEST MODE]' in sent[-1][1] and '&lt;bad&amp;&gt;' in sent[-1][1] and '<bad&>' not in sent[-1][1]
    r=dict(user='udit',side='SELL',symbol='ABC',mode='Automatic',quantity=2,filled=0,state='ACK',order_type='MARKET',limit_price=None,version='b',client_id='12345678',order_id='RAW-ORDER-ID')
    assert u.order_message(r,NOW,resolve=resolve,send=send,dry_run=True)
    msg=sent[-1][1];assert 'Order Submitted' in msg and 'Order Executed' not in msg and 'RAW-ORDER-ID' not in msg and '***5678' in msg and '12345678' not in msg
    assert not u.order_message(dict(r,state='FILLED',filled=2),NOW,resolve=resolve,send=send,dry_run=True)
    assert u.order_message(dict(r,state='FILLED',filled=2),NOW,resolve=resolve,send=send,dry_run=True,execution=dict(filled=2,trade_value_paise=20000))
    assert 'Position Closed' not in sent[-1][1]
    assert u.order_message(dict(r,state='FILLED',filled=2),NOW,resolve=resolve,send=send,dry_run=True,execution=dict(filled=2,trade_value_paise=20000,position_closed=True,open_quantity=0,entry_price='90',gross_realized_paise=2000))
    assert 'Position Closed' in sent[-1][1] and 'Gross Realized P&amp;L' in sent[-1][1]
    assert all(chat=='101' for chat,_ in sent)

def test_health_expiry_and_unknown_whitelist(ops_env):
    _,_,u,_=ops_env;now=NOW.replace(hour=17);evidence=dict(connected=True,token_issued=True,funds_identity_verified=True,observed_egress='1.1.1.1',intended_egress='1.1.1.1',expiry_time='2026-12-16T15:34:59+05:30')
    result=u.health_message(now,evidence=evidence,sessions={'2026-12-16'},master_ok=True)
    assert not result['expiry_through_next_session'] and 'REVIEW' in result['readiness']
    evidence['expiry_time']='2026-12-16T15:35:00+05:30'
    result=u.health_message(now,evidence=evidence,sessions={'2026-12-16'},master_ok=True)
    assert result['expiry_through_next_session'] and 'VERIFIED CHECKS' in result['readiness']
    assert result['broker_ip_registration_verified'] is None
    evidence['broker_ip_registration_verified']=False
    result=u.health_message(now,evidence=evidence,sessions={'2026-12-16'},master_ok=True)
    assert result['expiry_through_next_session'] and 'REVIEW' in result['readiness']
    assert u.view(now)['health']['readiness']==result['readiness']

def test_sender_html_parse_mode():
    def handler(req):
        data=json.loads(req.content);assert data['parse_mode']=='HTML' and data['text']=='<b>Safe</b>'
        return httpx.Response(200,json={'ok':True,'result':{'chat':{'id':101,'type':'private'}}})
    TelegramSender('123:fake',httpx.MockTransport(handler))('101','<b>Safe</b>')

def test_private_cards_reapproval_rejection_unknown_and_notices(ops_env):
    _,_,u,a=ops_env;sent=[];resolve=lambda _: '101';send=lambda c,t:sent.append(t)
    old=dict(user='udit',symbol='A&',side='BUY',quantity=10,limit_price='100',version='old')
    new=dict(old,limit_price='103',quantity=9,version='new')
    assert u.reapproval_message(old,new,NOW,resolve=resolve,send=send,dry_run=True)
    assert 'Approval Expired (&gt;2% Price Move)' in sent[-1] and 'A&amp;' in sent[-1]
    with pytest.raises(ValueError):u.reapproval_message(old,dict(new,limit_price='102'),NOW,resolve=resolve,send=send)
    r=dict(user='udit',symbol='A',side='BUY',quantity=10,filled=0,limit_price='100',order_type='LIMIT',mode='Automatic',version='order',client_id='12345678')
    for state,label in [('REJECTED','Order Rejected'),('UNKNOWN','Submission Unconfirmed')]:
        assert u.order_message(dict(r,state=state),NOW,resolve=resolve,send=send,dry_run=True)
        assert label in sent[-1] and 'Order Executed' not in sent[-1]
    u.settings_notice({'mode':'Manual Approval'},{'mode':'Paused'},NOW)
    u.ownership_notice({'A&':28},{'A&':0},NOW)
    u.flush_notices(NOW,resolve=resolve,send=send);n=len(sent)
    assert 'Settings Updated' in sent[-2] or 'Settings Updated' in sent[-1]
    assert any('Reconciliation Required' in t and 'A&amp;' in t for t in sent)
    u.flush_notices(NOW,resolve=resolve,send=send);assert len(sent)==n
    assert not a.view(NOW)['telegram']['deliveries']

def test_health_recovery_requires_full_verified_checks(ops_env):
    _,_,u,_=ops_env;sent=[];resolve=lambda _: '101';send=lambda c,t:sent.append(t);now=NOW.replace(hour=17)
    u.health_message(now,evidence={'connected':False},sessions={'2026-12-16'},master_ok=True,resolve=resolve,send=send)
    evidence=dict(connected=True,token_issued=True,funds_identity_verified=True,observed_egress='1.1.1.1',intended_egress='1.1.1.1',broker_ip_registration_verified=True,expiry_time='2026-12-16T15:35:00+05:30')
    u.health_message(now+timedelta(seconds=1),evidence=evidence,sessions={'2026-12-16'},master_ok=True,resolve=resolve,send=send)
    assert sum('TOKEN RECOVERY VERIFIED' in t for t in sent)==1
    u.health_message(now+timedelta(seconds=2),evidence=evidence,sessions={'2026-12-16'},master_ok=True,resolve=resolve,send=send)
    assert sum('TOKEN RECOVERY VERIFIED' in t for t in sent)==1
