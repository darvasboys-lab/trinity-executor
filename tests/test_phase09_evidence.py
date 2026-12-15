"""Evidence accounting and operator staging preflight; no production I/O."""
from pathlib import Path
import hashlib
import json
import sqlite3
import sys
import xml.etree.ElementTree as ET

import pytest
from scripts import verify_phase09 as verifier
from scripts import rehearse
from executor.jobs import rehearsal_root
from test_strategy import fixture, DAYS


def test_all_30_cases_require_every_test_family_and_parameter(tmp_path):
    root=ET.Element('testsuite')
    for family in set(f for values in verifier.CASES.values() for f in values):
        module,name=family.split('::');ET.SubElement(root,'testcase',classname='tests.test_'+module,name=name+'[0]')
    path=tmp_path/'junit.xml';ET.ElementTree(root).write(path)
    results=verifier.results_from_xml(path);evidence=verifier.case_evidence(results)
    assert len(evidence)==30 and all(r['offline_pass'] and not r['release_accepted'] for r in evidence.values())
    module,name=verifier.CASES['T04'][0].split('::')
    case=ET.SubElement(root,'testcase',classname='tests.test_'+module,name=name+'[1]');ET.SubElement(case,'skipped')
    ET.ElementTree(root).write(path)
    assert not verifier.case_evidence(verifier.results_from_xml(path))['T04']['offline_pass']
    results.pop(verifier.CASES['T07'][0]);assert not verifier.case_evidence(results)['T07']['offline_pass']


@pytest.fixture
def preflight_files(tmp_path):
    snap,panel,status,archive,trade,_=fixture(held=[])
    app=tmp_path/'app';app.mkdir();(app/'trinity_v2_signals').mkdir()
    (app/'trinity_ledger.py').write_text('def replay(events): return events[0]\n')
    (app/'trinity_sessions.py').write_text('import json, os\nfrom pathlib import Path\ndef session_day(d): return d.isoformat() in json.loads((Path(os.environ["TRINITY_CALENDAR_DIR"])/f"{d.year}.json").read_text())\n')
    (app/'trinity_v2_panel_data.js').write_text('window.STRATEGY_G_PANEL_DATA='+json.dumps(panel)+';')
    (app/'dashboard_update_status.js').write_text('window.DASHBOARD_UPDATE_STATUS='+json.dumps(status)+';')
    archive_path=app/'trinity_v2_signals'/(panel['date']+'.json');archive_path.write_text(json.dumps(archive))
    auth=tmp_path/'auth';auth.mkdir(mode=0o700);db=auth/'users.sqlite3'
    with sqlite3.connect(db) as c:
        c.execute('CREATE TABLE users(id TEXT,pw BLOB,chat TEXT)');c.execute('INSERT INTO users VALUES(?,?,?)',('udit','PRIVATE-SECRET','123456789'))
    db.chmod(0o600)
    accounts=tmp_path/'accounts';accounts.mkdir(mode=0o700)
    for user in ('udit','aman'):
        folder=accounts/user;folder.mkdir(mode=0o700);p=folder/'portfolio.sqlite3'
        with sqlite3.connect(p) as c:
            c.execute('CREATE TABLE events(seq INTEGER PRIMARY KEY,body TEXT)');c.execute('INSERT INTO events VALUES(1,?)',(json.dumps(snap),))
        p.chmod(0o600)
    calendar=tmp_path/'2026.json';calendar.write_text(json.dumps(DAYS));digest=hashlib.sha256(calendar.read_bytes()).hexdigest()
    return app,accounts,auth,trade,[(calendar,digest)]


def test_read_only_preflight_paths_and_schema(preflight_files):
    app,accounts,auth,trade,calendars=preflight_files
    paths=[p for d in (app,accounts,auth) for p in d.rglob('*') if p.is_file()];before={p:p.read_bytes() for p in paths}
    report=verifier.preflight(*preflight_files)
    assert report['auth_schema']=='PASS' and set(report['accounts'])=={'udit','aman'}
    assert report['release_accepted'] is False and report['broker_verified'] is False
    assert 'PRIVATE-SECRET' not in json.dumps(report) and '123456789' not in json.dumps(report)
    assert before=={p:p.read_bytes() for p in paths}


@pytest.mark.parametrize('problem',['hash','schema','archive','missing_ledger','installed_calendar'])
def test_preflight_refuses_missing_or_unverified_inputs(preflight_files,problem):
    app,accounts,auth,trade,calendars=preflight_files
    if problem=='hash':calendars=[(calendars[0][0],'0'*64)]
    elif problem=='schema':
        with sqlite3.connect(auth/'users.sqlite3') as db:db.execute('ALTER TABLE users RENAME COLUMN chat TO wrong')
    elif problem=='archive':next((app/'trinity_v2_signals').glob('*.json')).unlink()
    elif problem=='installed_calendar':(app/'trinity_sessions.py').write_text('def session_day(d): return False\n')
    else:(accounts/'aman'/'portfolio.sqlite3').unlink()
    with pytest.raises((OSError,ValueError)):verifier.preflight(app,accounts,auth,trade,calendars)


