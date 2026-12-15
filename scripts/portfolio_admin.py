"""Reviewed private operator import, fee correction and proxy credential setup.
No broker order mutations. Never pass secrets on the command line or in Git.
"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from executor.account_store import AccountStore, _check_file
from executor.dhan import credentials, account_route, routed
from executor.instruments import parse_master, resolve
from executor.jobs import reviewed_sessions, Operations
from executor.portfolio import PortfolioJournal
from executor.trinity_source import module_at, private


def reviewed_file(path,digest):
    path=Path(path);_check_file(path)
    raw=path.read_bytes()
    if sha256(raw).hexdigest()!=digest:raise ValueError('Reviewed file hash mismatch')
    return raw


def existing_ledger(active_app,accounts,user):
    app=Path(active_app).resolve(strict=True);base=Path(accounts).absolute()
    private(base,True);private(base/user,True);private(base/user/'portfolio.sqlite3')
    # Use the installed ledger interface, not raw SQL or a copied accounting engine.
    auth=module_at(app/'trinity_auth.py','trinity_auth')
    # UserLedger imports the existing auth module inside its methods. Bind this
    # exact reviewed installed module for the operator process only.
    sys.modules['trinity_auth']=auth
    return module_at(app/'trinity_ledger.py','executor_operator_ledger').UserLedger(user,base=base)


def apply_manifest(store,ledger,manifest,*,master=None,sessions=()):
    cfg=credentials(store);account_route(store).check_identity(cfg)
    if manifest.get('verified') is not True or manifest.get('user')!=store.db.parent.name or manifest.get('client_id')!=cfg['client_id']:
        raise ValueError('Reviewed account-bound evidence required')
    journal=PortfolioJournal(store,ledger)
    action=manifest['action']
    if action=='import':
        if master is None:raise ValueError('Reviewed instrument master required')
        trades=manifest['trades'];personal=manifest.get('personal_lots',[])
        instruments={row['symbol']:resolve(master,row['symbol']) for row in [*trades,*personal]}
        digest=journal.import_verified(trades,client_id=cfg['client_id'],broker_total=manifest['broker_total'],
                    instruments=instruments,is_session=lambda day:day.isoformat() in sessions,
                    personal_lots=personal,verified_empty=manifest.get('verified_empty') is True)
        return {'manifest':digest,**journal.sync_pending()}
    if action=='final-fees':
        rows=manifest['fees']
        if not isinstance(rows,list) or not rows or len({r['ref'] for r in rows})!=len(rows):raise ValueError('Distinct contract-note allocations required')
        for row in rows:
            if row.get('verified') is not True or not isinstance(row.get('contract_note_reference'),str) or not row['contract_note_reference'].strip():raise ValueError('Verified final fee evidence required')
            from executor.tickets import amount
            amount(row['fees'])
        with store._connection() as db:
            allocated={ref:kind for ref,kind in db.execute('SELECT trade_ref,kind FROM owned_lots WHERE user=?',(journal.user,))}
            confirmed={ref for (ref,) in db.execute('SELECT trade_ref FROM fills WHERE user=?',(journal.user,))}
        for row in rows:
            ref=row['ref']
            if ref not in confirmed and allocated.get(ref) not in ('IMPORT','MANUAL','ORDER'):
                raise ValueError('Unknown verified execution reference')
        raw={r['ref']:{'fees':r['fees'],'final':True} for r in rows if r['ref'] not in allocated}
        if raw and manifest.get('trade_timezone') not in ('Asia/Kolkata','UTC'):
            raise ValueError('Verified trade timestamp timezone required')
        for row in rows:
            if row['ref'] in allocated:journal.correct_fees(row['ref'],row['fees'])
        return journal.sync_confirmed(raw,trade_timezone=manifest['trade_timezone']) if raw else journal.sync_pending()
    raise ValueError('Unknown accounting action')


def configure_proxy(store,secret):
    with store.credential_lock():
        cfg=credentials(store)
        if set(secret)!= {'proxy_username','proxy_password'}:raise ValueError('Proxy credential fields required')
        cfg.update(secret)
        routed(store,cfg,None)  # validate private route and encrypted auth fields
        store.save_credentials(json.dumps(cfg).encode())


def phase10_status(root,user):
    """Read-only readiness; never create a database, key, marker or broker call."""
    import sqlite3
    from contextlib import closing
    from cryptography.fernet import Fernet
    from executor.execution import phase10_authorization,route_fingerprint
    root=Path(root).absolute();directory=root/'users'/user
    out=dict(user=user,credentials_present=False,route_configured=False,import_confirmed=False,
             live_enabled=False,authorization_evidence='ABSENT',readiness='REVIEW_REQUIRED')
    try:
        if root.name!='executor' or user not in ('udit','aman'):raise ValueError('Invalid account')
        for path in (root,root/'users',directory):private(path,True)
        class Reader:
            db=directory/'executor.sqlite3';key=directory/'credentials.key'
            def load_credentials(self):return decrypted
        _check_file(Reader.db)
        for suffix in ('-journal','-wal','-shm'):
            try:_check_file(Path(str(Reader.db)+suffix))
            except FileNotFoundError:pass
        with closing(sqlite3.connect(Reader.db.as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
            db.execute('PRAGMA query_only=ON')
            row=db.execute('SELECT ciphertext FROM secrets WHERE id=1').fetchone()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owned_lots'").fetchone():
                out['import_confirmed']=bool(db.execute("SELECT 1 FROM owned_lots WHERE user=? AND kind='IMPORT_MANIFEST' AND synced=1",(user,)).fetchone())
            decrypted=None
            if row:
                _check_file(Reader.key);decrypted=Fernet(Reader.key.read_bytes()).decrypt(row[0])
            store=Reader();cfg=credentials(store)
            out['credentials_present']=bool(cfg.get('access_token') or (cfg.get('pin') and cfg.get('totp_secret')))
            if out['credentials_present']:
                route_fingerprint(store);out['route_configured']=True
            gate=phase10_authorization(store);out['live_enabled']=gate['enabled'];out['authorization_evidence']=gate['authorization_evidence']
    except Exception:pass
    out['readiness']='LOCKED' if not out['live_enabled'] else 'REVIEW_REQUIRED'
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('import','final-fees','proxy-auth','resolve-delivery','phase10-status'))
    p.add_argument('--root',required=True,type=Path);p.add_argument('--user',required=True,choices=('udit','aman'))
    p.add_argument('--input',type=Path);p.add_argument('--sha256')
    p.add_argument('--active-app',type=Path);p.add_argument('--accounts',type=Path)
    p.add_argument('--master',type=Path);p.add_argument('--master-sha256')
    p.add_argument('--calendar',type=Path,action='append',default=[]);p.add_argument('--calendar-sha256',action='append',default=[])
    p.add_argument('--apply',action='store_true',help='Explicit operator authorization for local account writes')
    a=p.parse_args()
    if a.action=='phase10-status':
        if a.apply or a.input or a.sha256:p.error('Status is read-only; no application or input required')
        print(json.dumps(phase10_status(a.root,a.user),sort_keys=True));return
    if a.input is None or not a.sha256:p.error('Reviewed input and hash required')
    if not a.apply or (a.root/'DRY_RUN').exists() or a.root.parent.name=='rehearsal':p.error('Explicit application to a reviewed non-rehearsal runtime required')
    try:
        m=json.loads(reviewed_file(a.input,a.sha256));store=AccountStore(a.root,a.user)
        if a.action=='proxy-auth':configure_proxy(store,m);result={'configured':True}
        elif a.action=='resolve-delivery':
            if m.get('user')!=a.user or m.get('verified') is not True:raise ValueError('Reviewed private delivery evidence required')
            Operations(store).resolve_delivery(m['key'],datetime.now(timezone.utc),delivered=m['delivered']);result={'resolved':True}
        else:
            if m.get('action')!=a.action:raise ValueError('Manifest action mismatch')
            master=None;sessions=set()
            if a.action=='import':
                master=parse_master(reviewed_file(a.master,a.master_sha256).decode('utf-8-sig'))
                if len(a.calendar)!=len(a.calendar_sha256) or not a.calendar:raise ValueError('Reviewed calendars required')
                for path,digest in zip(a.calendar,a.calendar_sha256):sessions.update(reviewed_sessions(path,int(path.stem),digest))
            result=apply_manifest(store,existing_ledger(a.active_app,a.accounts,a.user),m,master=master,sessions=sessions)
        # Deliberately no raw manifest, client ID, secret, path or order reference in stdout.
        print(json.dumps({'user':a.user,'action':a.action,'ok':not bool(result.get('pending') or result.get('pending_evidence')),'pending_count':len(result.get('pending',[]))+len(result.get('pending_evidence',[]))}))
        if result.get('pending') or result.get('pending_evidence'):raise SystemExit(1)
    except Exception:p.exit(1,'Reviewed evidence or private account operation unavailable. No broker orders sent.\n')

if __name__=='__main__':main()
