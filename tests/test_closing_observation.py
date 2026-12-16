"""Read-only closing cash evidence and truthful Telegram fallback."""
from datetime import datetime,timedelta
from types import SimpleNamespace
import json
import pytest
from executor import jobs
from executor.account_store import AccountStore
from executor.dhan import DhanError
from executor.paths import initialize
from executor.tickets import IST,TicketJournal

NOW=datetime(2026,12,16,15,30,tzinfo=IST)

@pytest.fixture
def setup(tmp_path):
    root=tmp_path/'executor';initialize(root,('udit','aman'))
    store=AccountStore(root,'udit');TicketJournal(store)
    snap=dict(revision=1,cash=0,positions=[],transactions=[])
    p=SimpleNamespace(store=store,user='udit',ledger=SimpleNamespace(snapshot=lambda:snap),
                      eligibility=lambda **kw:dict(eligible_strategy_cash_paise=kw['strategy_cash']))
    return p,jobs.Operations(store),snap

def prepare_evidence(p,cap=97946,budget=80000,*,generation=None):
    generation=TicketJournal(p.store).context()['settings_generation'] if generation is None else generation
    with p.store._connection() as db:
        db.execute('INSERT INTO daily_plans VALUES (?,?,?,?,?,?)',
                   ('udit','2026-12-16',jobs.stamp(NOW-timedelta(minutes=20)),generation,1,
                    json.dumps(dict(broker_cash_cap_paise=cap,eligible_buy_cash_paise=budget))))

@pytest.mark.parametrize('cap',[0,97946,123456])
def test_fresh_cash_and_local_ledger(setup,cap):
    p,ops,snap=setup;calls=[]
    snap['positions']=[dict(symbol='ABC',quantity=3)]
    def factory(store):
        assert store is p.store
        calls.append('funds')
        return SimpleNamespace(funds=lambda:dict(cnc_cash_cap_paise=cap,available_trading_balance='99999'))
    obs=jobs.capture_closing_observation(p,clock=lambda:NOW,reader_factory=factory)
    assert calls==['funds'] and obs['cash_status']=='fresh'
    assert obs['funds']==dict(eligible_broker_cash_paise=cap,eligible_strategy_cash_paise=0)
    assert obs['holdings']==[dict(symbol='ABC',quantity=3)]
    assert obs['cash_observed_at']==jobs.stamp(NOW)
    assert ops.closing_observation(NOW+timedelta(minutes=3))['cash_status']=='last_verified'
    assert ops.view(NOW)['observation'] is None  # no change to execution/UI evidence
    plan=dict(user='udit',trade_date='2026-12-16',product='CNC',eligible_buy_cash_paise=80000,orders=[])
    card,caption=jobs._closing_card(plan,NOW,True,obs)
    assert jobs.Operations._money(cap) in caption
    assert 'Verified at' in str(card['sections'])
    assert 'Prepared Eligible Budget' in str(card['sections'])
    messages=[]
    assert ops.closing_message(plan,NOW,resolve=lambda u:'101',send=lambda c,t:messages.append(t),dry_run=True)
    assert 'Verified CNC Cash: '+jobs.Operations._money(cap) in messages[0]
    assert 'ABC × 3' in messages[0]

def test_failed_read_uses_prepared_cap_not_budget(setup):
    p,ops,_=setup;prepare_evidence(p)
    def failed(store):raise DhanError('broker_unavailable')
    obs=jobs.capture_closing_observation(p,clock=lambda:NOW,reader_factory=failed)
    assert obs['cash_status']=='last_verified' and obs['funds']['eligible_broker_cash_paise']==97946
    assert obs['cash_observed_at']==jobs.stamp(NOW-timedelta(minutes=20))
    assert 'Last verified' in jobs._closing_cash_note(obs)

def test_failed_read_prefers_last_fresh_closing_cap(setup):
    p,ops,_=setup;prepare_evidence(p)
    jobs.capture_closing_observation(p,clock=lambda:NOW,reader_factory=lambda s:SimpleNamespace(funds=lambda:dict(cnc_cash_cap_paise=12345)))
    def failed(store):raise DhanError('broker_unavailable')
    obs=jobs.capture_closing_observation(p,clock=lambda:NOW+timedelta(minutes=1),reader_factory=failed)
    assert obs['cash_status']=='last_verified' and obs['funds']['eligible_broker_cash_paise']==12345
    assert obs['cash_observed_at']==jobs.stamp(NOW)

@pytest.mark.parametrize('code',['account_identity_mismatch','broker_unavailable'])
def test_no_fallback_from_foreign_or_changed_generation(setup,code):
    p,ops,_=setup
    prepare_evidence(p,generation=0)
    if code!='account_identity_mismatch':
        with p.store._connection() as db:db.execute('UPDATE preferences SET settings_generation=1 WHERE id=1')
    def failed(store):raise DhanError(code)
    obs=jobs.capture_closing_observation(p,clock=lambda:NOW,reader_factory=failed)
    assert obs['cash_status']=='unavailable' and obs['funds']['eligible_broker_cash_paise'] is None

def test_missing_cash_never_assumes_generic_balance_or_zero(setup):
    p,ops,_=setup
    obs=jobs.capture_closing_observation(p,clock=lambda:NOW,reader_factory=lambda s:SimpleNamespace(funds=lambda:dict(cnc_cash_cap_paise=None,available_trading_balance='9999')))
    assert obs['cash_status']=='unavailable' and obs['funds']['eligible_broker_cash_paise'] is None
    assert 'not assumed to be zero' in jobs._closing_cash_note(obs)

def test_generation_changes_during_fetch_fail_closed(setup):
    p,ops,_=setup
    def funds():
        with p.store._connection() as db:db.execute('UPDATE preferences SET settings_generation=settings_generation+1 WHERE id=1')
        return dict(cnc_cash_cap_paise=100)
    assert jobs.capture_closing_observation(p,clock=lambda:NOW,reader_factory=lambda s:SimpleNamespace(funds=funds))=={}
    assert ops.closing_observation(NOW)=={}

def test_ledger_failure_does_not_erase_verified_broker_cash(setup):
    p,ops,_=setup
    def broken():raise ValueError('ledger unavailable')
    p.ledger.snapshot=broken
    obs=jobs.capture_closing_observation(p,clock=lambda:NOW,reader_factory=lambda s:SimpleNamespace(funds=lambda:dict(cnc_cash_cap_paise=97946)))
    assert obs['cash_status']=='fresh'
    assert obs['funds']==dict(eligible_broker_cash_paise=97946,eligible_strategy_cash_paise=None)
    assert obs['holdings'] is None
    assert obs['ledger_reason']=='ledger_observation_unavailable'

def test_old_ledger_snapshot_is_not_current(setup):
    p,ops,_=setup
    jobs.capture_closing_observation(p,clock=lambda:NOW,reader_factory=lambda s:SimpleNamespace(funds=lambda:dict(cnc_cash_cap_paise=97946)))
    old=ops.closing_observation(NOW+timedelta(minutes=3))
    assert old['cash_status']=='last_verified'
    assert old['holdings'] is None and old['funds']['eligible_strategy_cash_paise'] is None
