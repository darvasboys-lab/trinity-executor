from copy import deepcopy
from datetime import date,timedelta
import json
import sqlite3
from pathlib import Path
import pytest
from executor.strategy import build_plan,risk_for,holding_signal,SignalUnavailable,STRATEGY
from executor.trinity_source import actual_snapshot


def session(d):
    return d.weekday()<5 and d.isoformat()!='2026-12-25'


DAYS=[(date(2026,12,14)+timedelta(days=i)).isoformat() for i in range(17) if session(date(2026,12,14)+timedelta(days=i))]


def holding(symbol='A',sector='Auto',bought=DAYS[0],quantity=10):
    return dict(symbol=symbol,sector=sector,bought=bought,quantity=quantity,basis=90000)


def fixture(rows=None,held=None,sold=None,index=2):
    dates=DAYS[:index+1];prior=dates[-1];trade=DAYS[index+1]
    rows=rows or [[100,95,90]]*len(dates)
    rank=[dict(symbol=s,sector=k,priority=p) for s,k,p in [('A','Auto',98),('B','auto',97),('C','Pharma',96),('D','Textile',95),('E','IT',94)]]
    marks={r['symbol']:([100,95,90] if r['symbol']!='A' else rows[-1]) for r in rank}
    panel=dict(version=1,verified=True,strategy=STRATEGY,date=prior,eligibilityAsOf=prior,sessions=dates,ranked=rank,
               prices={s:dict(fresh=True,close=v[0],ema20=v[1],ema30=v[2]) for s,v in marks.items()},
               history={'A':[[d,*v] for d,v in zip(dates,rows)]})
    archive=dict(date=prior,eligibilityAsOf=prior,ranked=deepcopy(rank),marks=deepcopy(marks))
    status=dict(target=prior,state='CURRENT',vault='VERIFIED')
    snap=dict(revision=8,cash=900000,funded=DAYS[0],positions=held if held is not None else [holding()],
              strategy=dict(sold=sold or [],riskBase=dict(offset=0,streak=0,trigger=None)))
    return snap,panel,status,archive,trade,session


def test_entry_uses_purchase_close_and_latches():
    args=fixture(rows=[[100,95,90],[108,100,95],[99,105,95]])
    result=build_plan(*args)
    assert result['holdings'][0]['action']=='HOLD'
    assert result['holdings'][0]['active_ema']==30
    assert result['holdings'][0]['purchase_close']==100
    assert result['holdings'][0]['activation_date']==DAYS[1]
    assert result['equity_at_signal_prices_paise']==900000+99000
    assert [x['symbol'] for x in result['buy_candidates']]==['C','D']


def test_strict_break_and_persistent_exit_after_recovery():
    result=build_plan(*fixture(rows=[[100,95,90],[94,95,90],[120,115,110]],held=[holding(quantity=3)]))
    assert result['holdings'][0]['action']=='SELL'
    assert result['holdings'][0]['break_date']==DAYS[1]
    assert result['holdings'][0]['quantity']==3
    assert result['vacancies']==2
    result=build_plan(*fixture(rows=[[100,95,90],[95,95,90],[99,99,90]]))
    assert result['holdings'][0]['action']=='HOLD'


def test_winner_extension_then_ema30_break():
    r=build_plan(*fixture(rows=[[100,95,90],[108,105,100],[99,105,100]]))['holdings'][0]
    assert r['action']=='SELL' and r['active_ema']==30 and r['break_date']==DAYS[2]


def test_today_sale_does_not_free_slot_until_new_eod():
    sale=dict(symbol='A',bought=DAYS[0],date=DAYS[3],netPnl=-1)
    args=fixture(held=[holding('C','Pharma'),holding('D','Textile')],sold=[sale])
    p=build_plan(*args)
    assert p['vacancies']==0 and p['buy_candidates']==[] and p['risk']['streak']==0


def test_prior_eod_sale_frees_slot_but_excludes_sold_stock():
    sale=dict(symbol='A',bought=DAYS[0],date=DAYS[2],netPnl=-1)
    p=build_plan(*fixture(held=[holding('C','Pharma'),holding('D','Textile')],sold=[sale]))
    assert p['vacancies']==1 and [x['symbol'] for x in p['buy_candidates']]==['B']


