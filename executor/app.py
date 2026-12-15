"""Phase 09: private tickets, accounting and operations status; no broker mutation routes."""
import json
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
from .auth import SessionAuth
from .dhan import DhanError, test_connection
from .tickets import TicketJournal, TicketConflict
from .jobs import Operations, pairing, TelegramSender, job_authorizations

PREFIX = '/api/trinity-executor'


class Credentials(BaseModel):
    model_config = ConfigDict(extra='forbid')
    client_id: SecretStr
    access_token: SecretStr | None = None
    api_key: SecretStr | None = None
    api_secret: SecretStr | None = None
    pin: SecretStr | None = None
    totp_secret: SecretStr | None = None

    @model_validator(mode='after')
    def validate_credentials(self):
        values = self.payload()
        if any(not 0 < len(v) <= 4096 or not v.strip() for v in values.values()):
            raise ValueError('Invalid credential value')
        if not (values.get('access_token') or (values.get('pin') and values.get('totp_secret'))):
            raise ValueError('Provide token or PIN and TOTP secret')
        return self

    def payload(self):
        return {k: v.get_secret_value() for k in type(self).model_fields if (v := getattr(self, k)) is not None}


class Setup(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    mode: Literal['Manual Approval', 'Automatic', 'Paused'] | None = None
    capital_paise: int | None = Field(default=None, ge=0, le=2**53-1)
    product: Literal['CNC', 'MTF'] | None = None
    credentials: Credentials | None = None


class Pause(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    paused: bool


class Approval(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: str = Field(pattern=r'^[a-f0-9]{64}$')


def create_app(root: Path | None = None, auth: SessionAuth | None = None, *, clock=lambda: datetime.now(timezone.utc), auth_dir=None):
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
        return {'user':user,**store.settings(include_product=True),'credentials_saved':store.has_credentials(),
                'broker_connected':observation['connected'] if observation else None,
                'operations':ops,'live_enabled':not dry_run and job_authorizations(store)[store.product()]['enabled'],'dry_run':dry_run}

    def settings_notice(store,before):
        if dry_run:return
        try:
            ops=Operations(store);ops.settings_notice(before,store.settings(include_product=True),clock())
            # Operator opt-in only; no external notification in a default or
            # verification app. A delivery failure never rolls back settings.
            if auth_dir and os.environ.get('TRINITY_EXECUTOR_SEND_PRIVATE')=='1':
                ops.flush_notices(clock(),resolve=lambda user:pairing(auth_dir,user),send=TelegramSender(os.environ.get('TRINITY_TELEGRAM_TOKEN','')),dry_run=not any(a['enabled'] for a in job_authorizations(store).values()))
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
            with store.credential_lock():
                before=store.settings(include_product=True)
                payload=None
                if body.credentials:
                    payload=body.credentials.payload()
                    previous=json.loads(store.load_credentials() or b'{}')
                    if previous.get('client_id')==payload.get('client_id'):
                        payload.update({k:previous[k] for k in ('proxy_username','proxy_password') if k in previous})
                store.configure(mode=body.mode, capital_paise=body.capital_paise, product=body.product,
                                credentials=json.dumps(payload).encode() if payload else None)
                if payload:
                    Operations(store).connection(clock(),connected=None,evidence={'reason':'Credentials updated; verify connection'},generation=TicketJournal(store).context()['settings_generation'])
        except (OSError, ValueError, sqlite3.Error):
            raise HTTPException(503, 'Unable to save private settings') from None
        settings_notice(store,before)
        return status(user, store)

    @app.post(PREFIX + '/pause')
    def pause(request: Request, body: Pause):
        user, store = account(request, True)
        before=store.settings(include_product=True);store.set_pause(body.paused)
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
            return TicketJournal(store).approve(body.version, clock())
        except TicketConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except (OSError, ValueError, sqlite3.Error):
            raise HTTPException(503, 'Private ticket approval unavailable') from None

    return app


origin = os.environ.get('TRINITY_PUBLIC_ORIGIN')
root = Path(os.environ.get('TRINITY_EXECUTOR_ROOT', str(Path.home() / 'Trinity' / 'executor')))
app = create_app(root, SessionAuth(origin) if origin else None, auth_dir=os.environ.get('TRINITY_AUTH_DIR'))
