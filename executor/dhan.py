"""Phase 03: Dhan account reads and token authentication only."""
import base64
import hashlib
import hmac
import ipaddress
import re
import json
import logging
import struct
import time
from dataclasses import dataclass, replace
from urllib.parse import urlsplit
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation, ROUND_FLOOR

import httpx

from .account_store import AccountStore, _check_file
from .paths import private_directory

API = 'https://api.dhan.co/v2'
AUTH = 'https://auth.dhan.co/app/generateAccessToken'

# The broker's TOTP API requires secrets in the HTTPS query string.
# Never log HTTP request URLs, headers or response bodies.
for name in ('httpx', 'httpcore'):
    logging.getLogger(name).setLevel(logging.CRITICAL + 1)


class DhanError(Exception):
    def __init__(self, code, *, broker_code=None, broker_message=None, evidence=None):
        self.code = code
        self.broker_code = broker_code
        self.broker_message = broker_message
        self.evidence = dict(evidence or {})
        super().__init__(code)

    def details(self):
        return {'reason':self.code, 'broker_code':self.broker_code,
                'broker_message':self.broker_message, **self.evidence}


IP_CHECK = 'https://api.ipify.org'
USERS = ('udit', 'aman')


@dataclass(frozen=True, repr=False)
class AccountRoute:
    # Route configuration is account-bound; credentials are never included in its URL.
    user: str
    mode: str
    expected_ip: str
    client_id: str
    local_address: str | None = None
    proxy: str | None = None
    proxy_auth: tuple[str, str] | None = None

    @classmethod
    def parse(cls, user, data):
        try:
            if user not in USERS or not isinstance(data, dict):
                raise ValueError
            data=dict(data)
            for alias,canonical in (('source_ip','local_address'),('egress_proxy_url','proxy')):
                if alias in data:
                    if canonical in data:raise ValueError
                    data[canonical]=data.pop(alias)
            if set(data) - {'mode','expected_ip','client_id','local_address','proxy'}:
                raise ValueError
            mode, client_id = data['mode'], data['client_id']
            expected = ipaddress.IPv4Address(data['expected_ip'])
            if not expected.is_global or not isinstance(client_id, str) or not re.fullmatch(r'[0-9]{1,32}', client_id):
                raise ValueError
            local, proxy = data.get('local_address'), data.get('proxy')
            if mode == 'direct':
                if user != 'udit' or local is not None or proxy is not None:
                    raise ValueError
            elif mode == 'bind':
                addr = ipaddress.IPv4Address(local)
                if not any(addr in ipaddress.IPv4Network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')) or proxy is not None:
                    raise ValueError
                local = str(addr)
            elif mode in ('https_proxy','http_proxy','connect_proxy'):
                u = urlsplit(proxy)
                if local is not None or u.scheme not in ('http','https') or not u.hostname or not u.port or u.username or u.password or u.path or u.query or u.fragment:
                    raise ValueError
            else:
                raise ValueError
            return cls(user,mode,str(expected),client_id,local,proxy)
        except (ValueError,TypeError,KeyError,AttributeError):
            raise DhanError('invalid_account_route') from None

    def transport(self):
        # Fresh transport for each bounded call; no environment or direct fallback.
        return httpx.HTTPTransport(verify=True, trust_env=False, retries=0,
                                   local_address=self.local_address,
                                   proxy=httpx.Proxy(self.proxy,auth=self.proxy_auth) if self.proxy_auth else self.proxy)

    def check_identity(self, config):
        if config.get('client_id') != self.client_id:
            raise DhanError('configured_account_identity_mismatch')

    def observation(self):
        result = {'route_mode':self.mode,'intended_egress':self.expected_ip,'observed_egress':None,
                  'egress_checked_at':datetime.now(timezone.utc).isoformat(),
                  'broker_ip_registration_verified':None,'funds_identity_verified':None}
        try:
            with httpx.Client(transport=self.transport(), trust_env=False, follow_redirects=False, timeout=5) as client:
                r = client.get(IP_CHECK)  # deliberately no Dhan headers or parameters
                r.raise_for_status()
            result['observed_egress'] = str(ipaddress.IPv4Address(r.text.strip()))
        except (httpx.HTTPError, ValueError, OSError):
            raise DhanError('egress_observation_failed',evidence=result) from None
        if result['observed_egress'] != self.expected_ip:
            raise DhanError('egress_mismatch',evidence=result)
        return result


def load_account_route(store, user):
    """Encrypted route wins; malformed encrypted data never falls back."""
    directory = store.db.parent.parent / user
    if not directory.is_dir():
        raise FileNotFoundError
    private_directory(directory)
    peer_db = directory / 'executor.sqlite3'
    if peer_db.exists() or peer_db.is_symlink():
        peer = store if user == store.db.parent.name else AccountStore(store.db.parent.parent.parent, user)
        cfg = json.loads(peer.load_credentials() or b'{}')
        if 'route' in cfg:
            return AccountRoute.parse(user, cfg['route'])
    path = directory / 'route.local.json'
    _check_file(path)
    return AccountRoute.parse(user, json.loads(path.read_text(encoding='utf8')))


def account_route(store):
    user = store.db.parent.name
    try:
        route = load_account_route(store, user)
    except (OSError, ValueError, TypeError):
        raise DhanError('account_route_unavailable') from None
    other = 'aman' if user=='udit' else 'udit'
    try:
        peer = load_account_route(store, other)
    except (OSError, ValueError, TypeError, DhanError):
        peer = None  # a broken/unprovisioned peer is not this account's failure
    if peer and (peer.expected_ip==route.expected_ip or peer.client_id==route.client_id):
        raise DhanError('account_routes_not_distinct')
    return route


def routed(store, config, transport):
    route = account_route(store) if transport is None else transport
    if isinstance(route,AccountRoute):
        if route.user != store.db.parent.name:
            raise DhanError('account_route_identity_mismatch')
        route.check_identity(config)
        username,password=config.get('proxy_username'),config.get('proxy_password')
        if username is not None or password is not None:
            if not route.proxy or not all(isinstance(v,str) and v and len(v)<=4096 and not any(ord(c)<32 for c in v) for v in (username,password)):
                raise DhanError('invalid_proxy_credentials')
            route=replace(route,proxy_auth=(username,password))
    return route


def safe_broker_error(data, headers, params):
    if not isinstance(data,dict):
        return {}
    code = data.get('errorCode')
    code = str(code) if code is not None else ''
    if not re.fullmatch(r'(?:[A-Z]{1,8}-[0-9]{1,6}|[0-9]{3,6})',code) or code in list((headers or {}).values())+list((params or {}).values()):
        code = None
    msg = data.get('errorMessage',data.get('message'))
    if isinstance(msg,str):
        # Preserve diagnostic prose, never credential values, URLs, headers or TOTP.
        for v in list((headers or {}).values())+list((params or {}).values()):
            if isinstance(v,str) and v:
                msg = msg.replace(v,'[redacted]')
        if re.search(r'https?://|authorization|access.token|api.secret|\btotp\s*[:=]|\bpin\s*[:=]|cookie',msg,re.I):
            msg = '[redacted broker message]'
        else:
            msg = re.sub(r'[A-Za-z0-9_+/=.-]{16,}|\b[0-9]{6,}\b','[redacted]',msg)
            msg = ' '.join(msg.split())[:240]
    else:
        msg = None
    return {'broker_code':code,'broker_message':msg}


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
    if transport is None:
        raise DhanError('account_route_unavailable')
    try:
        selected = transport.transport() if isinstance(transport,AccountRoute) else transport
        with httpx.Client(timeout=10, trust_env=False, follow_redirects=False, transport=selected) as client:
            r = client.request(method, url, headers=headers, params=params, json=body)
        try:
            data = r.json()
        except ValueError:
            data = None
        details = safe_broker_error(data,headers,params)
        if r.status_code == 429:
            raise DhanError('rate_limited',**details)
        if r.status_code in (401, 403):
            raise DhanError('authentication_or_permission_failed',evidence={'http_status':r.status_code},**details)
        if r.status_code >= 500:
            raise DhanError('broker_unavailable',**details)
        if r.status_code != 200:
            raise DhanError('broker_request_rejected',**details)
        if isinstance(data, dict) and (str(data.get('status', '')).lower() in ('failure','failed','error') or data.get('errorCode') or data.get('errorType')):
            raise DhanError('broker_request_rejected',**details)
        if data is None:
            raise DhanError('unexpected_broker_response')
        return data
    except (httpx.HTTPError, ValueError, TypeError, OSError):
        raise DhanError('broker_connection_failed') from None


def conservative_cnc_cash_cap(data):
    """Upper bound, not proof of settled cash or CNC eligibility (paise).

    Require explicit withdrawal, collateral, sale receivable and payout fields.
    Subtract exclusions even if already reflected: under-sizing is intentional.
    Missing, ambiguous, negative exclusion or nonfinite data fails closed.
    """
    try:
        if not isinstance(data, dict):return None
        a=number(data.get('availabelBalance',data.get('availableBalance')))
        if 'availabelBalance' in data and 'availableBalance' in data and a!=number(data['availableBalance']):return None
        w,c,r,b=(number(data[k]) for k in ('withdrawableBalance','collateralAmount','receiveableAmount','blockedPayoutAmount'))
        if min(c,r,b)<0:return None
        return int((max(Decimal(0),min(w,a-c-r-b))*100).to_integral_value(rounding=ROUND_FLOOR))
    except (DhanError,KeyError,TypeError,ValueError,ArithmeticError):
        return None


class DhanReader:
    """Fixed broker endpoints; no order submission/modification/cancellation methods."""
    def __init__(self, config, transport=None, *, store=None):
        self.store = store
        if isinstance(transport,AccountRoute):
            transport.check_identity(config)
        self.client_id = config['client_id']
        self.token = config.get('access_token')
        self.transport = transport
        if not isinstance(self.token, str) or not self.token:
            raise DhanError('token_missing')
        self._verified = False

    def _read(self, method, path, body=None):
        allowed={('GET','/fundlimit'),('GET','/profile'),('GET','/holdings'),('GET','/positions'),('GET','/orders'),('GET','/trades'),('POST','/marketfeed/ltp'),('POST','/marketfeed/quote')}
        if (method,path) not in allowed:
            raise DhanError('read_only_endpoint_required')
        def read():
            return request(method, API+path, headers={'access-token':self.token, 'client-id':self.client_id},
                           body=body, transport=self.transport)
        try:
            return read()
        except DhanError as exc:
            if self.store is None or not (exc.evidence.get('http_status')==401 or exc.broker_code=='DH-901'):
                raise
            self._verified=False
            token=recover_read_token(self.store,self.client_id,self.token,self.transport)
            if not token:raise
            self.token=token
            if path not in ('/profile','/fundlimit'):
                profile=request('GET',API+'/profile',headers={'access-token':self.token,'client-id':self.client_id},transport=self.transport)
                if not isinstance(profile,dict) or str(profile.get('dhanClientId',''))!=self.client_id:
                    raise DhanError('account_identity_mismatch')
                self._verified=True
            return read()  # one retry, never recurse or retry mutations

    def funds(self):
        self._verified = False
        data = self._read('GET','/fundlimit')
        if not isinstance(data,dict) or str(data.get('dhanClientId','')) != self.client_id:
            raise DhanError('account_identity_mismatch')
        # Identity evidence is independent of cash parsing. A malformed balance
        # must not masquerade as zero cash or prevent an independently verified SELL.
        self._verified = True
        available = number(data.get('availabelBalance',data.get('availableBalance')))
        # Broker trading balance may include collateral. Never label it as
        # actual Trinity equity or assume that it is fully funded CNC cash.
        result = {'available_trading_balance':str(available),
                'withdrawable_balance':str(number(data['withdrawableBalance'])) if data.get('withdrawableBalance') is not None else None,
                'collateral_amount':str(number(data['collateralAmount'])) if data.get('collateralAmount') is not None else None,
                'cnc_cash_cap_paise':conservative_cnc_cash_cap(data)}

        self._verified = True
        return result

    def read_only_snapshot(self, ids=()):
        """Account-bound observations, not a normalized ownership proof.

        Never persist or log raw broker records here. Per-component failure is
        explicit; a cross-account response invalidates the entire observation.
        """
        self._verified=False
        self.verify_identity()
        out={}
        calls={'funds':self.funds,'holdings':self.holdings,'positions':self.positions}
        if ids:calls['quotes']=lambda:self.quote_snapshot(ids)
        for name,fetch in calls.items():
            try:
                value=fetch()
                out[name]={'value':value,'received_at':datetime.now(timezone.utc).isoformat(),'reason':None}
            except DhanError as exc:
                if exc.code=='account_identity_mismatch':raise
                out[name]={'value':None,'received_at':None,'reason':exc.code}
        return out

    def verify_identity(self):
        if not self._verified:
            data=self._read('GET','/profile')
            if not isinstance(data,dict) or str(data.get('dhanClientId',''))!=self.client_id:
                raise DhanError('account_identity_mismatch')
            self._verified=True

    def holdings(self):
        self.verify_identity()
        try:
            rows = self._read('GET','/holdings')
        except DhanError as exc:
            # Dhan can encode an empty delivery book as an HTTP 5xx.
            # Only accept the exact observed code and message, after identity
            # verification. Never normalize unrelated outages or auth errors.
            if (exc.code == 'broker_unavailable'
                    and exc.broker_code == 'DH-1111'
                    and (exc.broker_message or '').strip().casefold() == 'no holdings available'):
                return []
            raise
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            raise DhanError('unexpected_broker_response')
        # Keep raw broker quantities and segments; ownership is NOT inferred here.
        if any(str(row[key]) != self.client_id for row in rows
               for key in ('dhanClientId', 'clientId') if key in row):
            self._verified = False
            raise DhanError('account_identity_mismatch')
        return rows

    def positions(self):
        self.verify_identity()
        rows = self._read('GET','/positions')
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            raise DhanError('unexpected_broker_response')
        if any(str(row[key]) != self.client_id for row in rows
               for key in ('dhanClientId', 'clientId') if key in row):
            self._verified = False
            raise DhanError('account_identity_mismatch')
        return rows

    def _book(self, path):
        self.verify_identity()
        rows=self._read('GET',path)
        if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):
            raise DhanError('unexpected_broker_response')
        if any(str(r.get('dhanClientId',''))!=self.client_id or
               ('clientId' in r and str(r['clientId'])!=self.client_id) for r in rows):
            self._verified=False
            raise DhanError('account_identity_mismatch')
        return rows

    def orders(self):
        return self._book('/orders')

    def trades(self):
        return self._book('/trades')

    def ltp(self, ids):
        if not ids or len(ids)>1000 or any(type(i) is not int or i<=0 for i in ids):
            raise DhanError('invalid_security_ids')
        self.verify_identity()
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

    def quote_snapshot(self, ids):
        """Read-only full quote; keep broker last-trade time separate from receipt."""
        if not ids or len(ids)>1000 or any(type(i) is not int or i<=0 for i in ids):
            raise DhanError('invalid_security_ids')
        self.verify_identity()
        ids=list(dict.fromkeys(ids))
        response=self._read('POST','/marketfeed/quote',{'NSE_EQ':ids})
        received=datetime.now(timezone.utc).isoformat()
        try:
            if response['status']!='success':
                raise DhanError('quote_unavailable')
            rows=response['data']['NSE_EQ']
            if not isinstance(rows,dict):
                raise TypeError
            # A missing/malformed instrument is omitted, not filled from another source.
            out={}
            for i in ids:
                row=rows.get(str(i))
                if not isinstance(row,dict):
                    continue
                try:
                    value=number(row.get('last_price'))
                    stamp=row.get('last_trade_time')
                    if value>0 and isinstance(stamp,str) and stamp:
                        clean={'last_price':str(value),'last_trade_time':stamp}
                        if row.get('upper_circuit_limit') is not None:
                            cap=number(row['upper_circuit_limit'])
                            if cap<=0:continue
                            clean['upper_circuit_limit']=str(cap)
                        out[str(i)]=clean
                except DhanError:
                    continue
            return {'segment':'NSE_EQ','quotes':out,'received_at':received}
        except (KeyError,TypeError):
            raise DhanError('quote_unavailable') from None



