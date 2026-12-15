"""Phase 09 evidence runner. Offline tests and read-only VM preflight, never release approval."""
import argparse
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from executor.jobs import reviewed_sessions
from executor.strategy import build_plan, previous_session
from executor.trinity_source import actual_snapshot, js_object, module_at, private, load_plan

# Each case requires every listed test family, including all parametrizations.
# Passing this map establishes offline evidence, not actual broker/VM acceptance.
CASES={
 'A01':['regression_phase03::test_route_selection_ignores_env_and_no_direct_aman','regression_phase03::test_no_fallback_and_peer_survives'],
 'A02':['rehearsal::test_a02_token_issued_funds_unknown','g_audit::test_g04_profile_verified_reads_independent_of_funds','tickets::test_t02_manual_protection_sell_independent_of_buy_cash'],
 'A03':['rehearsal::test_a03_failed_totp_then_recovery_once','g_audit::test_g11_single_adjacent_retry_no_ambiguous_replay','g_audit::test_g07_token_renewal_preserves_approved_ticket'],
 'A04':['operations::test_a04_status_local_and_account_isolated','ticket_journal::test_approval_api_private_and_no_broker_polling'],
 'A07':['tickets::test_a07_reject_unverified_execution_quote','g_audit::test_g01_receipt_freshness_and_skew','audit_corrections::test_r03_delay_after_claim_does_not_transmit'],
 'A08':['regression_phase03::test_a08_real_tick_fixtures','execution::test_a08_serialized_real_tick_fixtures','dhan::test_exact_instrument_resolution'],
 'B01':['execution::test_b01_t01_ack_and_concurrent_claim','portfolio::test_b01_ack_no_accounting_and_buy_reserve_released_after_sync'],
 'B02':['execution::test_b02_lost_response_and_restart','execution::test_t01_crash_after_claim_before_network'],
 'B03':['execution::test_b03_rejection_is_terminal','execution::test_claimed_row_survives_other_preview_and_future_day'],
 'C01':['portfolio::test_c01_c02_personal_lots_and_28_strategy_shares','portfolio::test_import_missing_purchase_close_and_duplicate_manifest'],
 'C02':['portfolio::test_c01_c02_personal_lots_and_28_strategy_shares'],
 'C03':['portfolio::test_c03_signed_movement_never_absolute'],
 'C05':['dhan::test_c05_empty_is_distinct_from_unreadable','portfolio::test_c05_missing_or_unsettled_delivery_not_sellable'],
 'C06':['execution::test_c06_concurrent_same_fill_persists_once','portfolio::test_c06_concurrent_same_allocation_and_equal_distinct_fills','portfolio::test_c06_commit_response_lost_and_restart_no_broker_replay','portfolio::test_locked_ledger_keeps_pending_and_reservation'],
 'D01':['operations::test_d01_changed_pairing_never_moves_pending_delivery'],
 'D02':['rehearsal::test_d02_http_health_not_authenticated_readiness','g_audit::test_g06_service_environment'],
 'D03':['rehearsal::test_no_catchup_pause_and_missing_calendar','execution::test_mode_change_after_claim_no_send'],
 'D04':['operations::test_d04_actual_runner_stale_not_http'],
 'D05':['operations::test_d05_definite_failure_retry_only_notification','operations::test_t04_real_cutoff_callback_notification_failure_and_retry','g_audit::test_g10_reprice_delivery_digest_and_stale_send'],
 'D06':['execution::test_b01_t01_ack_and_concurrent_claim','ticket_journal::test_t07_foreign_approval_and_mode_separate','rehearsal::test_dry_api_no_dhan_no_approval_no_setup'],
 'D07':['rehearsal::test_d07_occupied_port_no_restart','rehearsal::test_d02_http_health_not_authenticated_readiness'],
 'D08':['foundation::test_health','rehearsal::test_d02_http_health_not_authenticated_readiness'],
 'D09':['rehearsal::test_d09_encrypted_restore_preserves_keys_pending_and_mode','rehearsal::test_d09_existing_ledger_restored','rehearsal::test_d09_wrong_key_and_tamper_no_restore'],
 'T01':['ticket_journal::test_t01_double_approval_survives_restart','execution::test_b01_t01_ack_and_concurrent_claim','execution::test_t01_crash_after_claim_before_network'],
 'T02':['portfolio::test_t02_import_aman_existing_ledger_no_duplicate','strategy_parity::test_royal_gold_signal_parity','audit_corrections::test_r05_ledger_only_sale_detected_both_directions'],
 'T03':['ticket_journal::test_t01_t03_concurrent_batch_reserves_once','tickets::test_t03_actual_equity_and_two_buy_reservations','audit_corrections::test_r06_current_reprice_respects_manual_envelope','g_audit::test_g07_token_renewal_preserves_approved_ticket'],
 'T04':['execution::test_t04_partial_cutoff_late_fill_and_restart','portfolio::test_t04_partial_late_and_manual_completion_accounted','audit_corrections::test_r01_restart_between_cancel_claim_and_transport','audit_corrections::test_r02_slow_lookup_and_alert_cannot_block_cancel','audit_corrections::test_r04_definite_failed_alert_recovered_after_full_fill'],
 'T05':['execution::test_claimed_row_survives_other_preview_and_future_day','g_audit::test_g12_terminal_zero_buy_releases_immediately','strategy::test_today_sale_does_not_free_slot_until_new_eod'],
 'T06':['rehearsal::test_calendar_hash_year_and_ist_boundary','rehearsal::test_no_catchup_pause_and_missing_calendar','execution::test_restart_after_cutoff_and_next_morning_still_tracks'],
 'T07':['regression_phase03::test_t07_concurrent_separate_reads_renewal_and_egress','execution::test_account_expiry_does_not_block_peer_cutoff','execution::test_t07_foreign_evidence_and_peer_account','operations::test_a04_status_local_and_account_isolated'],
}


