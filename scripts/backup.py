"""Encrypted SQLite snapshot/restore tool. Restore only into empty isolation.

For cross-database consistency the operator must quiesce all writers before
snapshotting. No production restore or automatic resumption is implemented.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import sqlite3
import sys
from contextlib import closing
from hashlib import sha256
import tempfile
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from executor.account_store import _check_file
from executor.paths import private_directory

AAD=b'Trinity executor isolated backup v1'


def key_bytes(path,root):
    path=Path(path).absolute();_check_file(path)
    if path.resolve().is_relative_to(Path(root).resolve()):raise ValueError('Recovery key must be separate')
    data=path.read_bytes()
    if len(data)!=32:raise ValueError('Expected separate 32-byte key')
    return data


def sqlite_bytes(path):
    _check_file(path)
    for suffix in ('-wal','-shm','-journal'):
        try:_check_file(Path(str(path)+suffix))
        except FileNotFoundError:pass
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as source, closing(sqlite3.connect(':memory:')) as dst:
        source.backup(dst)
        if dst.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError('SQLite integrity failure')
        return dst.serialize()


def files_for(root, accounts):
    private_directory(root)
    paths={}
    for user in ('udit','aman'):
        folder=root/'users'/user;private_directory(folder)
        for name in ('executor.sqlite3','credentials.key','route.local.json'):
            path=folder/name
            if name=='route.local.json' and not path.exists():continue
            _check_file(path);paths[f'executor/users/{user}/{name}']=path
        if accounts is not None:
            private_directory(accounts);private_directory(accounts/user)
            path=accounts/user/'portfolio.sqlite3';_check_file(path);paths[f'accounts/{user}/portfolio.sqlite3']=path
    marker=root/'DRY_RUN'
    if marker.exists():_check_file(marker);paths['executor/DRY_RUN']=marker
    return paths


def backup(root, dest, key, *, accounts=None, quiesced=False, online=False):
    if quiesced is not True and online is not True:raise ValueError('Quiesce all writers first')
    if quiesced and online:raise ValueError('Choose explicit snapshot consistency')
    root=Path(root).absolute();dest=Path(dest).absolute();key=key_bytes(key,root)
    accounts=Path(accounts).absolute() if accounts else None
    if accounts and root.resolve()==accounts.resolve():raise ValueError('Separate ledger required')
    if dest.resolve().is_relative_to(root.resolve()) or accounts and dest.resolve().is_relative_to(accounts.resolve()):raise ValueError('Backup destination must be separate')
    private_directory(dest.parent)
    records={}
    for name,path in files_for(root,accounts).items():
        raw=sqlite_bytes(path) if name.endswith('.sqlite3') else path.read_bytes()
        records[name]={'sha256':sha256(raw).hexdigest(),'body':base64.b64encode(raw).decode()}
    data=json.dumps({'version':1,'files':records,'consistency':'PER_DATABASE_ONLINE' if online else 'OPERATOR_QUIESCED'},sort_keys=True).encode();nonce=os.urandom(12)
    encrypted=nonce+AESGCM(key).encrypt(nonce,data,AAD)
    # No overwrite; publish a complete encrypted file atomically.
    fd,name=tempfile.mkstemp(dir=dest.parent)
    try:
        with os.fdopen(fd,'wb') as f:f.write(encrypted);f.flush();os.fsync(f.fileno())
        os.link(name,dest)
    finally:os.unlink(name)
    return sha256(encrypted).hexdigest()


def restore(source, dest, key):
    source=Path(source).absolute();dest=Path(dest).absolute();_check_file(source)
    if dest.exists() or dest.is_symlink() or dest.name!='restored-isolation':raise ValueError('Use a new restored-isolation directory')
    private_directory(dest.parent);secret=key_bytes(key,dest)
    raw=source.read_bytes();manifest=json.loads(AESGCM(secret).decrypt(raw[:12],raw[12:],AAD))
    if manifest.get('version')!=1:raise ValueError('Unsupported backup version')
    allowed={'executor/DRY_RUN'}|{f'executor/users/{u}/{n}' for u in ('udit','aman') for n in ('executor.sqlite3','credentials.key','route.local.json')}|{f'accounts/{u}/portfolio.sqlite3' for u in ('udit','aman')}
    required={f'executor/users/{u}/{n}' for u in ('udit','aman') for n in ('executor.sqlite3','credentials.key')}
    records=manifest['files']
    if not required<=records.keys() or not records.keys()<=allowed:raise ValueError('Invalid archive paths')
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        stage=Path(work)/'restored-isolation';stage.mkdir(mode=0o700)
        for name,record in records.items():
            data=base64.b64decode(record['body'],validate=True)
            if sha256(data).hexdigest()!=record['sha256']:raise ValueError('Backup hash mismatch')
            path=stage/name
            parent=stage
            for part in Path(name).parts[:-1]:
                parent=parent/part;private_directory(parent)
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(fd,'wb') as f:f.write(data)
            if name.endswith('.sqlite3'):sqlite_bytes(path)
        # Always leave a restore notice. No service configuration or activation.
        (stage/'RESTORE_NOT_ACTIVE').write_text('Snapshot consistency: '+str(manifest.get('consistency','LEGACY'))+'\nVerify schema, identities, keys, modes and pending orders against broker evidence before any activation.\n')
        (stage/'RESTORE_NOT_ACTIVE').chmod(0o600)
        os.rename(stage,dest)
    return len(records)


def daily_backup(root, dest_dir, key, *, accounts=None):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    dest=Path(dest_dir).absolute()/('trinity-'+datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%Y-%m-%d_%H%M%S')+'.enc')
    return backup(root,dest,key,accounts=accounts,online=True)


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    b=sub.add_parser('backup');b.add_argument('--root',required=True);b.add_argument('--accounts');b.add_argument('--dest',required=True);b.add_argument('--key',required=True);b.add_argument('--quiesced',action='store_true')
    d=sub.add_parser('daily');d.add_argument('--root',required=True);d.add_argument('--accounts');d.add_argument('--dest-dir',required=True);d.add_argument('--key',required=True)
    r=sub.add_parser('restore');r.add_argument('--source',required=True);r.add_argument('--dest',required=True);r.add_argument('--key',required=True)
    a=p.parse_args()
    if a.action=='backup':print('Encrypted snapshot SHA-256:',backup(a.root,a.dest,a.key,accounts=a.accounts,quiesced=a.quiesced))
    elif a.action=='daily':print('Per-database online encrypted snapshot SHA-256:',daily_backup(a.root,a.dest_dir,a.key,accounts=a.accounts))
    else:print('Restored files into isolation:',restore(a.source,a.dest,a.key))

if __name__=='__main__':main()
