"""Operator-only synthetic or reviewed recorded-input rehearsal CLI. No live credentials or transport."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import json
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from executor.jobs import rehearsal_root, rehearsal_tick, reviewed_sessions, recorded_provider
from executor.account_store import AccountStore
from executor.tickets import IST


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--init',action='store_true')
    p.add_argument('--calendar',type=Path)
    p.add_argument('--calendar-sha256')
    p.add_argument('--previous-calendar',type=Path)
    p.add_argument('--previous-calendar-sha256')
    p.add_argument('--udit',choices=('partial-sell','buy','no-signal'),default='partial-sell')
    p.add_argument('--aman',choices=('partial-sell','buy','no-signal'),default='no-signal')
    p.add_argument('--recorded',type=Path,help='Private reviewed normalized capture in rehearsal directory')
    p.add_argument('--recorded-sha256')
    p.add_argument('--fixture-automatic',action='store_true',help='Initialization only: set synthetic account preference')
    args=p.parse_args()
    if args.init:
        root=rehearsal_root(args.root,create=True)
        if args.fixture_automatic:
            for user in ('udit','aman'):AccountStore(root,user).set_mode('Automatic')
        print('Isolated verification root initialized; no live account changed');return
    if args.fixture_automatic:p.error('Synthetic mode selection only during initialization')
    root=rehearsal_root(args.root)
    clock=lambda:datetime.now(timezone.utc)
    now=clock().astimezone(IST)
    try:
        dates=reviewed_sessions(args.calendar,now.year,args.calendar_sha256)
        if args.previous_calendar:
            dates |= reviewed_sessions(args.previous_calendar,now.year-1,args.previous_calendar_sha256)
    except (OSError,ValueError,TypeError):
        # Cutoff/poll still run for previously recorded fixture orders.
        dates=frozenset()
    if bool(args.recorded)!=bool(args.recorded_sha256):p.error('Recorded capture and reviewed hash are both required')
    provider=recorded_provider(root,args.recorded,args.recorded_sha256,dates) if args.recorded else None
    result=rehearsal_tick(root,dates,clock=clock,scenarios={'udit':args.udit,'aman':args.aman},provider=provider)
    print(json.dumps({'at':now.isoformat(),'dry_run':True,'input_mode':'RECORDED' if provider else 'SYNTHETIC','delivery':'FAKE', 'accounts':[{'user':x['user'],'reason':x['reason'],'real_broker_calls':x['real_broker_calls'],'orders':len(x['orders'])} for x in result]},sort_keys=True))
    if any(x['reason']!='Verification only' for x in result):raise SystemExit(1)

if __name__=='__main__':main()