def results_from_xml(path):
    rows={}
    for test in ET.parse(path).iter('testcase'):
        module=test.attrib['classname'].split('.')[-1].removeprefix('test_')
        name=test.attrib['name'];family=module+'::'+name.split('[',1)[0]
        outcome='PASS' if not any(test.find(k) is not None for k in ('failure','error','skipped')) else 'NOT_PASS'
        rows.setdefault(family,[]).append(outcome)
    return rows


def case_evidence(rows):
    return {case:{'offline_pass':all(rows.get(f) and all(r=='PASS' for r in rows[f]) for f in families),
                  'test_instances':sum(len(rows.get(f,[])) for f in families),'families':families,
                  'release_accepted':False} for case,families in CASES.items()}


def read_only_schema(path,table,required):
    private(path)
    for suffix in ('-journal','-wal','-shm'):
        try:private(Path(str(path)+suffix))
        except FileNotFoundError:pass
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
        db.execute('PRAGMA query_only=ON')
        # table is a fixed internal constant, not user input.
        columns={r[1] for r in db.execute('PRAGMA table_info('+table+')')}
        if not required<=columns:raise ValueError('Unexpected SQLite schema')


def preflight(active_app,accounts,auth_dir,trade_day,calendars):
    """Verify installed source and private schemas using reviewed dates; no broker or auth writes."""
    app=Path(active_app).resolve(strict=True);accounts=Path(accounts).absolute();auth=Path(auth_dir).absolute()
    private(auth,True);private(accounts,True)
    if auth.resolve()==accounts.resolve():raise ValueError('Auth and accounts must be separate')
    days=set();hashes={}
    parents={Path(path).resolve().parent for path,_ in calendars}
    if len(parents)!=1:raise ValueError('Use the one reviewed installed calendar directory')
    calendar_dir=parents.pop()
    for path,digest in calendars:
        year=int(path.stem)
        if str(year) in hashes:raise ValueError('Duplicate calendar year')
        days.update(reviewed_sessions(path,year,digest));hashes[str(year)]=digest
    day=date.fromisoformat(trade_day)
    if day.isoformat()!=trade_day or trade_day not in days:raise ValueError('Reviewed trade session required')
    # No fallback to weekdays, even for December 2026.
    prior=previous_session(trade_day,lambda d:d.isoformat() in days)
    archive_path=app/'trinity_v2_signals'/(prior+'.json')
    status_path=app/'dashboard_update_status.js';status=js_object(status_path,'window.DASHBOARD_UPDATE_STATUS=')
    panel=js_object(app/'trinity_v2_panel_data.js','window.STRATEGY_G_PANEL_DATA=')
    archive=json.loads(archive_path.read_text(encoding='utf8'))
    read_only_schema(auth/'users.sqlite3','users',{'id','pw','chat'})
    ledger=module_at(app/'trinity_ledger.py','phase09_preflight_ledger')
    users={}
    old_calendar=os.environ.get('TRINITY_CALENDAR_DIR')
    try:
        os.environ['TRINITY_CALENDAR_DIR']=str(calendar_dir)
        for user in ('udit','aman'):
            snap=actual_snapshot(accounts,user,ledger.replay)
            expected=build_plan(snap,panel,status,archive,trade_day,lambda d:d.isoformat() in days)
            # Exercise the actual installed-source loader too; comparison with
            # reviewed dates prevents an unreviewed fallback calendar passing.
            if load_plan(app,accounts,user,trade_day)!=expected:
                raise ValueError('Installed loader differs from reviewed inputs')
            users[user]={'schema_and_actual_feed':'PASS'}
    finally:
        if old_calendar is None:os.environ.pop('TRINITY_CALENDAR_DIR',None)
        else:os.environ['TRINITY_CALENDAR_DIR']=old_calendar
    if status!=js_object(status_path,'window.DASHBOARD_UPDATE_STATUS='):
        raise ValueError('Dashboard changed during read-only preflight')
    return {'trade_date':trade_day,'signal_date':prior,'calendar_hashes':hashes,
            'archive_sha256':sha256(archive_path.read_bytes()).hexdigest(),
            'active_slot':str(app),'auth_schema':'PASS','accounts':users,
            'python':sys.version.split()[0],'python_3_11_18':sys.version_info[:3]==(3,11,18),
            'broker_verified':False,'release_accepted':False}


