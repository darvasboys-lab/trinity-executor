"""Use the existing Trinity session service; no local login or trusted user header."""
import hmac
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request

SESSION_URL = 'http://127.0.0.1:8765/api/trinity-v2/auth/session'


@dataclass(frozen=True)
class SessionAuth:
    origin: str
    users: tuple[str, ...] = ('udit', 'aman')
    transport: httpx.BaseTransport | None = None  # injected only by tests

    def __post_init__(self):
        u = urlsplit(self.origin)
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:
            raise ValueError('Configure the existing HTTPS origin, without a path')

    def verify(self, request: Request, *, write: bool) -> str:
        if request.headers.get('sec-fetch-site') != 'same-origin':
            raise HTTPException(403, 'Same-origin request required')
        if write and (request.headers.get('origin') != self.origin
                      or request.headers.get('x-trinity-action') != 'executor-v1'):
            raise HTTPException(403, 'Invalid request origin or action')
        cookie = request.headers.get('cookie')
        if not cookie or '__Host-trinity' not in request.cookies:
            raise HTTPException(401, 'Sign in to Trinity')
        try:
            with httpx.Client(timeout=3, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                r = client.get(SESSION_URL, headers={'Cookie': cookie, 'Sec-Fetch-Site': 'same-origin', 'Origin': self.origin})
            if r.status_code == 401:
                raise HTTPException(401, 'Sign in to Trinity')
            if r.status_code != 200:
                raise HTTPException(503, 'Trinity login unavailable')
            data = r.json()
            if not isinstance(data, dict):
                raise ValueError('Invalid login response')
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, 'Trinity login unavailable') from None
        if data.get('authenticated') is not True:
            raise HTTPException(401, 'Sign in to Trinity')
        user, csrf = data.get('user'), data.get('csrf')
        if user not in self.users or not isinstance(csrf, str) or not csrf or not csrf.isascii():
            raise HTTPException(403, 'Account not allowed')
        if write:
            supplied = request.headers.get('x-trinity-csrf', '')
            if not supplied.isascii() or not hmac.compare_digest(supplied, csrf):
                raise HTTPException(403, 'Invalid session token')
        return user