def whole(value, *, signed=False):
    """Broker whole-share fields; never coerce floats, booleans or fractions."""
    if type(value) is int:n=value
    elif isinstance(value,str) and re.fullmatch(r'-?[0-9]{1,15}',value):n=int(value)
    else:raise ValueError('Invalid broker quantity')
    if (not signed and n<0) or abs(n)>2**53-1:raise ValueError('Invalid broker quantity')
    return n


def matched_symbol(row, instruments, *, holding=False):
    """Exact master ID + symbol match; no fuzzy or cross-exchange match."""
    if holding:
        if row.get('exchange') not in ('NSE','ALL','NSE_EQ'):return None
    elif row.get('exchangeSegment')!='NSE_EQ':return None
    symbol=row.get('tradingSymbol');inst=instruments.get(symbol)
    if inst is None:return None
    if inst.exchange_segment!='NSE_EQ' or str(row.get('securityId'))!=str(inst.security_id):
        raise ValueError('Broker instrument mismatch')
    return symbol


def normalize_delivery(holdings, positions, instruments):
    """Conservative lower bound on eligible delivery, plus prior holding totals.

    Holdings are the prior-session demat/T1 book per the documented API. Subtract
    today's gross CNC sells once from the settled quantity; positive intraday
    buys never increase sellable delivery. Independently cap by available minus
    T1 and collateral. Return the already-net convention, movement=0, so the
    PortfolioJournal cannot subtract the movement again. Real field semantics
    still require staging verification. Ambiguous rows withhold the symbol.
    """
    if not isinstance(holdings,list) or not isinstance(positions,list):
        raise ValueError('Holdings and positions evidence required')
    held={};moves={};bad=set()
    for r in holdings:
        s=r.get('tradingSymbol')
        if s not in instruments:continue
        try:
            if matched_symbol(r,instruments,holding=True)!=s or s in held:raise ValueError
            dp,t1,available,collateral,total=(whole(r[k]) for k in ('dpQty','t1Qty','availableQty','collateralQty','totalQty'))
            if total!=dp+t1 or available>total or collateral>dp:raise ValueError
            held[s]=(dp,t1,available,collateral,total)
        except (KeyError,TypeError,ValueError):bad.add(s)
    for r in positions:
        s=r.get('tradingSymbol')
        if s not in instruments:continue
        try:
            # A non-CNC or cross-exchange position in this symbol makes
            # attribution ambiguous; do not silently assume it is unrelated.
            if matched_symbol(r,instruments)!=s or r.get('productType')!='CNC' or s in moves:raise ValueError
            buys,sells=whole(r['dayBuyQty']),whole(r['daySellQty'])
            net=whole(r['netQty'],signed=True)
            if net!=buys-sells:raise ValueError
            if whole(r.get('carryForwardBuyQty',0)) or whole(r.get('carryForwardSellQty',0)):raise ValueError
            moves[s]=(buys,sells)
        except (KeyError,TypeError,ValueError):bad.add(s)
    delivery={};totals={}
    for s,(dp,t1,available,collateral,total) in held.items():
        if s in bad:continue
        buys,sells=moves.get(s,(0,0))
        if total+buys<sells:continue
        eligible=max(0,min(dp-collateral-sells,available-t1))
        delivery[s]={'settled':eligible,'movement':0,'blocked':0,'basis':'net'}
        totals[s]=total+buys-sells
    return delivery,totals


