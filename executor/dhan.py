"""Phase 03: Dhan account reads and token authentication only."""
import base64
import hashlib
import hmac
import json
import logging
import struct
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import httpx

API = 'https://api.dhan.co/v2'
AUTH = 'https://auth.dhan.co/app/generateAccessToken'

# The broker's TOTP API requires secrets in the HTTPS query string.
# Never log HTTP request URLs, headers or response bodies.
for name in ('httpx', 'httpcore'):
    logging.getLogger(name).setLevel(logging.CRITICAL + 1)


class DhanError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def totp(secret, now=None):
    try:
        seed = ''.join(secret.split()).upper().rstrip('=')
        key = base64.b32decode(seed + '=' * (-len(seed) % 8))
        if len(key) < 10:
            raise ValueError
        step = int(time.time() if now is None else now) // 30
        digest = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
        offset = digest[-1] & 15
        return f'{(int.from_bytes(digest[offset:offset+4], "big") & 0x7fffffff) % 1000000:06d}'
    except (ValueError, TypeError, AttributeError, OverflowError, struct.error):
        raise DhanError('invalid_totp_secret') from None


def credentials(store):
    try:
        data = json.loads(store.load_credentials() or b'{}')
        if not isinstance(data, dict) or not isinstance(data.get('client_id'), str) or not data['client_id'].strip():
            raise DhanError('credentials_missing')
        return data
    except (ValueError, TypeError):
        raise DhanError('credentials_invalid') from None


def number(value):
    try:
        if isinstance(value, bool):
            raise ValueError
        d = Decimal(str(value))
        if not d.is_finite():
            raise ValueError
        return d
    except (ValueError, InvalidOperation):
        raise DhanError('unexpected_broker_response') from None


def request(method, url, *, headers=None, params=None, body=None, transport=None):
    try:
        with httpx.Client(timeout=10, trust_env=False, follow_redirects=False, transport=transport) as client:
            r = client.request(method, url, headers=headers, params=params, json=body)
        if r.status_code == 429:
            raise DhanError('rate_limited')
        if r.status_code in (401, 403):
            raise DhanError('authentication_or_permission_failed')
        if r.status_code >= 500:
            raise DhanError('broker_unavailable')
        if r.status_code != 200:
            raise DhanError('broker_request_rejected')
        data = r.json()
        if isinstance(data, dict) and (str(data.get('status', '')).lower() in ('failure','failed','error') or data.get('errorCode') or data.get('errorType')):
            raise DhanError('broker_request_rejected')
        return data
    except (httpx.HTTPError, ValueError, TypeError):
        raise DhanError('broker_connection_failed') from None


class DhanReader:
    """Fixed broker endpoints; no order submission/modification/cancellation methods."""
    def __init__(self, config, transport=None):
        self.client_id = config['client_id']
        self.token = config.get('access_token')
        self.transport = transport
        if not isinstance(self.token, str) or not self.token:
            raise DhanError('token_missing')
        self._verified = False

    def _read(self, method, path, body=None):
        return request(method, API+path, headers={'access-token':self.token, 'client-id':self.client_id},
                       body=body, transport=self.transport)

    def funds(self):
        self._verified = False
        data = self._read('GET','/fundlimit')
        if not isinstance(data,dict) or str(data.get('dhanClientId','')) != self.client_id:
            raise DhanError('account_identity_mismatch')
        available = number(data.get('availabelBalance',data.get('availableBalance')))
        # Broker trading balance may include collateral. Never label it as
        # actual Trinity equity or assume that it is fully funded CNC cash.
        result = {'available_trading_balance':str(available),
                'withdrawable_balance':str(number(data['withdrawableBalance'])) if data.get('withdrawableBalance') is not None else None,
                'collateral_amount':str(number(data['collateralAmount'])) if data.get('collateralAmount') is not None else None}

        self._verified = True
        return result

    def holdings(self):
        if not self._verified:
            self.funds()
        rows = self._read('GET','/holdings')
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            raise DhanError('unexpected_broker_response')
        # Keep raw broker quantities and segments; ownership is NOT inferred here.
        if any(str(row[key]) != self.client_id for row in rows
               for key in ('dhanClientId', 'clientId') if key in row):
            self._verified = False
            raise DhanError('account_identity_mismatch')
        return rows

    def positions(self):
        if not self._verified:
            self.funds()
        rows = self._read('GET','/positions')
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            raise DhanError('unexpected_broker_response')
        if any(str(row[key]) != self.client_id for row in rows
               for key in ('dhanClientId', 'clientId') if key in row):
            self._verified = False
            raise DhanError('account_identity_mismatch')
        return rows

    def ltp(self, ids):
        if not ids or len(ids)>1000 or any(type(i) is not int or i<=0 for i in ids):
            raise DhanError('invalid_security_ids')
        if not self._verified:
            self.funds()
        ids = list(dict.fromkeys(ids))
        response = self._read('POST','/marketfeed/ltp',{'NSE_EQ':ids})
        try:
            if response['status'] != 'success':
                raise DhanError('quote_unavailable')
            rows = response['data']['NSE_EQ']
            prices = {}
            for i in ids:
                price = number(rows[str(i)]['last_price'])
                if price <= 0:
                    raise DhanError('quote_unavailable')
                prices[str(i)] = str(price)
            return {'prices':prices,'received_at':datetime.now(timezone.utc).isoformat()}
        except (KeyError,TypeError):
            raise DhanError('quote_unavailable') from None


def obtain_token(config, transport=None, *, now=None):
    """One token operation per call; no automatic retry of uncertain auth requests."""
    client_id = config['client_id']
    if config.get('pin') and config.get('totp_secret'):
        data = request('POST', AUTH, params={'dhanClientId':client_id,'pin':config['pin'],
                    'totp':totp(config['totp_secret'],now)}, transport=transport)
    elif config.get('access_token'):
        data = request('GET',API+'/RenewToken',headers={'access-token':config['access_token'],
                    'dhanClientId':client_id},transport=transport)
    else:
        raise DhanError('credentials_missing')
    if not isinstance(data,dict) or not isinstance(data.get('accessToken'),str) or not data['accessToken']:
        raise DhanError('token_not_returned')
    if data.get('dhanClientId') is not None and str(data['dhanClientId']) != client_id:
        raise DhanError('account_identity_mismatch')
    result = dict(config,access_token=data['accessToken'])
    if isinstance(data.get('expiryTime'),str):
        result['expiry_time'] = data['expiryTime']
    else:
        result.pop('expiry_time',None)
    return result


def refresh_token(store, transport=None):
    """Serialize credential changes with setup; preserve unrelated account data."""
    with store.credential_lock():
        old = credentials(store)
        new = obtain_token(old,transport)
        # Save newly issued token even if a transient funds request fails later.
        # When a token response contains a client ID it is checked above.
        store.save_credentials(json.dumps(new).encode())
        DhanReader(new,transport).funds()
        return {'connected':True,'expiry_time':new.get('expiry_time')}


def test_connection(store,transport=None):
    config = credentials(store)
    if not config.get('access_token'):
        refresh_token(store,transport)
        config = credentials(store)
    reader = DhanReader(config,transport)
    funds = reader.funds()
    holdings = reader.holdings()
    return {'connected':True,'checked_at':datetime.now(timezone.utc).isoformat(),'funds':funds,'holding_count':len(holdings),
            'expiry_time':config.get('expiry_time')}