def test_five_losses_exact_ten_sessions_and_nonloss_reset():
    dates=[(date(2026,12,14)+timedelta(days=i)).isoformat() for i in range(25)]
    sold=[dict(date=dates[i],netPnl=-1) for i in range(5)]
    s=dict(sold=sold,riskBase=dict(offset=0,streak=0,trigger=None))
    assert risk_for(s,dates,dates[4])['remaining']==10
    assert risk_for(s,dates,dates[13])['denominator']==6
    assert risk_for(s,dates,dates[14])['denominator']==3
    sold[3]['netPnl']=0
    assert risk_for(s,dates,dates[4])['streak']==1
    assert risk_for(s,dates,dates[4])['denominator']==3


@pytest.mark.parametrize('flag',['retained','preview','prelaunch','refreshIssue'])
def test_unverified_feed(flag):
    args=fixture();args[1][flag]=True;args[1]['adjustedSymbols']=args[1]['quarantinedSymbols']=['INDPRUD']
    with pytest.raises(SignalUnavailable):build_plan(*args)


@pytest.mark.parametrize('mutation',['date','vault','rank','mark','gap','non_session'])
def test_wrong_snapshot_rejected(mutation):
    args=list(fixture())
    if mutation=='date':args[1]['date']=DAYS[0]
    elif mutation=='vault':args[2]['vault']='PENDING'
    elif mutation=='rank':args[3]['ranked'].reverse()
    elif mutation=='mark':args[3]['marks']['A'][0]=999
    elif mutation=='gap':args[1]['sessions'].pop(1)
    else:args[4]='2026-12-19'
    with pytest.raises(SignalUnavailable):build_plan(*args)


def test_missing_holding_history_waits_not_guesses():
    args=fixture();args[1]['history']['A'].pop(1)
    assert build_plan(*args)['holdings'][0]['action']=='WAIT'


def test_only_actual_cash_and_funding_used():
    args=fixture(held=[]);args[0]['cash']=0;args[0]['funded']=None
    args[0]['model_equity']=100000000
    empty=build_plan(*args)
    assert [x['symbol'] for x in empty['buy_candidates']]==['A','C','D']
    assert empty['funded'] is False and empty['cash_paise']==0 and empty['equity_at_signal_prices_paise']==0
    args[0]['cash']=10000;args[0]['funded']=DAYS[0]
    assert build_plan(*args)['equity_at_signal_prices_paise']==10000
    assert [x['symbol'] for x in build_plan(*args)['buy_candidates']]==['A','C','D']


def test_read_only_ledger_and_user_separation(tmp_path):
    root=tmp_path/'accounts';root.mkdir(mode=0o700)
    for user in ('udit','aman'):
        folder=root/user;folder.mkdir(mode=0o700);db=folder/'portfolio.sqlite3'
        with sqlite3.connect(db) as c:
            c.execute('CREATE TABLE events(seq INTEGER PRIMARY KEY, body TEXT)')
            c.execute('INSERT INTO events VALUES(1,?)',(json.dumps({'user':user}),))
        db.chmod(0o600)
    path=root/'udit'/'portfolio.sqlite3';before=path.read_bytes()
    assert actual_snapshot(root,'udit',lambda rows:rows)==[{'user':'udit'}]
    assert actual_snapshot(root,'aman',lambda rows:rows)==[{'user':'aman'}]
    assert path.read_bytes()==before
    path.unlink()
    with pytest.raises(FileNotFoundError):actual_snapshot(root,'udit',lambda rows:rows)
    assert not path.exists()
    with pytest.raises(SignalUnavailable):actual_snapshot(root,'../aman',lambda rows:rows)


def test_today_purchase_is_not_given_a_guessed_entry():
    args=fixture(held=[holding(bought=DAYS[3])])
    p=build_plan(*args)
    assert p['holdings'][0]['action']=='WAIT'
    assert p['vacancies']==2


def test_missing_risk_history_does_not_guess_sizing():
    args=fixture(sold=[dict(symbol='Z',bought=DAYS[0],date=DAYS[1],netPnl=None)])
    p=build_plan(*args)
    assert p['risk']['known'] is False and [x['symbol'] for x in p['buy_candidates']]==['C','D']
    assert all(x['allocation_denominator'] is None for x in p['buy_candidates'])
    assert p['holdings'][0]['action']=='HOLD'