BROKER_TERMINAL={'TRADED','CANCELLED','EXPIRED','REJECTED'}


def external_commitments(rows, known, instruments, sectors, fee_reserve):
    """Exclude exact journal-owned orders, reserve every other pending BUY.

    Unpriced/unsupported BUY exposure makes eligible cash unknown. Unrelated
    personal orders do not consume Trinity slots, but their cash is reserved.
    An unknown status is potentially open; malformed relevant evidence fails.
    """
    by_corr={r['correlation']:r for r in known};by_id={r['order_id']:r for r in known if r.get('order_id')}
    buys={};sells=set();reserved=0;cash_known=True;seen=set()
    for row in rows:
        oid=row.get('orderId');corr=row.get('correlationId')
        if not isinstance(oid,str) or not oid or oid in seen:raise ValueError('Ambiguous order book')
        seen.add(oid);old=by_id.get(oid) or by_corr.get(corr)
        qty=whole(row['quantity']);filled=whole(row['filledQty']);status=row.get('orderStatus')
        if not qty or filled>qty or (status=='TRADED' and filled!=qty) or (status=='REJECTED' and filled):
            raise ValueError('Inconsistent broker order quantities')
        if old is not None:
            # Exclude only the exact committed journal action. A conflicting
            # broker match is not eligible evidence for either side.
            if (str(row.get('dhanClientId'))!=old['client_id'] or corr!=old['correlation'] or
                old.get('order_id') not in (None,oid) or str(row.get('securityId'))!=str(old['security_id']) or
                row.get('transactionType')!=old['side'] or whole(row.get('quantity'))!=old['quantity'] or
                row.get('productType')!='CNC' or row.get('exchangeSegment')!='NSE_EQ' or row.get('validity')!='DAY' or
                row.get('orderType')!=old.get('order_type','LIMIT')):
                raise ValueError('Broker order conflicts with journal')
            if old['state'] in ('FILLED','CANCELLED','EXPIRED','REJECTED') and (status not in BROKER_TERMINAL or filled!=old['filled']):
                raise ValueError('Terminal journal order conflicts with broker')
            continue
        if row.get('orderStatus') in BROKER_TERMINAL:continue
        side=row.get('transactionType');symbol=row.get('tradingSymbol')
        if side not in ('BUY','SELL') or not isinstance(symbol,str) or not symbol:raise ValueError('Unknown open order identity')
        if row.get('exchangeSegment')=='NSE_EQ':
            by_security=[s for s,inst in instruments.items() if str(inst.security_id)==str(row.get('securityId'))]
            if by_security and by_security!=[symbol] or symbol in instruments and matched_symbol(row,instruments)!=symbol:
                raise ValueError('Open order instrument mismatch')
        if symbol in instruments:
            # Block a matching symbol even if the external order uses another
            # equity segment. Never treat the external order as ours.
            if side=='BUY':buys[symbol]=sectors[symbol]
            else:sells.add(symbol)
        if side=='BUY':
            try:
                qty=whole(row['quantity']);filled=whole(row['filledQty'])
                if filled>qty:raise ValueError
                remaining=qty-filled
                if row.get('remainingQuantity') is not None and whole(row['remainingQuantity'])!=remaining:raise ValueError
                if not remaining:continue
                price=number(row['price'])*100
                if row.get('orderType')!='LIMIT' or row.get('exchangeSegment')!='NSE_EQ' or row.get('productType')!='CNC' or price<=0 or price!=price.to_integral_value():raise ValueError
                sid=whole(row['securityId']);p=int(price)
                reserved+=remaining*p+fee_reserve('BUY',sid,remaining,p)
            except (KeyError,TypeError,ValueError,DhanError,ArithmeticError):cash_known=False
    return buys,sells,reserved,cash_known

