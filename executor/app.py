"""Phase 09: private tickets, accounting and operations status; no broker mutation routes."""
import json
import logging
import os
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from . import __version__
from .account_store import AccountStore
from .paths import initialize
from cryptography.fernet import InvalidToken
from .auth import SessionAuth
from .dhan import AccountRoute, DhanError, credentials, load_account_route, reader_for_account, routed, test_connection, token_expiry
from .tickets import TicketJournal, TicketConflict
from .execution import cnc_authorization
from .jobs import Operations, pairing, TelegramSender

PREFIX = '/api/trinity-executor'
log = logging.getLogger(__name__)


class HoldingsUnavailable(Exception):
    def __init__(self, reason):
        self.reason=reason
        super().__init__(reason)


class Credentials(BaseModel):
    model_config = ConfigDict(extra='forbid')
    client_id: SecretStr
    access_token: SecretStr | None = None
    api_key: SecretStr | None = None
    api_secret: SecretStr | None = None
    pin: SecretStr | None = None
    totp_secret: SecretStr | None = None
    proxy_username: SecretStr | None = None
    proxy_password: SecretStr | None = None

    @model_validator(mode='after')
    def validate_credentials(self):
        values = self.payload()
        if not values.get('client_id') or any(len(v) > 4096 or not v.strip() for v in values.values()):
            raise ValueError('Invalid credential value')
        if values['client_id'] != values['client_id'].strip():
            raise ValueError('Invalid client ID')
        return self

    def payload(self):
        return {k: v.get_secret_value() for k in type(self).model_fields if (v := getattr(self, k)) is not None and v.get_secret_value().strip()}


