"""Royal Gold Telegram cards and definite-rejection fallback."""
from datetime import datetime
from io import BytesIO
import json
import httpx
import pytest
from PIL import Image
from executor import jobs
from executor.account_store import AccountStore
from executor.paths import initialize
from executor.tickets import IST

NOW=datetime(2026,12,15,15,10,tzinfo=IST)
DAY='2026-12-15'
SESSIONS={DAY,'2026-12-16'}

@pytest.fixture
def ops(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    return jobs.Operations(AccountStore(root,'udit'))

def plan():
    return dict(user='udit',trade_date=DAY,mode='Manual Approval',product='CNC',
                adjustedSymbols=['INDPRUD'],recommendations=[
                    dict(symbol='GEM1',sector='Auto',reference_cmp='100',intended_allocation_paise=100000,
                         quantity=0,reason='Awaiting actual portfolio funding')],
                tickets=[dict(side='BUY',symbol='GEM2',quantity=2,limit_price='102.00',state='APPROVED')],
                allocated_capital_paise=100000,broker_cash_cap_paise=100000,
                eligible_buy_cash_paise=100000,reserved_buy_paise=20400)

def evidence():
    return dict(connected=True,token_issued=True,client_id='1231536',
                funds_identity_verified=True,observed_egress='34.180.32.26',intended_egress='34.180.32.26',
                expiry_time='2026-12-16T18:00:00+05:30',broker_ip_registration_verified=None,
                funds={'available_trading_balance':12345})

def order(state='FILLED'):
    return dict(user='udit',state=state,symbol='GEM2',mode='Manual Approval',side='BUY',product='CNC',
                quantity=2,filled=2,limit_price='102.00',client_id='1231536',version='v1')

class Capture:
    def __init__(self,exc=None):self.calls=[];self.exc=exc
    def __call__(self,chat,text):self.calls.append(('text',chat,text))
    def send_photo(self,chat,png,caption):
        self.calls.append(('photo',chat,png,caption))
        if self.exc:raise self.exc('fixture')

def assert_png(call,dry):
    kind,chat,png,caption=call
    assert kind=='photo' and chat=='101' and png.startswith(b'\x89PNG\r\n\x1a\n')
    with Image.open(BytesIO(png)) as image:
        assert image.format=='PNG' and image.width==1080 and 1080<image.height<=6000
        r,g,b=image.convert('RGB').getpixel((0,0))
        assert r>=240 and g>=230 and b>=210
        warm=image.convert('RGB').getpixel((970,0))
        assert warm[0]>warm[2] and warm[2]<b
    with Image.open(BytesIO(png)) as image:
        image.verify()
    assert (not dry or '[TEST MODE]' in caption) and '[DRY RUN]' not in caption and '\n' not in caption

@pytest.mark.parametrize('dry',[False,True])
def test_four_cards_and_dedup(ops,dry):
    send=Capture();resolve=lambda u:'101';kw=dict(resolve=resolve,send=send,dry_run=dry)
    assert ops.ticket_message(plan(),NOW,**kw)
    assert ops.ticket_message(plan(),NOW,**kw)
    summary=ops.health_message(NOW,evidence=evidence(),sessions=SESSIONS,master_ok=True,**kw)
    assert 'VERIFIED CHECKS' in summary['readiness']
    assert ops.closing_message(dict(plan(),orders=[],accounting={'pending_count':0}),NOW,**kw)
    assert ops.order_message(order(),NOW,execution={'filled':2,'trade_value_paise':20000},**kw)
    assert len(send.calls)==4
    for call in send.calls:assert_png(call,dry)
    with ops.store._connection() as db:
        rows=db.execute("SELECT typeof(body),body,state FROM job_runs WHERE kind='delivery'").fetchall()
    assert len(rows)==4
    for kind,body,state in rows:
        assert kind=='text' and state=='SENT' and set(json.loads(body))=={'text','html'}
        assert 'iVBOR' not in body

@pytest.mark.parametrize('changes,master,expected',[
    ({},True,True),({'broker_ip_registration_verified':True},True,True),
    ({'broker_ip_registration_verified':False},True,False),({'connected':False},True,False),
    ({'funds_identity_verified':False},True,False),({'observed_egress':'1.2.3.4'},True,False),
    ({'egress_warning':'mismatch'},True,False),({},False,False),
    ({'expiry_time':'2026-12-16T14:00:00+05:30'},True,False)])
def test_health_readiness(ops,changes,master,expected):
    send=Capture();ev=dict(evidence(),**changes)
    summary=ops.health_message(NOW,evidence=ev,sessions=SESSIONS,master_ok=master,
                               resolve=lambda u:'101',send=lambda c,t:send(c,t))
    assert ('VERIFIED CHECKS' in summary['readiness'])==expected
    assert ('REVIEW REQUIRED' in summary['readiness'])!=expected
    portal=ev['broker_ip_registration_verified']
    note='Verified' if portal is True else 'Mismatch' if portal is False else 'Manual check in Dhan portal'
    assert 'Dhan IP Registration: '+note in send.calls[0][2]

@pytest.mark.parametrize('failure',['render','reject','unknown'])
def test_fallback_and_uncertain_delivery(ops,monkeypatch,failure):
    send=Capture(jobs.DeliveryRejected if failure=='reject' else jobs.DeliveryUnknown if failure=='unknown' else None)
    if failure=='render':
        def fail(spec):raise ValueError('fixture render')
        monkeypatch.setattr(jobs,'render_royal_gold',fail)
    kw=dict(resolve=lambda u:'101',send=send)
    assert ops.ticket_message(plan(),NOW,**kw)==(failure!='unknown')
    expected=['text'] if failure=='render' else ['photo','text'] if failure=='reject' else ['photo']
    assert [x[0] for x in send.calls]==expected
    assert ops.ticket_message(plan(),NOW,**kw)==(failure!='unknown')
    assert [x[0] for x in send.calls]==expected
    assert ops.view(NOW)['telegram']['deliveries'][0]['state']==('UNKNOWN' if failure=='unknown' else 'SENT')

@pytest.mark.parametrize('state',['ACK','REJECTED','UNKNOWN'])
def test_nonfill_remains_text(ops,state):
    send=Capture()
    assert ops.order_message(order(state),NOW,resolve=lambda u:'101',send=send)
    assert [x[0] for x in send.calls]==['text']

def test_photo_transport_contract():
    png=jobs.render_royal_gold(jobs._ticket_card(plan(),NOW,True)[0]);calls=[]
    def ok(req):
        calls.append(req)
        assert req.url.path.endswith('/sendPhoto') and req.method=='POST'
        assert b'image/png' in req.content and b'royal-gold.png' in req.content and png in req.content
        assert b'caption' in req.content and b'chat_id' in req.content
        return httpx.Response(200,json={'ok':True,'result':{'chat':{'id':101,'type':'private'}}})
    jobs.TelegramSender('123:fixture',httpx.MockTransport(ok)).send_photo('101',png,'fixture')
    assert len(calls)==1
    with pytest.raises(jobs.DeliveryRejected):
        jobs.TelegramSender('123:fixture',httpx.MockTransport(lambda r:httpx.Response(400,json={'ok':False}))).send_photo('101',png,'fixture')
    with pytest.raises(jobs.DeliveryUnknown):
        jobs.TelegramSender('123:fixture',httpx.MockTransport(lambda r:httpx.Response(200,json={'ok':True,'result':{'chat':{'id':202,'type':'private'}}}))).send_photo('101',png,'fixture')


def test_full_three_gems_card_is_deterministic():
    p=plan()
    p['recommendations']=[dict(p['recommendations'][0],symbol=s,sector=k)
                          for s,k in [('INDPRUD','Insurance'),('GEM2','Automobile'),('GEM3','Pharmaceuticals')]]
    p['tickets']=[dict(p['tickets'][0],symbol=s) for s in ('GEM1','GEM2','GEM3')]
    card,caption=jobs._ticket_card(p,NOW,True)
    png=jobs.render_royal_gold(card)
    assert png==jobs.render_royal_gold(card)
    assert_png(('photo','101',png,caption),True)

@pytest.mark.parametrize('dry',[False,True])
def test_verified_position_closed_photo(ops,dry):
    send=Capture()
    r=dict(order(),side='SELL',order_type='MARKET',exit_reason='EMA20')
    execution=dict(filled=2,trade_value_paise=20000,position_closed=True,
                   open_quantity=0,entry_price='90',gross_realized_paise=2000)
    assert ops.order_message(r,NOW,resolve=lambda u:'101',send=send,dry_run=dry,execution=execution)
    assert len(send.calls)==1
    assert_png(send.calls[0],dry)
    assert 'Position Closed' in send.calls[0][3]

def test_critical_reapproval_and_cutoff_text_only(ops):
    send=Capture()
    old=dict(user='udit',symbol='ABC',side='BUY',quantity=10,limit_price='100',version='old')
    new=dict(old,limit_price='103',quantity=9,version='new')
    kw=dict(resolve=lambda u:'101',send=send,dry_run=True)
    assert ops.reapproval_message(old,new,NOW,**kw)
    assert ops.incomplete_sell(dict(user='udit',symbol='ABC',order_ref='order1',filled=6,remaining=4,
                             timestamp=NOW.isoformat(),status='PARTIAL',cancel_state='NOT_REQUESTED'),NOW,**kw)
    assert [c[0] for c in send.calls]==['text','text']
    assert 'Order Ref: order1' in send.calls[1][2]


def test_royal_gold_polish_preserves_canvas_and_values():
    p=plan()
    p.update(orders=[dict(side='BUY',symbol='GEM2',filled=2,quantity=2,
                          state='FILLED',cancel_state='NOT_REQUESTED')],
             accounting=dict(pending_count=0,provisional_fee_symbols=[]))
    obs=dict(funds={'eligible_strategy_cash_paise':100000},
             holdings=[dict(symbol='GEM2',quantity=2)])
    card,caption=jobs._closing_card(p,NOW,True,obs)
    assert ('holdings','Strategy Holdings',['GEM2 × 2']) in card['sections']
    png=jobs.render_royal_gold(card)
    assert_png(('photo','101',png,caption),True)
    assert png==jobs.render_royal_gold(card)


def test_cutoff_confirmed_delivery_returns_true_and_deduplicates(ops):
    send=Capture()
    event=dict(user='udit',symbol='ABC',order_ref='cutoff1',filled=6,remaining=4,
               timestamp=NOW.isoformat(),status='PARTIAL',cancel_state='NOT_REQUESTED')
    kw=dict(resolve=lambda u:'101',send=send,dry_run=True)
    assert ops.incomplete_sell(event,NOW,**kw) is True
    assert ops.incomplete_sell(event,NOW,**kw) is True
    assert [c[0] for c in send.calls]==['text']


def test_mobile_mode_chips_and_dynamic_height(monkeypatch):
    from executor import execution
    card,_=jobs._ticket_card(plan(),NOW,False)
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE',None)
    card['live_authorized']=True
    assert jobs._card_mode(card)=='TEST MODE'
    monkeypatch.setattr(execution,'LIVE_CNC_RELEASE','a'*64)
    assert jobs._card_mode(card)=='LIVE MODE'
    live=jobs.render_royal_gold(card)
    card['dry_run']=True
    assert jobs._card_mode(card)=='TEST MODE'
    test=jobs.render_royal_gold(card)
    assert live!=test
    with Image.open(BytesIO(live)) as a, Image.open(BytesIO(test)) as b:
        assert a.size==b.size
        assert a.getpixel((900,70))!=b.getpixel((900,70))
    card['dry_run']=False;card['live_authorized']=False
    assert jobs._card_mode(card)=='TEST MODE'
    p=plan();p['recommendations']*=3
    longer=jobs.render_royal_gold(jobs._ticket_card(p,NOW,True)[0])
    with Image.open(BytesIO(longer)) as a, Image.open(BytesIO(test)) as b:
        assert a.height>b.height


def test_mobile_cash_does_not_invent_balance():
    p=plan();p.update(available_trading_balance='979.46',broker_cash_cap_paise=0)
    card,_=jobs._ticket_card(p,NOW,True)
    capital=next(x for x in card['sections'] if x[0]=='capital')
    assert capital[2][1][3]=='₹979.46 broker balance not eligible'
    del p['available_trading_balance']
    card,_=jobs._ticket_card(p,NOW,True)
    assert next(x for x in card['sections'] if x[0]=='capital')[2][1][3] is None


def test_professional_display_labels_preserve_unknown_codes():
    assert jobs._display_order_state('ACK') == 'Broker Accepted'
    assert jobs._display_order_state('FILLED') == 'Filled'
    assert jobs._display_order_state('UNKNOWN') == 'Unconfirmed'
    assert jobs._display_order_state('BROKER_NEW_CODE') == 'BROKER_NEW_CODE'
    assert jobs._display_cancel_state('NOT_REQUESTED') == 'Not Requested'
    assert jobs._display_reason('Awaiting actual portfolio funding') == 'Awaiting strategy funding'