def test_delivery_mode_never_promotes_fake_receipts(tmp_path):
    root=rehearsal_root(tmp_path/'rehearsal'/'executor',create=True)
    rehearse.bind_delivery_mode(root,False,initialize=True);rehearse.bind_delivery_mode(root,False)
    with pytest.raises(ValueError):rehearse.bind_delivery_mode(root,True)
    (tmp_path/'another').mkdir(mode=0o700)
    other=rehearsal_root(tmp_path/'another'/'rehearsal'/'executor',create=True)
    with pytest.raises(ValueError):rehearse.bind_delivery_mode(other,True)
    rehearse.bind_delivery_mode(other,True,initialize=True);rehearse.bind_delivery_mode(other,True)
    with pytest.raises(ValueError):rehearse.bind_delivery_mode(other,False)


def test_replay_clock_pins_capture_and_forbids_real_delivery(monkeypatch,tmp_path,capsys):
    root=tmp_path/'rehearsal'/'executor';seen=[]
    monkeypatch.setattr(rehearse,'rehearsal_root',lambda p:p)
    monkeypatch.setattr(rehearse,'bind_delivery_mode',lambda *a,**k:None)
    monkeypatch.setattr(rehearse,'reviewed_sessions',lambda *a:{'2026-12-14','2026-12-15'})
    monkeypatch.setattr(rehearse,'recorded_provider',lambda *a:object())
    def tick(*a,**k):
        seen.append(k['clock']().isoformat());assert 'send' not in k
        return [dict(user=u,reason='Verification only',real_broker_calls=0,orders=[]) for u in ('udit','aman')]
    monkeypatch.setattr(rehearse,'rehearsal_tick',tick)
    args=['rehearse','--root',str(root),'--recorded',str(tmp_path/'capture.local.json'),'--recorded-sha256','a'*64,'--replay-at','2026-12-15T15:20:00+05:30']
    monkeypatch.setattr(sys,'argv',args+['--send-private','--auth-dir',str(tmp_path/'auth')])
    with pytest.raises(SystemExit):rehearse.main()
    monkeypatch.setattr(sys,'argv',args);rehearse.main()
    assert seen==['2026-12-15T15:20:00+05:30'] and json.loads(capsys.readouterr().out)['delivery']=='FAKE'


def test_private_rehearsal_cli_uses_only_paired_callback(monkeypatch,tmp_path,capsys):
    from datetime import datetime
    from executor import jobs
    from executor.account_store import AccountStore
    from executor.tickets import IST
    import httpx
    import socket
    root=tmp_path/'rehearsal'/'executor'
    monkeypatch.setattr(sys,'argv',['rehearse','--root',str(root),'--init','--send-private','--fixture-automatic'])
    rehearse.main();capsys.readouterr()
    assert AccountStore(root,'udit').settings()['mode']=='Automatic'
    now=datetime(2026,12,15,15,10,tzinfo=IST)
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    monkeypatch.setattr(rehearse,'datetime',Clock)
    days=tmp_path/'2026.json';days.write_text(json.dumps(['2026-12-14','2026-12-15']))
    digest=hashlib.sha256(days.read_bytes()).hexdigest()
    sent=[]
    monkeypatch.setattr(jobs,'pairing',lambda p,u:'101' if u=='udit' else '202')
    monkeypatch.setattr(jobs,'TelegramSender',lambda token:lambda chat,text:sent.append((chat,text)))
    def deny(*a,**k):raise AssertionError('Unexpected real network')
    monkeypatch.setattr(socket.socket,'connect',deny);monkeypatch.setattr(httpx.Client,'request',deny)
    args=['rehearse','--root',str(root),'--calendar',str(days),'--calendar-sha256',digest,'--send-private','--auth-dir',str(tmp_path/'auth')]
    monkeypatch.setattr(sys,'argv',args);rehearse.main();rehearse.main()
    lines=capsys.readouterr().out.splitlines();report=json.loads(lines[-1])
    assert report['delivery']=='PRIVATE_REQUESTED' and len(sent)==2
    assert all('TEST MODE' in text for _,text in sent)
    assert all(x['delivery_counts']=={'SENT':1} and x['real_broker_calls']==0 for x in report['accounts'])
    assert not list(root.rglob('portfolio.sqlite3'))