class RouteSettings(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    mode: Literal['direct','bind','connect_proxy']
    expected_ip: str = Field(min_length=1, max_length=45)
    local_address: str | None = Field(default=None, max_length=45)
    proxy_url: str | None = Field(default=None, max_length=2048)


class Setup(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    mode: Literal['Manual Approval', 'Automatic', 'Paused'] | None = None
    capital_paise: int | None = Field(default=None, ge=0, le=2**53-1)
    product: Literal['CNC','MTF'] | None = None
    credentials: Credentials | None = None
    route: RouteSettings | None = None


class ExecutionEnvironment(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    environment: Literal['TEST','LIVE']
    confirmed: bool = False


class Pause(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    paused: bool


class HoldingsConfirmation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    digest: str = Field(pattern=r'^[a-f0-9]{64}$')
    strategy_quantities: dict[str,int]
    confirm_empty: bool = False


class Approval(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: str = Field(pattern=r'^[a-f0-9]{64}$')


def create_app(root: Path | None = None, auth: SessionAuth | None = None, *, clock=lambda: datetime.now(timezone.utc), auth_dir=None, ledger_loader=None):
    app = FastAPI(title='Trinity Executor', version=__version__, docs_url=None, redoc_url=None, openapi_url=None)

    dry_run = root is not None and (Path(root) / "DRY_RUN").exists()

    @app.middleware('http')
    async def no_cache(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # FastAPI's default validation response may echo credential input.
        return JSONResponse({'detail': 'Invalid request fields'}, status_code=422)

    def account(request, write=False):
        if root is None or auth is None:
            raise HTTPException(503, 'Executor not configured')
        user = auth.verify(request, write=write)
        try:
            if not dry_run and user in ('udit', 'aman'):
                initialize(Path(root), (user,))
            return user, AccountStore(root, user)
        except (OSError, sqlite3.Error, ValueError):
            raise HTTPException(503, 'Private account storage unavailable') from None

    def status(user, store):
        try:
            paired=bool(pairing(auth_dir,user)) if auth_dir else None
        except (OSError,ValueError,sqlite3.Error):
            paired=None
        ops=Operations(store).view(clock(),paired)
        observation=ops['observation']
        credential_status = {'client_id_masked': None, 'saved': {}, 'expiry_time': None}
        if store.has_credentials():
            try:
                saved = json.loads(store.load_credentials())
                client = saved['client_id']
                credential_status = {'client_id_masked': '***' + (client[-4:] if len(client) > 4 else ''),
                    'saved': {k: bool(saved.get(k)) for k in ('access_token','api_key','api_secret','pin','totp_secret','proxy_username','proxy_password')},
                    'expiry_time': token_expiry(saved)}
            except (OSError, ValueError, TypeError, KeyError, InvalidToken):
                pass  # never disclose private storage errors or secrets
        route_status = None
        try:
            route = load_account_route(store,user)
            route_status = {'mode':route.mode,'expected_ip':route.expected_ip,'local_address':route.local_address,'proxy_url':route.proxy}
        except (OSError, ValueError, TypeError, DhanError, InvalidToken):
            pass
        authorization=cnc_authorization(store)
        return {'user':user,**store.settings(),'route':route_status,'product':store.product_mode(),'credentials_saved':store.has_credentials(), 'credential_status': credential_status,
                'broker_connected':observation['connected'] if observation else None,
                 'broker_status':'CONNECTED' if observation and observation['connected'] is True else 'FAILED' if observation and observation['connected'] is False else 'NOT_OBSERVED' if store.has_credentials() else 'NOT_CONFIGURED',
                'operations':ops,'live_enabled':authorization['enabled'],'live_available':authorization.get('available',False) and not dry_run,
                'execution_environment':'LIVE' if authorization['enabled'] and not dry_run else 'TEST',
                'live_authorization':authorization,'dry_run':dry_run}

    def settings_notice(store,before):
        if dry_run:return
        try:
            ops=Operations(store);ops.settings_notice(before,store.settings(),clock())
            # Operator opt-in only; no external notification in a default or
            # verification app. A delivery failure never rolls back settings.
            if auth_dir and os.environ.get('TRINITY_EXECUTOR_SEND_PRIVATE')=='1':
                ops.flush_notices(clock(),resolve=lambda user:pairing(auth_dir,user),send=TelegramSender(os.environ.get('TRINITY_TELEGRAM_TOKEN','')),dry_run=not cnc_authorization(store)['enabled'])
        except Exception:pass

    @app.get('/healthz')
    def health():
        return {'service': 'trinity-executor', 'version': __version__, 'status': 'ok', 'phase': '09'}

    @app.get(PREFIX + '/status')
    def get_status(request: Request):
        user, store = account(request)
        return status(user, store)

    @app.post(PREFIX + '/setup')
    def setup(request: Request, body: Setup):
        user, store = account(request, True)
        if dry_run: raise HTTPException(409, 'Verification-only account')
        try:
            with store.setup_lock(), store.credential_lock():
                before=store.settings()
                payload=None
                if body.credentials or body.route:
                    previous=json.loads(store.load_credentials() or b'{}')
                    submitted=body.credentials.payload() if body.credentials else {'client_id':previous.get('client_id')}
                    if not submitted.get('client_id'):
                        raise HTTPException(422, 'Save Dhan credentials first')
                    same_client=previous.get('client_id')==submitted['client_id']
                    if previous.get('client_id') and not same_client:
                        with store._connection() as db:
                            for table in ('owned_lots','broker_orders'):
                                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() and db.execute('SELECT 1 FROM '+table+' LIMIT 1').fetchone():
                                    raise HTTPException(409,'Cannot switch broker account after ownership or orders are recorded')
                    payload={**previous, **submitted} if same_client else submitted
                    if same_client and 'access_token' in submitted and submitted['access_token'] != previous.get('access_token'):
                        payload.pop('expiry_time', None)  # old token metadata is not transferable
                    if not (payload.get('access_token') or (payload.get('pin') and payload.get('totp_secret'))):
                        raise HTTPException(422, 'Provide token or PIN and TOTP secret')
                    route=None
                    if body.route:
                        route_data={'client_id':payload['client_id'],'mode':body.route.mode,'expected_ip':body.route.expected_ip,'local_address':body.route.local_address or None,'proxy':body.route.proxy_url or None}
                        route=AccountRoute.parse(user,route_data)
                        payload['route']=route_data
                    elif 'route' in payload:
                        route=AccountRoute.parse(user,payload['route'])
                    else:
                        try:route=load_account_route(store,user)
                        except (FileNotFoundError, DhanError):pass
                    if route:
                        route.check_identity(payload)
                    proxy_values=(payload.get('proxy_username'),payload.get('proxy_password'))
                    if any(proxy_values) and (not route or not route.proxy or not all(isinstance(v,str) and v and not any(ord(c)<32 for c in v) for v in proxy_values)):
                        raise HTTPException(422, 'Proxy username and password require a configured proxy; provide both')
                    if user in ('udit','aman'):
                        other='aman' if user=='udit' else 'udit'
                        peer_db=store.db.parent.parent / other / 'executor.sqlite3'
                        if peer_db.exists() or peer_db.is_symlink():
                            try:
                                peer=AccountStore(Path(root),other)
                                peer_config=json.loads(peer.load_credentials() or b'{}')
                                if peer_config.get('client_id')==payload['client_id']:
                                    raise HTTPException(409, 'Client ID must be distinct for each account')
                            except (OSError, ValueError, TypeError, AttributeError, InvalidToken, sqlite3.Error):
                                pass  # an unreadable peer must not prevent independent setup
                        try:peer_route=load_account_route(store,other)
                        except (FileNotFoundError, OSError, ValueError, TypeError, DhanError, InvalidToken, sqlite3.Error):peer_route=None
                        if peer_route and (peer_route.client_id==payload['client_id'] or (route and peer_route.expected_ip==route.expected_ip)):
                            raise HTTPException(409, 'Client ID and expected IP must be distinct')
                store.configure(mode=body.mode, capital_paise=body.capital_paise, product=body.product,
                                credentials=json.dumps(payload).encode() if payload else None)
                if payload:
                    Operations(store).connection(clock(),connected=None,evidence={'reason':'Credentials updated; verify connection'},generation=TicketJournal(store).context()['settings_generation'])
        except DhanError:
            raise HTTPException(422, 'Invalid or conflicting account route') from None
        except (OSError, ValueError, sqlite3.Error, InvalidToken):
            raise HTTPException(503, 'Unable to save private settings') from None
        settings_notice(store,before)
        return status(user, store)

    @app.post(PREFIX + '/execution-mode')
    def execution_mode(request: Request, body: ExecutionEnvironment):
        # Session and CSRF protected, account-scoped. Never create an operator
        # approval marker or contact the broker through this route.
        from . import execution
        user,store=account(request,True)
        if dry_run:raise HTTPException(409,'Isolated TEST environment')
        try:
            with store.setup_lock(),store.credential_lock():
                if body.environment=='TEST':
                    store.set_live_release(None)
                else:
                    if not body.confirmed or not cnc_authorization(store).get('available',False):
                        raise HTTPException(409,'Live release and account authorization required')
                    store.set_live_release(execution.LIVE_CNC_RELEASE)
                    if not cnc_authorization(store)['enabled']:
                        store.set_live_release(None)
                        raise HTTPException(409,'Live authorization changed; remain in TEST mode')
        except (OSError,ValueError,sqlite3.Error,InvalidToken):
            raise HTTPException(503,'Unable to save execution environment') from None
        return status(user,store)

    @app.post(PREFIX + '/pause')
    def pause(request: Request, body: Pause):
        user, store = account(request, True)
        before=store.settings();store.set_pause(body.paused)
        settings_notice(store,before)
        return status(user, store)

    @app.post(PREFIX + '/test-dhan')
    def test_dhan(request: Request):
        user, store = account(request, True)
        if dry_run: raise HTTPException(409, 'Verification-only account; no Dhan contact')
        generation=TicketJournal(store).context()['settings_generation']
        ops=Operations(store)
        try:
            evidence=test_connection(store)
            # Credential refresh does not invalidate ticket settings. Record
            # the starting preference generation for this connection observation.
            ops.connection(clock(),connected=True,evidence=evidence,generation=generation)
            return {'user': user, **evidence}
        except DhanError as exc:
            evidence=exc.details()
            ops.connection(clock(),connected=False,evidence=evidence,generation=generation)
            return JSONResponse({'user': user, 'connected': False, **evidence}, status_code=503)
        except Exception:
            return JSONResponse({'user': user, 'connected': False, 'reason': 'private_settings_unavailable'}, status_code=503)

    def starting_broker_books(store):
        # Independent stages, with fixed, non-sensitive diagnostic codes.
        try:
            cfg=credentials(store)
            route=routed(store,cfg,None)
            route.observation()
            reader=reader_for_account(store)
        except Exception:
            raise HoldingsUnavailable('route_or_credentials_unavailable') from None
        try:
            holdings=reader.holdings()
        except DhanError as exc:
            reason='account_identity_mismatch' if exc.code=='account_identity_mismatch' else 'broker_holdings_unavailable'
            raise HoldingsUnavailable(reason) from None
        except Exception:
            raise HoldingsUnavailable('broker_holdings_unavailable') from None
        try:
            positions=reader.positions()
        except DhanError as exc:
            reason='account_identity_mismatch' if exc.code=='account_identity_mismatch' else 'broker_positions_unavailable'
            raise HoldingsUnavailable(reason) from None
        except Exception:
            raise HoldingsUnavailable('broker_positions_unavailable') from None
        return cfg,holdings,positions

    def starting_snapshot(store, books):
        from .portfolio import PortfolioJournal, starting_holdings_snapshot, StartingHoldingsBlocked
        from .trinity_source import actual_snapshot, module_at
        from .instruments import managed_master
        cfg,holdings,positions=books
        try:
            if ledger_loader is not None:
                ledger=ledger_loader(store.db.parent.name)
            else:
                app_path=os.environ.get('TRINITY_EXECUTOR_ACTIVE_APP')
                accounts=os.environ.get('TRINITY_EXECUTOR_ACCOUNTS')
                if not app_path or not accounts:
                    raise ValueError('Existing ledger paths required')
                base=Path(accounts).absolute()
                user=store.db.parent.name
                replay=module_at(Path(app_path).resolve(strict=True)/'trinity_ledger.py','executor_web_ledger').replay
                class ReadOnlyLedger:
                    home=base/user
                    def snapshot(self):
                        return actual_snapshot(base,user,replay)
                ledger=ReadOnlyLedger()
            journal=PortfolioJournal(store,ledger)
            ledger.snapshot()  # distinguish an inaccessible ledger from broker evidence
        except Exception:
            raise HoldingsUnavailable('actual_ledger_unavailable') from None
        master=None
        if holdings:
            try:
                master=managed_master(store.db.parent.parent.parent/'data'/'scrip_master.csv')
            except Exception:
                raise HoldingsUnavailable('instrument_master_unavailable') from None
        try:
            return journal,starting_holdings_snapshot(journal,cfg['client_id'],holdings,positions,master)
        except StartingHoldingsBlocked:
            raise
        except (ValueError,KeyError,TypeError):
            raise HoldingsUnavailable('starting_quantities_unverified') from None

    def holdings_failure(user,reason,status=503):
        # Never echo broker payloads, account IDs, tokens, ledger data or paths.
        log.warning('Starting holdings request: %s',reason)
        return JSONResponse({'user':user,'confirmation_allowed':False,'reason':reason},status_code=status)

    @app.post(PREFIX + '/starting-holdings/fetch')
    def fetch_starting_holdings(request: Request):
        from .portfolio import broker_holdings_view
        user,store=account(request,True)
        if dry_run:raise HTTPException(409,'Verification-only account')
        try:
            with store.setup_lock():
                books=starting_broker_books(store)
                try:
                    observed=broker_holdings_view(books[1],books[2])
                except (ValueError,KeyError,TypeError):
                    raise HoldingsUnavailable('broker_quantities_unverified') from None
                with store._connection() as db:
                    exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owned_lots'").fetchone()
                    imported=exists and db.execute("SELECT 1 FROM owned_lots WHERE user=? AND kind='IMPORT_MANIFEST'",(user,)).fetchone()
                # Launch classification is a one-time operation. Viewing Dhan
                # books after launch or during a trading session never changes it.
                if not observed['position_book_flat'] or imported:
                    return {'user':user,**observed,'confirmation_allowed':False,
                            'reason':'position_book_not_flat' if not observed['position_book_flat'] else 'launch_already_recorded'}
                _,snapshot=starting_snapshot(store,books)
            return {'user':user,**snapshot,'confirmation_allowed':True}
        except HoldingsUnavailable as exc:
            return holdings_failure(user,exc.reason)
        except Exception:
            return holdings_failure(user,'private_settings_unavailable')

    @app.post(PREFIX + '/starting-holdings/confirm')
    def confirm_starting_holdings(request: Request, body: HoldingsConfirmation):
        from .portfolio import starting_position_book_flat, StartingHoldingsBlocked
        user,store=account(request,True)
        if dry_run:raise HTTPException(409,'Verification-only account')
        try:
            with store.setup_lock():
                books=starting_broker_books(store)
                if not starting_position_book_flat(books[2]):
                    return holdings_failure(user,'position_book_not_flat',409)
                journal,snapshot=starting_snapshot(store,books)
                if snapshot['digest']!=body.digest:
                    return holdings_failure(user,'holdings_changed',409)
                journal.confirm_starting_holdings(snapshot,body.strategy_quantities,confirm_empty=body.confirm_empty)
            return {'user':user,'confirmed':True}
        except StartingHoldingsBlocked:
            return holdings_failure(user,'position_book_not_flat',409)
        except HoldingsUnavailable as exc:
            return holdings_failure(user,exc.reason)
        except (ValueError,KeyError,TypeError):
            return holdings_failure(user,'classification_conflict',409)
        except Exception:
            return holdings_failure(user,'private_settings_unavailable')

    @app.get(PREFIX + '/plan')
    def get_plan(request: Request):
        user, store = account(request)
        try:
            view = TicketJournal(store).view(clock())
            if dry_run: view.update(dry_run=True, actionable=False)
            return view
        except (OSError, ValueError, sqlite3.Error):
            raise HTTPException(503, 'Private ticket plan unavailable') from None

    @app.post(PREFIX + '/approve')
    def approve(request: Request, body: Approval):
        user, store = account(request, True)
        if dry_run: raise HTTPException(409, 'Verification tickets cannot be approved')
        try:
            if store.product_mode()=='MTF':raise HTTPException(409,'MTF offline preview only')
            return TicketJournal(store).approve(body.version, clock())
        except TicketConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except (OSError, ValueError, sqlite3.Error):
            raise HTTPException(503, 'Private ticket approval unavailable') from None

    return app


origin = os.environ.get('TRINITY_PUBLIC_ORIGIN')
root = Path(os.environ.get('TRINITY_EXECUTOR_ROOT', str(Path.home() / 'Trinity' / 'executor')))
app = create_app(root, SessionAuth(origin) if origin else None, auth_dir=os.environ.get('TRINITY_AUTH_DIR'))
