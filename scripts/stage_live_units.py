"""Render reviewed Executor-only systemd units into a NEW private directory.

No sudo, service enable/start, broker request or credential read. The operator
must verify broker trade timestamps, calendar and master hashes independently.
"""
import argparse
import hashlib
import os
from pathlib import Path
import pwd
import re

JOBS=('execute','cutoff','reconcile')
TEMPLATES=Path(__file__).resolve().parents[1]/'deploy'


def safe_path(path):
    value=str(Path(path).absolute())
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+',value) or '..' in Path(value).parts:
        raise ValueError('Use simple absolute systemd-safe paths')
    return value


def check_hash(path, expected):
    if not re.fullmatch(r'[a-f0-9]{64}',expected) or hashlib.sha256(Path(path).read_bytes()).hexdigest()!=expected:
        raise ValueError('Reviewed file checksum mismatch: '+Path(path).name)


def render_units(*, root, active_app, accounts, auth_dir, private_env, calendars, master_hash,
                 trade_timezone, user, send_private=False, jobs=JOBS, managed_master=False, scheduled_test_noop=False):
    if trade_timezone not in ('Asia/Kolkata','UTC'):
        raise ValueError('Independently verified trade timestamp timezone required')
    if not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_-]*',user):
        raise ValueError('Invalid service user')
    root=Path(root).absolute()
    if root.name!='executor' or not calendars:
        raise ValueError('Executor runtime and reviewed calendar required')
    check_hash(root/'data'/'scrip_master.csv',master_hash)
    args=[]
    for path,digest in calendars:
        check_hash(path,digest)
        args+=['--calendar',safe_path(path),'--calendar-sha256',digest]
    values={'@USER@':user,'@APP@':safe_path(root/'app'),'@VENV@':safe_path(root/'.venv'),
            '@RUNTIME_ROOT@':safe_path(root),'@ACTIVE_APP@':safe_path(active_app),
            '@ACCOUNTS_DIR@':safe_path(accounts),'@AUTH_DIR@':safe_path(auth_dir),'@PRIVATE_ENV@':safe_path(private_env),
            '$TRINITY_REVIEWED_CALENDAR_ARGS':' '.join(args),'$TRINITY_TRADE_TIMEZONE':trade_timezone,
            '$TRINITY_MASTER_SHA256':master_hash,'$TRINITY_NOTIFICATION_ARGS':'--send-private' if send_private else ''}
    units={}
    if not jobs or not set(jobs).issubset({'prepare','execute','cutoff','reconcile','maintenance'}):raise ValueError('Unknown scheduler job')
    for job in jobs:
        for kind in ('service','timer'):
            name=f'trinity-executor-{job}.{kind}'
            content=(TEMPLATES/(name+'.example')).read_text()
            for token,value in values.items():content=content.replace(token,value)
            if kind=='service':
                if managed_master:
                    content=content.replace('--master-sha256 '+master_hash,'--managed-master')
                    if job=='maintenance':content=content.replace('ExecStart=','ExecStart=',1).replace(' --root ',' --managed-master --root ',1)
                if scheduled_test_noop and job in ('execute','cutoff'):
                    content=content.replace(' --root ',' --scheduled-test-noop --root ',1)
            active_lines='\n'.join(line for line in content.splitlines() if not line.lstrip().startswith(('#',';')))
            if re.search(r'@[A-Z_]+@|\$TRINITY_[A-Z_]+',active_lines):raise ValueError('Unresolved systemd template')
            units[name]=content
    return units


def main():
    home=Path.home()/'Trinity';parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=home/'executor')
    parser.add_argument('--active-app',type=Path,default=home/'v2/current/app')
    parser.add_argument('--accounts',type=Path,default=home/'v2/accounts')
    parser.add_argument('--auth-dir',type=Path,default=home/'v2/auth')
    parser.add_argument('--private-env',type=Path,required=True)
    parser.add_argument('--calendar',type=Path,action='append',required=True)
    parser.add_argument('--calendar-sha256',action='append',required=True)
    parser.add_argument('--master-sha256',required=True)
    parser.add_argument('--trade-timezone',choices=('Asia/Kolkata','UTC'),required=True)
    parser.add_argument('--send-private',action='store_true')
    parser.add_argument('--out',type=Path,required=True)
    a=parser.parse_args()
    if len(a.calendar)!=len(a.calendar_sha256):parser.error('One reviewed checksum per calendar')
    if not a.private_env.is_file():parser.error('Existing private environment file required')
    units=render_units(root=a.root,active_app=a.active_app,accounts=a.accounts,auth_dir=a.auth_dir,
        private_env=a.private_env,calendars=list(zip(a.calendar,a.calendar_sha256)),master_hash=a.master_sha256,
        trade_timezone=a.trade_timezone,user=pwd.getpwuid(os.getuid()).pw_name,send_private=a.send_private)
    a.out.mkdir(mode=0o700,parents=False,exist_ok=False)
    for name,content in units.items():
        path=a.out/name;path.write_text(content);path.chmod(0o600)
    print('Staged six reviewed Executor unit files; no installation or activation:',a.out)

if __name__=='__main__':main()
