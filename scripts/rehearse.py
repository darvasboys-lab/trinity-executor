"""Isolated fake-broker rehearsal. Optional authorized outgoing-only Telegram; no Dhan credentials."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import json
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from executor.jobs import rehearsal_root, rehearsal_tick, reviewed_sessions, recorded_provider, Operations
from executor.account_store import AccountStore
from executor.tickets import IST


def bind_delivery_mode(root, private, *, initialize=False):
    """Persist the rehearsal delivery channel; fake receipts cannot be promoted."""
    mode='PRIVATE' if private else 'FAKE'
    for user in ('udit','aman'):
        store=AccountStore(root,user);Operations(store)
        with store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT state FROM job_runs WHERE user=? AND key='dry:delivery-mode'",(user,)).fetchone()
            if row is None:
                # Old rehearsal roots were fake-only. Private delivery requires
                # explicit initialization of a fresh separate rehearsal root.
                if private and not initialize:raise ValueError('Initialize a new private delivery rehearsal')
                db.execute("INSERT INTO job_runs(user,key,kind,body,state,updated) VALUES(?,'dry:delivery-mode','verification','{}',?,?)",(user,mode,datetime.now(timezone.utc).isoformat()))
            elif row[0]!=mode:raise ValueError('Rehearsal delivery mode cannot change')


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
    p.add_argument('--replay-at',help='ISO offset-aware historical clock; fake delivery only')
    p.add_argument('--send-private',action='store_true',help='Explicit staging-only paired Telegram delivery')
    p.add_argument('--auth-dir',type=Path,help='Existing private auth directory, read only')
    p.add_argument('--fixture-automatic',action='store_true',help='Initialization only: set synthetic account preference')
    args=p.parse_args()
    if args.send_private and (args.replay_at or (not args.init and args.auth_dir is None)):
        p.error('Private delivery requires real scheduled clock and auth directory')
    if args.replay_at and (args.init or not args.recorded):p.error('Historical clock requires recorded replay only')
    if args.init:
        root=rehearsal_root(args.root,create=True)
        bind_delivery_mode(root,args.send_private,initialize=True)
        if args.fixture_automatic:
            for user in ('udit','aman'):AccountStore(root,user).set_mode('Automatic')
        print('Isolated verification root initialized; no live account changed');return
    if args.fixture_automatic:p.error('Synthetic mode selection only during initialization')
    root=rehearsal_root(args.root)
    bind_delivery_mode(root,args.send_private)
    clock=lambda:datetime.now(timezone.utc)
    if args.replay_at:
        from executor.tickets import aware
        at=datetime.fromisoformat(args.replay_at)
        if not aware(at):p.error('Historical clock requires explicit offset')
        clock=lambda:at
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
    callbacks={}
    if args.send_private:
        import os
        from executor.jobs import pairing,TelegramSender
        callbacks=dict(resolve=lambda user:pairing(args.auth_dir,user),send=TelegramSender(os.environ.get('TRINITY_TELEGRAM_TOKEN','')))
    result=rehearsal_tick(root,dates,clock=clock,scenarios={'udit':args.udit,'aman':args.aman},provider=provider,**callbacks)
    print(json.dumps({'at':now.isoformat(),'dry_run':True,'input_mode':'RECORDED' if provider else 'SYNTHETIC','delivery':'PRIVATE_REQUESTED' if args.send_private else 'FAKE', 'accounts':[{'user':x['user'],'reason':x['reason'],'real_broker_calls':x['real_broker_calls'],'orders':len(x['orders']),'delivery_counts':x.get('delivery_counts',{})} for x in result]},sort_keys=True))
    if any(x['reason']!='Verification only' for x in result):raise SystemExit(1)

if __name__=='__main__':main()