def test_active_release_reader_is_read_only(tmp_path):
    from executor.trinity_source import load_plan
    args=fixture();snap,panel,status,archive,trade,_=args
    app=tmp_path/'release';app.mkdir();(app/'trinity_v2_signals').mkdir()
    (app/'trinity_sessions.py').write_text('def session_day(d): return d.weekday()<5 and d.isoformat()!="2026-12-25"\n')
    (app/'trinity_ledger.py').write_text('def replay(events): return events[0]\n')
    (app/'trinity_v2_panel_data.js').write_text('window.STRATEGY_G_PANEL_DATA='+json.dumps(panel)+';')
    (app/'dashboard_update_status.js').write_text('window.DASHBOARD_UPDATE_STATUS='+json.dumps(status)+';')
    (app/'trinity_v2_signals'/(panel['date']+'.json')).write_text(json.dumps(archive))
    accounts=tmp_path/'accounts';accounts.mkdir(mode=0o700);(accounts/'udit').mkdir(mode=0o700)
    db=accounts/'udit'/'portfolio.sqlite3'
    with sqlite3.connect(db) as c:
        c.execute('CREATE TABLE events(seq INTEGER PRIMARY KEY, body TEXT)')
        c.execute('INSERT INTO events VALUES(1,?)',(json.dumps(snap),))
    db.chmod(0o600)
    before={p.relative_to(tmp_path):p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    result=load_plan(app,accounts,'udit',trade)
    assert result==build_plan(*args)
    after={p.relative_to(tmp_path):p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    assert before==after


def test_verified_feed_accepts_unrelated_adjusted_symbol():
    args=fixture()
    original=build_plan(*args)
    args[1]['adjustedSymbols']=args[1]['quarantinedSymbols']=['INDPRUD']
    plan=build_plan(*args)
    assert plan['adjustedSymbols']==['INDPRUD']
    assert {k:v for k,v in plan.items() if k!='adjustedSymbols'}=={k:v for k,v in original.items() if k!='adjustedSymbols'}


@pytest.mark.parametrize('field,value',[('verified',False),('vault','PENDING'),('state','BUILDING')])
def test_adjusted_advisory_does_not_bypass_verification(field,value):
    args=fixture();args[1]['adjustedSymbols']=args[1]['quarantinedSymbols']=['INDPRUD']
    (args[1] if field=='verified' else args[2])[field]=value
    with pytest.raises(SignalUnavailable):build_plan(*args)


def test_adjusted_holding_waits_without_blocking_unrelated_candidates():
    args=fixture(rows=[[100,95,90],[94,95,90],[120,115,110]])
    assert build_plan(*args)['holdings'][0]['action']=='SELL'
    # Quarantine applies to unranked symbols only; the held A still has a sealed mark.
    args[1]['ranked']=[r for r in args[1]['ranked'] if r['symbol']!='A']
    args[3]['ranked']=[r for r in args[3]['ranked'] if r['symbol']!='A']
    args[1]['adjustedSymbols']=args[1]['quarantinedSymbols']=['A','INDPRUD']
    p=build_plan(*args)
    assert p['holdings'][0]['action']=='WAIT'
    assert 'Adjusted-price revision' in p['holdings'][0]['reason']
    assert [x['symbol'] for x in p['buy_candidates']]==['C','D']


@pytest.mark.parametrize('value',[True,'INDPRUD',[None]])
def test_malformed_adjusted_advisory_rejected(value):
    args=fixture();args[1]['adjustedSymbols']=value
    with pytest.raises(SignalUnavailable):build_plan(*args)


LEGACY_DAY='2026-12-11'
LEGACY_SOURCE='checksum-verified point-in-time vault'


def legacy_fixture(rows=None, entry=None):
    args=fixture(rows=rows or [[100,95,90],[107.5,100,96],[104,105,99]],held=[holding(bought=LEGACY_DAY)])
    args[1]['legacyPurchaseHistory']={'date':LEGACY_DAY,'source':LEGACY_SOURCE,
                                    'marks':{'A':entry if entry is not None else [100,95,None]}}
    return args


@pytest.mark.parametrize('rows,action,ema,break_index',[
    ([[100,95,90],[107.49,100,96],[104,103,99]],'HOLD',20,None),
    ([[100,95,90],[107.5,100,96],[104,105,99]],'HOLD',30,None),
    ([[100,95,90],[94,95,90],[120,110,100]],'SELL',20,1),
    ([[100,95,90],[107.5,100,96],[98,105,99]],'SELL',30,2),
    ([[107.5,100,95],[106,100,96],[108,105,99]],'HOLD',30,None),
])
def test_legacy_purchase_day_signals(rows,action,ema,break_index):
    args=legacy_fixture(rows)
    before=deepcopy(args[1])
    h=build_plan(*args)['holdings'][0]
    assert (h['action'],h['active_ema'])==(action,ema)
    assert h['purchase_close']==100
    assert h.get('break_date')==(DAYS[break_index] if break_index is not None else None)
    if ema==30:
        assert h['activation_date']==DAYS[0 if rows[0][0]>=107.5 else 1]
    assert args[1]==before


@pytest.mark.parametrize('mutation',['missing','wrong_date','wrong_source','missing_mark','bad_marks','short','zero_close','bad_ema20','bad_ema30','boolean','null_after_entry','other_purchase'])
def test_legacy_invalid_history_waits(mutation):
    args=legacy_fixture();panel=args[1];legacy=panel['legacyPurchaseHistory']
    if mutation=='missing':panel.pop('legacyPurchaseHistory')
    elif mutation=='wrong_date':legacy['date']='2026-12-10'
    elif mutation=='wrong_source':legacy['source']='unverified'
    elif mutation=='missing_mark':legacy['marks']={}
    elif mutation=='bad_marks':legacy['marks']=[]
    elif mutation=='short':legacy['marks']['A']=[100,95]
    elif mutation=='zero_close':legacy['marks']['A']=[0,95,None]
    elif mutation=='bad_ema20':legacy['marks']['A']=[100,None,None]
    elif mutation=='bad_ema30':legacy['marks']['A']=[100,95,0]
    elif mutation=='boolean':legacy['marks']['A']=[True,95,None]
    elif mutation=='null_after_entry':panel['history']['A'][1][3]=None
    else:args[0]['positions'][0]['bought']='2026-12-10'
    assert build_plan(*args)['holdings'][0]['action']=='WAIT'


def test_legacy_purchase_day_can_trigger_ema20_sell():
    h=build_plan(*legacy_fixture(entry=[94,95,None]))['holdings'][0]
    assert (h['action'],h['active_ema'],h['break_date'])==('SELL',20,LEGACY_DAY)


def test_nonlegacy_purchase_cannot_use_missing_ema30():
    args=fixture();args[1]['history']['A'][0][3]=None
    assert build_plan(*args)['holdings'][0]['action']=='WAIT'


@pytest.mark.parametrize('adjusted,quarantined',[
    (['INDPRUD'],[]),([],['INDPRUD']),(['INDPRUD'],['OTHER']),
    (['INDPRUD'],['INDPRUD','OTHER']),(['A'],['A']),
    ([],True),([],['']),([],[None]),([],'INDPRUD'),
])
def test_quarantine_fail_closed(adjusted,quarantined):
    args=fixture()
    args[1].update(adjustedSymbols=adjusted,quarantinedSymbols=quarantined)
    with pytest.raises(SignalUnavailable):build_plan(*args)


def test_quarantine_missing_field_rejected_if_adjusted():
    args=fixture();args[1]['adjustedSymbols']=['INDPRUD']
    with pytest.raises(SignalUnavailable):build_plan(*args)


@pytest.mark.parametrize('side',[1,3])
def test_adjusted_symbol_in_either_ranking_rejected(side):
    args=fixture()
    args[1].update(adjustedSymbols=['A'],quarantinedSymbols=['A'])
    other=3 if side==1 else 1
    args[other]['ranked']=[r for r in args[other]['ranked'] if r['symbol']!='A']
    with pytest.raises(SignalUnavailable,match='Adjusted symbol present in ranking'):build_plan(*args)


def test_defense_in_depth_excludes_adjusted_buy(monkeypatch):
    from executor import strategy
    args=fixture(held=[])
    original=strategy.verify_feed(*args[1:])
    monkeypatch.setattr(strategy,'verify_feed',lambda *_:original)
    args[1].update(adjustedSymbols=['A'],quarantinedSymbols=['A'])
    assert [r['symbol'] for r in build_plan(*args)['buy_candidates']]==['B','C','D']