def token_expiry(config):
    """Display-only JWT expiry or explicit timezone-aware broker expiry.

    Decoding is not signature verification and must never authorize orders.
    Unknown or malformed metadata stays unknown.
    """
    token = config.get('access_token')
    if not isinstance(token, str) or not token:
        return None
    try:
        parts = token.split('.')
        if len(parts) == 3 and len(parts[1]) <= 65536:
            data = json.loads(base64.urlsafe_b64decode(parts[1] + '=' * (-len(parts[1]) % 4)))
            exp = data.get('exp') if isinstance(data, dict) else None
            if type(exp) in (int, float):
                return datetime.fromtimestamp(exp, timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    try:
        exp = datetime.fromisoformat(config.get('expiry_time'))
        if exp.tzinfo is not None and exp.utcoffset() is not None:
            return exp.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None


def obtain_token(config, transport=None, *, now=None, adjacent_retry=True):
    """One adjacent-window retry on explicit Invalid TOTP; never retry ambiguous auth."""
    if isinstance(transport,AccountRoute):
        transport.check_identity(config)
    client_id = config['client_id']
    if config.get('pin') and config.get('totp_secret'):
        current=time.time() if now is None else now
        def issue(at):
            return request('POST', AUTH, params={'dhanClientId':client_id,'pin':config['pin'],
                    'totp':totp(config['totp_secret'],at)}, transport=transport)
        try:
            data=issue(current)
        except DhanError as exc:
            if not adjacent_retry or exc.code not in ('broker_request_rejected','authentication_or_permission_failed') or not re.fullmatch(r'invalid totp[.!]?',(exc.broker_message or '').strip(),re.I):
                raise
            data=issue(current+(-30 if current%30<15 else 30))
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


def recover_read_token(store, client_id, rejected_token, transport):
    """One on-demand TOTP attempt, durably throttled per rejected-token digest."""
    with store.credential_lock():
        current=credentials(store)
        if current['client_id']!=client_id or not (current.get('pin') and current.get('totp_secret')):
            return None
        if isinstance(transport,AccountRoute) and routed(store,current,None)!=transport:
            return None  # setup changed during the read
        token=current.get('access_token')
        if token!=rejected_token:
            return token  # another worker already renewed
        digest=hashlib.sha256(rejected_token.encode()).hexdigest()
        now=time.time()
        with store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS token_recovery (digest TEXT PRIMARY KEY, attempted REAL NOT NULL)')
            row=db.execute('SELECT attempted FROM token_recovery WHERE digest=?',(digest,)).fetchone()
            if row and now-row[0]<120:return None
            db.execute('INSERT OR REPLACE INTO token_recovery VALUES (?,?)',(digest,now))
            db.execute('DELETE FROM token_recovery WHERE attempted<?',(now-86400,))
        route=routed(store,current,transport)
        if isinstance(route,AccountRoute):route.observation()
        new=obtain_token(current,route,adjacent_retry=False)
        store.save_credentials(json.dumps(new).encode())
        return new['access_token']


def profile_expiry(reader, config):
    """JWT first; otherwise only an identity-matched, parseable profile value."""
    jwt=token_expiry({'access_token':config.get('access_token')})
    if jwt:return jwt
    try:
        data=reader._read('GET','/profile')
        if not isinstance(data,dict) or str(data.get('dhanClientId',''))!=reader.client_id:
            raise DhanError('account_identity_mismatch')
        raw=data.get('tokenValidity')
        value=token_expiry({'access_token':reader.token,'expiry_time':raw})
        if value:return value
        # Dhan profile returns DD/MM/YYYY HH:MM in Indian market time.
        try:
            return datetime.strptime(raw,'%d/%m/%Y %H:%M').replace(tzinfo=ZoneInfo('Asia/Kolkata')).astimezone(timezone.utc).isoformat()
        except (ValueError,TypeError):
            return token_expiry(config) if config.get('access_token')==reader.token else None
    except DhanError as exc:
        if exc.code=='account_identity_mismatch':raise
        return token_expiry(config) if config.get('access_token')==reader.token else None


def refresh_token(store, transport=None, *, observe=True):
    """Serialize renewal per account; never use the peer's token or route."""
    with store.credential_lock():
        old = credentials(store)
        route = routed(store,old,transport)
        evidence = {}
        try:
            new = obtain_token(old,route)
            # A newly issued token must survive a transient funds failure.
            store.save_credentials(json.dumps(new).encode())
            evidence['token_issued'] = True
            if observe and isinstance(route,AccountRoute):
                try:
                    evidence.update(route.observation())
                except DhanError as exc:
                    evidence.update(exc.evidence)
                    evidence['egress_warning']=exc.code
                    if exc.code!='egress_observation_failed':
                        raise
            reader=DhanReader(new,route)
            evidence['funds']=reader.funds()
            evidence['funds_identity_verified'] = True
            expiry=profile_expiry(reader,new)
            if expiry:
                new['expiry_time']=expiry
                store.save_credentials(json.dumps(new).encode())
            return {'connected':True,'expiry_time':expiry,**evidence}
        except DhanError as exc:
            exc.evidence.update(evidence)
            raise


def reader_for_account(store, transport=None):
    config = credentials(store)
    return DhanReader(config,routed(store,config,transport),store=store)


def test_connection(store,transport=None):
    config = credentials(store)
    route = routed(store,config,transport)
    evidence = route.observation() if isinstance(route,AccountRoute) else {}
    try:
        if not config.get('access_token'):
            refresh_token(store,route,observe=False)
            config = credentials(store)
        reader = DhanReader(config,route,store=store)
        funds = reader.funds()
        evidence['funds_identity_verified'] = True
        holdings = reader.holdings()
        config=credentials(store)
        expiry=profile_expiry(reader,config)
        if expiry:
            with store.credential_lock():
                latest=credentials(store)
                if latest.get('access_token')==reader.token and latest['client_id']==reader.client_id:
                    latest['expiry_time']=expiry
                    store.save_credentials(json.dumps(latest).encode())
        return {'connected':True,'checked_at':datetime.now(timezone.utc).isoformat(),'funds':funds,
                'holding_count':len(holdings),'expiry_time':expiry,**evidence}
    except DhanError as exc:
        if exc.code=='account_identity_mismatch':
            evidence['funds_identity_verified']=False
        exc.evidence.update({k:v for k,v in evidence.items() if v is not None or k not in exc.evidence})
        raise