def git_blob(path):
    from hashlib import sha1
    data=path.read_bytes();return sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()


def offline(reference_root, ledger_source, *, expected_commit=None, fixture=False):
    # Run under a clean HOME and restricted environment, not the operator's live
    # credentials, proxy variables, actual portfolio or service configuration.
    root=Path(reference_root).resolve();ledger=Path(ledger_source).resolve()
    js=root/'trinity_v2_signal.js';js_test=root/'test_trinity_v2_signal.js'
    auth=ledger.with_name('trinity_auth.py')
    refs={'signal':git_blob(js),'signal_test':git_blob(js_test),'ledger':git_blob(ledger),'auth':git_blob(auth)}
    expected={'signal':'008c4372fd945a133d5eef6e7215ec9c190af2ac','signal_test':'5b1738e78b99c8ee5d5e082d9bb24ae5c4582886',
              'ledger':'221cd4cb1a02771f5e23e1436a7f5c8f048677e2' if fixture else '603c1989749217babcdb508c4411bc1cd0745d8d',
              'auth':'ec587bf7870dd76ec29ad777ed1a050b54727097' if fixture else 'f90f088eaf643464fd01ceaae9009318c30b2d6c'}
    if refs!=expected:raise ValueError('Reference source differs from reviewed baseline')
    commit=None
    if not fixture:
        if not expected_commit or not re.fullmatch('[a-f0-9]{40}',expected_commit):raise ValueError('Exact Git commit required')
        commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=APP,text=True).strip()
        if commit!=expected_commit or subprocess.check_output(['git','status','--porcelain','--untracked-files=normal'],cwd=APP,text=True).strip():
            raise ValueError('Use clean pinned disposable checkout')
    with tempfile.TemporaryDirectory(prefix='trinity-verify-') as td:
        temp=Path(td);home=temp/'home';home.mkdir(mode=0o700)
        env={'HOME':str(home),'PATH':os.environ['PATH'],'LANG':'C.UTF-8','TZ':'Asia/Kolkata',
             'TRINITY_LEDGER_SOURCE':str(ledger),'TRINITY_PARITY_SOURCE':str(js),'PYTHONDONTWRITEBYTECODE':'1',
             'PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1'}
        xml=temp/'results.xml'
        timers=sorted((APP/'deploy').glob('*.timer.example'))
        expressions=[(p.name,line.split('=',1)[1]) for p in timers for line in p.read_text().splitlines() if line.startswith('OnCalendar=')]
        if len(expressions)!=len(timers) or not expressions:raise ValueError('Timer expressions missing')
        commands=[('pytest',[sys.executable,'-m','pytest','-q','-p','no:cacheprovider',f'--junitxml={xml}']),
                  ('signal_js',['node',str(js_test)]),('ui_fixture',['node','scripts/ui_fixture_test.js']),
                  ('http_smoke',[sys.executable,'scripts/smoke.py']),
                  *[(f'timer_syntax:{name}',['systemd-analyze','calendar',expression]) for name,expression in expressions]]
        outcomes={}
        for label,cmd in commands:
            try:
                r=subprocess.run(cmd,cwd=APP,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=180)
                outcomes[label]=r.returncode
                # Never print subprocess output into the redacted report.
            except (OSError,subprocess.TimeoutExpired):outcomes[label]=None
        rows=results_from_xml(xml) if xml.exists() else {}
        cases=case_evidence(rows);count=sum(map(len,rows.values()));passed=sum(r=='PASS' for v in rows.values() for r in v)
    audits={name:all(v and all(x=='PASS' for x in v) for v in selected) and bool(selected)
            for name in [f'R{i:02}' for i in range(1,8)]+[f'G{i:02}' for i in range(1,13)]
            for selected in [[v for k,v in rows.items() if k.split('::',1)[1].startswith('test_'+name.lower()+'_')]]}
    # G02, etc. may have several tests; every present parameterization must pass.
    ok=count>0 and count==passed and all(v==0 for v in outcomes.values()) and all(x['offline_pass'] for x in cases.values()) and all(audits.values())
    return {'commit':commit,'reference_kind':'REVIEWED_EXCERPTS' if fixture else 'PINNED_FULL_SOURCE','reference_blobs':refs,
            'python':sys.version.split()[0],'python_3_11_18':sys.version_info[:3]==(3,11,18),
            'commands':outcomes,'tests':count,'passed':passed,'cases':cases,'audit_regressions':audits,
            'offline_pass':ok,'release_accepted':False,'real_broker_mutations':0}


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    off=sub.add_parser('offline');off.add_argument('--reference-root',type=Path,default=APP.parent);off.add_argument('--ledger-source',type=Path)
    off.add_argument('--expected-commit');off.add_argument('--fixture-references',action='store_true')
    pre=sub.add_parser('preflight');pre.add_argument('--active-app',type=Path,required=True);pre.add_argument('--accounts',type=Path,required=True);pre.add_argument('--auth-dir',type=Path,required=True);pre.add_argument('--trade-date',required=True)
    pre.add_argument('--calendar',type=Path,action='append',required=True);pre.add_argument('--calendar-sha256',action='append',required=True)
    a=p.parse_args()
    try:
        if a.command=='offline':
            report=offline(a.reference_root,a.ledger_source or a.reference_root/'trinity_ledger.py',expected_commit=a.expected_commit,fixture=a.fixture_references)
            ok=report['offline_pass']
        else:
            if len(a.calendar)!=len(a.calendar_sha256):raise ValueError('Calendar hashes required')
            report=preflight(a.active_app,a.accounts,a.auth_dir,a.trade_date,list(zip(a.calendar,a.calendar_sha256)))
            ok=report['python_3_11_18']
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,subprocess.SubprocessError,ET.ParseError):
        print(json.dumps({'check':'FAILED','reason':'Verified source, paths or evidence unavailable','release_accepted':False}));raise SystemExit(1)
    print(json.dumps(report,sort_keys=True,indent=2))
    if not ok:raise SystemExit(1)


if __name__=='__main__':main()
