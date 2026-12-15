"""Read the active Trinity release and actual per-user ledger without modifying them."""
import argparse
from contextlib import closing
from datetime import datetime, timezone, timedelta
from types import ModuleType
import json
import os
from pathlib import Path
import sqlite3
import stat

from .strategy import build_plan, previous_session, SignalUnavailable

USERS=('udit','aman')


def module_at(path, name):
    # Execute trusted installed source without creating __pycache__ in the
    # active release or importing another checkout's ledger implementation.
    module=ModuleType(name)
    module.__file__=str(path)
    exec(compile(path.read_bytes(),str(path),'exec'),module.__dict__)
    return module


def private(path, directory=False):
    st=path.lstat()
    kind=stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or (not directory and st.st_nlink!=1):
        raise SignalUnavailable('Actual portfolio path is not private')


def actual_snapshot(accounts, user, replay):
    if user not in USERS:
        raise SignalUnavailable('Unknown Trinity account')
    accounts=Path(accounts).expanduser().absolute()
    path=accounts/user/'portfolio.sqlite3'
    private(accounts,True);private(path.parent,True);private(path)
    for suffix in ('-journal','-wal','-shm'):
        try:
            private(Path(str(path)+suffix))
        except FileNotFoundError:
            pass
    # Same event replay as UserLedger.snapshot(); never create a missing DB,
    # change permissions, execute a write statement, or record a mark here.
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=10)) as conn:
        conn.execute('PRAGMA query_only=ON')
        events=[json.loads(r[0]) for r in conn.execute('SELECT body FROM events ORDER BY seq')]
    return replay(events)


def js_object(path, prefix):
    text=path.read_text(encoding='utf8').strip()
    if not text.startswith(prefix) or not text.endswith(';'):
        raise SignalUnavailable('Unexpected verified feed format')
    result=json.loads(text[len(prefix):-1])
    if not isinstance(result,dict):
        raise SignalUnavailable('Unexpected verified feed format')
    return result


def load_plan(active_app, accounts, user, trade_day):
    # Operator-controlled paths only; no browser-supplied paths or identities.
    app=Path(active_app).expanduser().resolve(strict=True)
    calendar=module_at(app/'trinity_sessions.py','executor_existing_calendar')
    ledger=module_at(app/'trinity_ledger.py','executor_existing_ledger')
    prior=previous_session(trade_day,calendar.session_day)
    status_path=app/'dashboard_update_status.js'
    prefix='window.DASHBOARD_UPDATE_STATUS='
    status=js_object(status_path,prefix)
    panel=js_object(app/'trinity_v2_panel_data.js','window.STRATEGY_G_PANEL_DATA=')
    archive=json.loads((app/'trinity_v2_signals'/(prior+'.json')).read_text(encoding='utf8'))
    snapshot=actual_snapshot(accounts,user,ledger.replay)
    if status!=js_object(status_path,prefix):
        raise SignalUnavailable('Dashboard refreshing; use completed session')
    return build_plan(snapshot,panel,status,archive,trade_day,calendar.session_day)


def main():
    root=Path.home()/'Trinity'/'v2'
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user',required=True,choices=USERS)
    parser.add_argument('--trade-date',default=datetime.now(timezone(timedelta(hours=5,minutes=30))).date().isoformat())
    parser.add_argument('--active-app',type=Path,default=root/'current'/'app')
    parser.add_argument('--accounts',type=Path,default=root/'accounts')
    parser.add_argument('--calendar',type=Path,default=root/'calendar')
    args=parser.parse_args()
    os.environ['TRINITY_CALENDAR_DIR']=str(args.calendar)
    try:
        plan=load_plan(args.active_app,args.accounts,args.user,args.trade_date)
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error):
        # No path, credentials, or raw account events printed on failures.
        parser.exit(1,'Verified feed or actual portfolio unavailable; check local source and calendar.\n')
    print(json.dumps(plan,indent=2,allow_nan=False))


if __name__=='__main__':
    main()
