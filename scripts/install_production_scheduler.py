"""One-time migration of an EXISTING private Executor VM to the full scheduler.

No account is armed or approved. Run as the existing service user, not root;
sudo is used only for systemd unit installation. Existing WebUI and encrypted
backup configuration are preserved. Requires operator-reviewed calendar, seed
master and broker timestamp convention. Default is review-only (--apply opts in).
"""
import argparse
import hashlib
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.stage_live_units import render_units
from executor.account_store import AccountStore
from executor.execution import ExecutionJournal,OPEN
from executor.instruments import publish_master_digest
from executor.jobs import reviewed_sessions


JOBS=('prepare','execute','cutoff','reconcile','maintenance')


def run(*args):
    subprocess.run(args,check=True)


def output(*args):
    return subprocess.check_output(args,text=True).strip()


def backup_units(units, *, unit_dir=Path('/etc/systemd/system')):
    """Copy existing units into a root-only directory, retaining metadata."""
    allowed={f'trinity-executor-{job}.{kind}' for job in JOBS for kind in ('service','timer')}
    if not units or not set(units).issubset(allowed):
        raise ValueError('Unexpected unit in scheduler backup')
    originals=[]
    for name in units:
        old=unit_dir/name
        if old.is_symlink():raise ValueError('Refusing to replace symlinked unit: '+name)
        if old.exists():
            if not old.is_file():raise ValueError('Not a regular unit file: '+name)
            originals.append(old)
    saved=Path(output('sudo','mktemp','-d','/var/backups/trinity-executor-scheduler.XXXXXXXX'))
    for old in originals:
        run('sudo','cp','--preserve=mode,ownership,timestamps','--',str(old),str(saved/old.name))
    return saved


def main():
    home=Path.home()/'Trinity'
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=home/'executor')
    p.add_argument('--private-env',type=Path,required=True)
    p.add_argument('--calendar',type=Path,action='append',required=True)
    p.add_argument('--calendar-sha256',action='append',required=True)
    p.add_argument('--master-sha256',required=True)
    p.add_argument('--trade-timezone',choices=('Asia/Kolkata','UTC'),required=True)
    p.add_argument('--release',required=True,help='Exact CI-reviewed installed Git commit')
    p.add_argument('--apply',action='store_true')
    a=p.parse_args()
    if os.getuid()==0:p.error('Run as the existing non-root Executor service user')
    root=a.root.absolute();app=root/'app';user=pwd.getpwuid(os.getuid()).pw_name
    if output('git','-C',str(app),'rev-parse','HEAD')!=a.release or output('git','-C',str(app),'status','--porcelain'):
        p.error('Exact clean reviewed checkout required')
    if not a.private_env.is_file() or len(a.calendar)!=len(a.calendar_sha256):
        p.error('Existing environment and reviewed calendar hashes required')
    calendars=list(zip(a.calendar,a.calendar_sha256))
    for path,digest in calendars:reviewed_sessions(path,int(path.stem),digest)
    for unit in ('trinity-executor.service','trinity-executor-backup.service','trinity-executor-backup.timer'):
        if output('systemctl','show',unit,'-p','LoadState','--value')!='loaded':
            p.error('Existing WebUI and backup units required: '+unit)
    if output('systemctl','show','trinity-executor.service','-p','User','--value')!=user:
        p.error('Run as the actual WebUI service user')
    for alias in ('udit','aman'):
        store=AccountStore(root,alias)
        if store.selected_live_release() is not None or any(r['state'] in OPEN for r in ExecutionJournal(store).orders()):
            p.error('Both accounts must be in TEST with no tracked open orders for scheduler migration')
    units=render_units(root=root,active_app=home/'v2/current/app',accounts=home/'v2/accounts',
        auth_dir=home/'v2/auth',private_env=a.private_env,calendars=calendars,
        master_hash=a.master_sha256,trade_timezone=a.trade_timezone,user=user,send_private=True,
        jobs=JOBS,managed_master=True,scheduled_test_noop=True)
    # Verify independently reviewed seed without publishing during review-only.
    from executor.instruments import parse_master
    master=root/'data'/'scrip_master.csv'
    raw=master.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=a.master_sha256 or len(parse_master(raw.decode('utf-8-sig')))<100:
        p.error('Reviewed master invalid')
    with tempfile.TemporaryDirectory(prefix='scheduler-stage-',dir=root) as stage:
        paths=[]
        for name,body in units.items():
            path=Path(stage)/name;path.write_text(body);path.chmod(0o600);paths.append(str(path))
        run(*(['sudo'] if a.apply else []),'systemd-analyze','verify',*paths)
        print('Verified five job pairs; existing backup pair retained.',flush=True)
        if not a.apply:
            print('Review only; no systemd changes. Use --apply after verifying inputs.')
            return
        # Avoid changing units during a scheduled job. Do not run the jobs by hand.
        for job in JOBS:
            if output('systemctl','show',f'trinity-executor-{job}.service','-p','ActiveState','--value') not in ('inactive','failed',''):
                p.error('Scheduled job active; use a non-trading maintenance window')
        # Back up protected units as root; never expose existing contents or
        # change their permissions just to make an unprivileged backup work.
        saved=backup_units(units)
        publish_master_digest(master,a.master_sha256)
        # No release authorization environment or approval marker is created.
        for path in paths:
            name=Path(path).name
            mode='600' if name.endswith('.service') else '644'
            run('sudo','install','-o','root','-g','root','-m',mode,path,'/etc/systemd/system/'+name)
        run('sudo','systemctl','daemon-reload')
        timers=[f'trinity-executor-{job}.timer' for job in (*JOBS,'backup')]
        run('sudo','systemctl','enable','--now',*timers)
        run('systemctl','list-timers','--all','--no-pager',*timers)
        print('Scheduler installed; TEST selections preserved. LIVE authorization not changed.')
        print('Unit backup:',saved)


if __name__=='__main__':main()
