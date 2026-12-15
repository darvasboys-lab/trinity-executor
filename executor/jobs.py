"""Phase 03 maintenance commands; scheduling/install deferred until deployment."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .account_store import AccountStore
from .dhan import refresh_token,DhanError
from .instruments import refresh_master


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job',choices=('refresh-tokens','refresh-master'))
    parser.add_argument('--root',type=Path,default=Path.home()/'Trinity'/'executor')
    args=parser.parse_args()
    if args.job=='refresh-master':
        from .paths import private_directory
        private_directory(args.root)
        private_directory(args.root/'data')
        count=refresh_master(args.root/'data'/'scrip_master.csv')
        print(f'Instrument master updated: {count} symbols')
        return
    def refresh(user):
        try:
            store=AccountStore(args.root,user)
            if not store.has_credentials():
                print(f'{user}: not configured')
                return True
            refresh_token(store)
            print(f'{user}: token refreshed and connection verified')
            return True
        except DhanError as exc:
            print(f'{user}: {exc.code}' + (f' ({exc.broker_code})' if exc.broker_code else ''))
        except Exception:
            print(f'{user}: private settings or token maintenance failed')
        return False
    # Same maintenance job, two bounded independent account tasks.
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(refresh,('udit','aman')))
    if not all(results):
        raise SystemExit(1)

# Phase 08: local operational observations and private delivery records in the
# existing per-account journal. The scheduler will call these in Phase 09.
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from hashlib import sha256

from .account_store import _check_file
from .paths import private_directory
from .tickets import IST, aware


def pairing(auth_dir, user):
    """Read the existing registered private pairing, never a browser chat ID."""
    if user not in ('udit', 'aman'):
        raise ValueError('Unknown account')
    path = Path(auth_dir).absolute() / 'users.sqlite3'
    private_directory(path.parent)
    _check_file(path)
    for suffix in ('-journal', '-wal', '-shm'):
        try:
            _check_file(Path(str(path)+suffix))
        except FileNotFoundError:
            pass
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=3)) as db:
        db.execute('PRAGMA query_only=ON')
        row = db.execute('SELECT chat FROM users WHERE id=? AND pw IS NOT NULL', (user,)).fetchone()
    chat = row[0] if row else None
    return chat if isinstance(chat,str) and re.fullmatch(r'[1-9][0-9]{0,19}',chat) else None


def stamp(now):
    if not aware(now):
        raise ValueError('Explicit timezone required')
    return now.astimezone(IST).isoformat(timespec='microseconds')


class DeliveryRejected(Exception):
    """A definite non-delivery: retry only the notification."""


class DeliveryUnknown(Exception):
    """The message may have been delivered; do not blindly replay."""


class TelegramSender:
    """Outgoing-only fixed Telegram API; no commands or destination fallback."""
    def __init__(self, token, transport=None):
        if not isinstance(token,str) or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+',token):
            raise ValueError('Invalid private bot configuration')
        self._token = token
        self._transport = transport

    def __call__(self, chat, text):
        import httpx
        if not isinstance(chat,str) or not re.fullmatch(r'[1-9][0-9]{0,19}',chat):
            raise DeliveryRejected('Private pairing required')
        try:
            with httpx.Client(timeout=3,trust_env=False,follow_redirects=False,transport=self._transport) as client:
                response=client.post('https://api.telegram.org/bot'+self._token+'/sendMessage',json={'chat_id':chat,'text':text,'link_preview_options':{'is_disabled':True}})
            data=response.json()
            if response.status_code in (400,401,403,429) and data.get('ok') is False:
                raise DeliveryRejected('Telegram rejected delivery')
            if response.status_code!=200 or data.get('ok') is not True or str(data['result']['chat']['id'])!=chat or data['result']['chat']['type']!='private':
                raise DeliveryUnknown('Telegram delivery unconfirmed')
        except DeliveryRejected:
            raise
        except Exception:
            raise DeliveryUnknown('Telegram delivery unconfirmed') from None


class Operations:
    """Small per-account job/delivery records, no runner or broker mutation."""
    def __init__(self, store):
        self.store=store; self.user=store.db.parent.name
        if self.user not in ('udit','aman'):
            raise ValueError('Unknown account')
        with store._connection() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS job_runs (
                user TEXT NOT NULL, key TEXT NOT NULL, kind TEXT NOT NULL,
                body TEXT NOT NULL, state TEXT NOT NULL, updated TEXT NOT NULL,
                target TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(user,key))''')

    def heartbeat(self, now, next_due, *, job, outcome):
        """Only the actual runner calls this; HTTP reads never refresh it."""
        if job not in ('prepare','execute','cutoff','reconcile','maintenance','verification') or outcome not in ('RUNNING','OK','FAILED'):
            raise ValueError('Invalid runner observation')
        if not aware(next_due) or next_due<=now:
            raise ValueError('Expected next check required')
        self._record('heartbeat','heartbeat',dict(job=job,outcome=outcome,next_due=stamp(next_due)),outcome,now)

    def _record(self,key,kind,body,state,now):
        encoded=json.dumps(body,sort_keys=True,allow_nan=False)
        at=stamp(now)
        with self.store._connection() as db:
            db.execute('''INSERT INTO job_runs(user,key,kind,body,state,updated) VALUES(?,?,?,?,?,?)
                ON CONFLICT(user,key) DO UPDATE SET body=excluded.body,state=excluded.state,updated=excluded.updated
                WHERE excluded.updated>=job_runs.updated''',(self.user,key,kind,encoded,state,at))

    def observe(self, now, *, signal_date, broker_checked_at, connected, funds, holdings, history, reason=None, personal_holdings=None):
        """Trusted job input; explicitly select display fields, never raw secrets.

        Holdings and history come from the actual ledger, personal quantities
        from separately verified ownership; unknown values stay null.
        """
        if type(connected) not in (bool,type(None)):
            raise ValueError('Invalid observation')
        def selected(row,keys):
            return {k:row.get(k) for k in keys}
        data=dict(signal_date=signal_date,broker_checked_at=stamp(broker_checked_at) if broker_checked_at else None,
                  connected=connected,funds=selected(funds or {},('eligible_strategy_cash_paise','eligible_broker_cash_paise','equity_paise')),
                  holdings=[selected(r,('symbol','sector','quantity','personal_quantity','basis','bought','active_ema','action')) for r in holdings] if holdings is not None else None,
                  history=[selected(r,('date','type','symbol','quantity','price','fees','realized')) for r in history] if history is not None else None,
                  personal_holdings=[selected(r,('symbol','quantity')) for r in personal_holdings] if personal_holdings is not None else None,
                  reason=reason)
        self._record('observation','observation',data,'RECORDED',now)

    def observe_account(self, portfolio, now, *, signal_plan, broker_checked_at,
                        connected, funds, personal_quantities, reason=None):
        """Capture the existing actual ledger, not a model or a browser payload."""
        if portfolio.user!=self.user:
            raise ValueError('Foreign portfolio')
        snapshot=portfolio.ledger.snapshot()
        personal=dict(personal_quantities) if personal_quantities is not None else {}
        decisions={h['symbol']:h for h in (signal_plan or {}).get('holdings',[])}
        positions=[]
        for h in snapshot['positions']:
            symbol=h['symbol'];d=decisions.get(symbol,{})
            positions.append({**h,'personal_quantity':personal.get(symbol),'active_ema':d.get('active_ema'),'action':d.get('action')})
        self.observe(now,signal_date=(signal_plan or {}).get('signal_date'),broker_checked_at=broker_checked_at,
                     connected=connected,funds=funds,holdings=positions,history=snapshot['transactions'],reason=reason,
                     personal_holdings=[{'symbol':s,'quantity':q} for s,q in sorted(personal.items()) if q>0] if personal_quantities is not None else None)

    def view(self,now,paired=None):
        at=stamp(now)
        with self.store._connection() as db:
            rows=db.execute('SELECT key,kind,body,state,updated,attempts FROM job_runs WHERE user=?',(self.user,)).fetchall()
        data={'runner':{'state':'NOT_OBSERVED'},'observation':None,'telegram':{'paired':paired,'deliveries':[]}}
        for key,kind,body,state,updated,attempts in rows:
            if kind=='heartbeat':
                x=json.loads(body);data['runner']={**x,'observed_at':updated,'state':'STALE' if at>x['next_due'] else state}
            elif kind=='observation':data['observation']={**json.loads(body),'observed_at':updated}
            elif kind=='delivery':data['telegram']['deliveries'].append(dict(key=key,state='UNKNOWN' if state=='SENDING' else state,updated=updated,attempts=attempts))
        data['telegram']['deliveries'].sort(key=lambda r:r['updated'],reverse=True)
        data['telegram']['deliveries']=data['telegram']['deliveries'][:20]
        return data

    def deliver(self,key,text,now,*,resolve,send):
        """Stable notification key, private pairing and no database lock during HTTP.

        Definite rejection may retry; ambiguous send or crash remains UNKNOWN.
        A pending delivery cannot follow a changed pairing to another recipient.
        """
        if not re.fullmatch(r'[A-Za-z0-9:_.-]{1,160}',key) or not isinstance(text,str) or not 0<len(text)<=4000:
            raise ValueError('Invalid notification')
        at=stamp(now);body=json.dumps({'text':text},sort_keys=True)
        pairing_error=False
        try:chat=resolve(self.user)
        except (OSError,ValueError,sqlite3.Error):chat=None;pairing_error=True
        if chat is not None and (not isinstance(chat,str) or not re.fullmatch(r'[1-9][0-9]{0,19}',chat)):
            raise ValueError('Invalid private pairing')
        target=sha256(chat.encode()).hexdigest() if chat else None
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT body,state,target FROM job_runs WHERE user=? AND key=?',(self.user,key)).fetchone()
            if row:
                if row[1]=='SENT':return True
                if row[1] in ('SENDING','UNKNOWN'):return False
                if not pairing_error and row[2] is not None and row[2]!=target:
                    db.execute("UPDATE job_runs SET state='PAIRING_CHANGED',updated=? WHERE user=? AND key=?",(at,self.user,key));return False
                # A retry retains the original message rather than changing its meaning.
                body=row[0];text=json.loads(body)['text']
            if not chat:
                state='PAIRING_UNAVAILABLE' if pairing_error else 'UNPAIRED'
            else:
                state='SENDING'
            db.execute('''INSERT INTO job_runs(user,key,kind,body,state,updated,target,attempts) VALUES(?,?,'delivery',?,?,?,?,?)
                ON CONFLICT(user,key) DO UPDATE SET state=excluded.state,updated=excluded.updated,target=COALESCE(job_runs.target,excluded.target),attempts=job_runs.attempts+excluded.attempts''',
                (self.user,key,body,state,at,target,int(bool(chat))))
        if not chat:return False
        try:
            # Recheck pairing just before the network call.
            if resolve(self.user)!=chat:state='PAIRING_CHANGED'
            else:send(chat,text);state='SENT'
        except DeliveryRejected:state='FAILED'
        except Exception:state='UNKNOWN'
        with self.store._connection() as db:
            db.execute('UPDATE job_runs SET state=?,updated=? WHERE user=? AND key=? AND state=\'SENDING\'',(state,at,self.user,key))
        return state=='SENT'

    def ticket_message(self,plan,now,*,resolve,send,dry_run=False):
        if plan['user']!=self.user or plan['trade_date']!=stamp(now)[:10]:
            raise ValueError('Foreign or stale ticket plan')
        lines=[f"{self.user.capitalize()} · {'DRY RUN · ' if dry_run else ''}15:10 ticket preview",f"Session {plan['trade_date']} · {plan['mode']}"]
        lines += [f"{t['side']} {t['symbol']} × {t['quantity']} · limit ₹{t['limit_price']} · {t['state']}" for t in plan['tickets']]
        if not plan['tickets']:lines.append('No eligible tickets')
        lines.append('Verification only — no approval or order.' if dry_run else 'Review current version in Royal Gold. No order submitted by this message.')
        return self.deliver(('dry:' if dry_run else '')+'ticket:'+plan['trade_date'],'\n'.join(lines),now,resolve=resolve,send=send)

    def incomplete_sell(self,event,now,*,resolve,send,dry_run=False):
        if event['user']!=self.user or event['remaining']<=0:
            raise ValueError('Invalid incomplete SELL event')
        text=(f"{self.user.capitalize()} · {'DRY RUN · ' if dry_run else ''}SELL incomplete · {event['timestamp']}\n"
              f"{event['symbol']} · {event['order_ref']}\nFilled {event['filled']}/{event['filled']+event['remaining']} · Remaining {event['remaining']}\n"
              f"Status {event['status']} · Cancellation {event['cancel_state']}\n"
              "Last confirmed fills. Do not overlap while cancellation is unconfirmed.")
        key=('dry:' if dry_run else '')+'sell:'+sha256(str(event['order_ref']).encode()).hexdigest()
        if not self.deliver(key,text,now,resolve=resolve,send=send):raise DeliveryUnknown('Private alert not confirmed')

    def closing_message(self,plan,now,*,resolve,send,dry_run=False):
        if plan['user']!=self.user or plan['trade_date']!=stamp(now)[:10]:raise ValueError('Foreign or stale report')
        lines=[f"{self.user.capitalize()} · {'DRY RUN · ' if dry_run else ''}15:30 execution report · {plan['trade_date']}"]
        for r in plan.get('orders',[]):
            lines.append(f"{r['side']} {r['symbol']} · filled {r['filled']}/{r['quantity']} · {r['state']} · cancel {r['cancel_state']}")
        if not plan.get('orders'):lines.append('No recorded orders')
        a=plan.get('accounting');lines.append(f"Accounting pending: {a['pending_count']}" if a else 'Accounting status not observed')
        if a and a.get('provisional_fee_symbols'):lines.append('Provisional charges: '+', '.join(a['provisional_fee_symbols']))
        return self.deliver(('dry:' if dry_run else '')+'close:'+plan['trade_date'],'\n'.join(lines),now,resolve=resolve,send=send)


if __name__=='__main__':
    main()
