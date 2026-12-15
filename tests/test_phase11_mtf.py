from copy import deepcopy
from datetime import datetime,timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from executor.account_store import AccountStore
from executor.instruments import Instrument
from executor.paths import initialize
from executor.strategy import STRATEGY
from executor.tickets import Quote,TicketJournal,prepare_tickets,paise,ticket_version

NOW=datetime(2026,12,15,15,10,tzinfo=ZoneInfo('Asia/Kolkata'))


def inputs():
    inst=Instrument('B',2,Decimal('0.10'))
    return dict(plan=dict(strategy=STRATEGY,signal_date='2026-12-14',trade_date='2026-12-15',ledger_revision=7,
        cash_paise=30000000,funded=True,risk=dict(known=True,denominator=3),vacancies=3,holdings=[],
        buy_candidates=[dict(symbol='B',sector='IT')]),user='udit',now=NOW,mode='Manual Approval',
        instruments={'B':inst},quotes={'B':Quote(2,'NSE_EQ','Dhan','1000',NOW-timedelta(seconds=2),NOW-timedelta(seconds=1))},
        max_quote_age_seconds=5,eligible_strategy_cash_paise=30000000,eligible_broker_cash_paise=30000000,
        reserved_buy_paise=0,open_buys={},open_sells=set(),verified_sellable={},fee_reserve=lambda *a:1000)


def evidence():
    return dict(verified=True,user='udit',trade_date='2026-12-15',observed_at=NOW.isoformat(),pledge_verified=True,
        collateral_excluded=True,eligible_mtf_cash_paise=10000000,unpledged_cash_paise=6000000,
        scrips={'B':dict(eligible=True,security_id=2,margin_bps=2500,financing_reserve_bps=100,charges_reserve_paise=1000)})


def test_cnc_default_and_mtf_conservative_cap():
    x=inputs();cnc=prepare_tickets(**x)['tickets'][0]
    assert cnc['product']=='CNC' and cnc['order_type']=='LIMIT' and Decimal(cnc['limit_price'])==1020
    mtf=prepare_tickets(**x,product='MTF',mtf_evidence=evidence())['tickets'][0]
    assert mtf['product']=='MTF' and mtf['quantity']<cnc['quantity'] and mtf['limit_price']==cnc['limit_price']
    assert mtf['quantity']*paise(mtf['limit_price'])+mtf['fee_reserve_paise']<=6000000
    assert mtf['fee_reserve_paise']>cnc['fee_reserve_paise'] and mtf['version']!=cnc['version']
    changed=deepcopy(mtf);changed['mtf_terms']['margin_bps']=5000
    assert ticket_version(changed)!=mtf['version']


@pytest.mark.parametrize('problem',['missing','unverified','wrong_user','stale','pledge','collateral','no_cash','ineligible','wrong_id','no_margin','no_interest'])
def test_mtf_missing_evidence_no_buy(problem):
    e=evidence()
    if problem=='missing':e=None
    elif problem=='unverified':e['verified']=False
    elif problem=='wrong_user':e['user']='aman'
    elif problem=='stale':e['observed_at']=(NOW-timedelta(seconds=6)).isoformat()
    elif problem=='pledge':e['pledge_verified']=False
    elif problem=='collateral':e['collateral_excluded']=False
    elif problem=='no_cash':e.pop('unpledged_cash_paise')
    elif problem=='ineligible':e['scrips']['B']['eligible']=False
    elif problem=='wrong_id':e['scrips']['B']['security_id']=99
    elif problem=='no_margin':e['scrips']['B'].pop('margin_bps')
    elif problem=='no_interest':e['scrips']['B'].pop('financing_reserve_bps')
    assert not prepare_tickets(**inputs(),product='MTF',mtf_evidence=e)['tickets']
    assert prepare_tickets(**inputs(),mtf_evidence=e)['tickets'][0]['product']=='CNC'


def test_sell_product_and_ownership_are_independent():
    x=inputs();x['plan'].update(holdings=[dict(symbol='B',sector='IT',quantity=20,action='SELL')],buy_candidates=[])
    x['verified_sellable']={'B':15}
    t=prepare_tickets(**x,product='MTF')['tickets'][0]
    assert t['product']=='CNC' and t['quantity']==15 and t['order_type']=='MARKET' and t['limit_price'] is None
    x['plan']['holdings'][0]['product']='MTF'
    assert not prepare_tickets(**x)['tickets']
    e=evidence();e.update(mtf_delivery_verified=True,verified_mtf_sellable={'B':5});e['scrips']['B']['eligible']=False
    t=prepare_tickets(**x,mtf_evidence=e)['tickets'][0]
    assert t['product']=='MTF' and t['quantity']==5 and t['order_type']=='MARKET'


def test_preference_changes_generation_and_persists_product(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'));a=AccountStore(root,'udit');b=AccountStore(root,'aman')
    j=TicketJournal(a);before=j.context()['settings_generation'];assert a.product()==b.product()=='CNC'
    a.set_product('MTF');assert j.context()['settings_generation']==before+1 and b.product()=='CNC'
    a.set_product('MTF');assert j.context()['settings_generation']==before+1
    a.configure(mode='Automatic');assert a.product()=='MTF'
    x=inputs();plan=x.pop('plan');x.pop('user');x.pop('mode');now=x.pop('now')
    v=j.prepare(plan,now=now,observed_at=now,settings_generation=j.context()['settings_generation'],mtf_evidence=evidence(),**x)
    assert v['product']=='MTF' and v['tickets'][0]['product']=='MTF'
    with a._connection() as db:assert db.execute('SELECT product FROM order_intents').fetchone()==('MTF',)
    a.set_product('CNC');assert not j.view(now)['actionable'];assert j.view(now)['tickets'][0]['state']=='EXPIRED'
    with pytest.raises(ValueError):a.set_product('FUTURES')
