"""Exact NSE cash equity symbol resolution and atomic public master refresh."""
from contextlib import contextmanager
import csv
import fcntl
import hashlib
import io
import os
import re
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path

import httpx

MASTER_URL = 'https://images.dhan.co/api-data/api-scrip-master.csv'
MAX_BYTES = 128 * 1024 * 1024
FIELDS = {'SEM_EXM_EXCH_ID','SEM_SEGMENT','SEM_SMST_SECURITY_ID','SEM_INSTRUMENT_NAME',
          'SEM_TRADING_SYMBOL','SEM_TICK_SIZE','SEM_SERIES','SEM_LOT_UNITS'}


@dataclass(frozen=True)
class Instrument:
    symbol: str
    security_id: int
    tick_size: Decimal
    exchange_segment: str = 'NSE_EQ'


def parse_master(text):
    reader = csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
    if not FIELDS.issubset(reader.fieldnames or []):
        raise ValueError('Unexpected instrument master columns')
    matches = {}
    for row in reader:
        if (row['SEM_EXM_EXCH_ID'],row['SEM_SEGMENT'],row['SEM_INSTRUMENT_NAME'],row['SEM_SERIES']) != ('NSE','E','EQUITY','EQ'):
            continue
        symbol = row['SEM_TRADING_SYMBOL'].strip().upper()
        try:
            i = int(row['SEM_SMST_SECURITY_ID'])
            tick = Decimal(row['SEM_TICK_SIZE']) / 100  # Dhan master tick size is in paise
            lot = Decimal(row['SEM_LOT_UNITS'])
            if not symbol or i<=0 or not tick.is_finite() or tick<=0 or lot!=1:
                raise ValueError
        except (ValueError,InvalidOperation,TypeError,AttributeError):
            raise ValueError('Invalid cash equity instrument') from None
        matches.setdefault(symbol,set()).add(Instrument(symbol,i,tick))
    if not matches:
        raise ValueError('No NSE EQ instruments in master')
    return matches


def resolve(master, symbol):
    candidates = master.get(symbol.strip().upper(),set())
    if len(candidates)!=1:
        raise ValueError('Unknown or ambiguous NSE EQ symbol')
    return next(iter(candidates))


def tick_price(value, tick_size, side):
    """Round marketable limit outward using the actual tick, not decimal places."""
    try:
        price,tick = Decimal(str(value)),Decimal(str(tick_size))
    except (InvalidOperation,ValueError,TypeError):
        raise ValueError('Invalid limit price or tick') from None
    if not price.is_finite() or not tick.is_finite() or price<=0 or tick<=0 or side not in ('BUY','SELL'):
        raise ValueError('Invalid limit price or tick')
    rounded=(price/tick).to_integral_value(rounding=ROUND_CEILING if side=='BUY' else ROUND_FLOOR)*tick
    if rounded<=0:
        raise ValueError('Limit price rounds to zero')
    return format(rounded,'f')


def validate_tick_price(value, tick_size):
    try:
        price,tick = Decimal(str(value)),Decimal(str(tick_size))
    except (InvalidOperation,ValueError,TypeError):
        raise ValueError('Invalid limit price or tick') from None
    if not price.is_finite() or not tick.is_finite() or price<=0 or tick<=0 or price%tick!=0:
        raise ValueError('Invalid off-grid limit price')
    return format(price,'f')


def load_master(path):
    return parse_master(Path(path).read_text(encoding='utf-8-sig'))


@contextmanager
def _master_lock(path, *, shared=False):
    """Coordinate concurrent instrument master readers (LOCK_SH) and writers (LOCK_EX)."""
    lock_path = Path(path).with_name(Path(path).name + '.lock')
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        os.chmod(lock_path, 0o600)
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        try:
            yield lock_path
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _fsync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_temp(directory, data, *, text=False):
    fd, name = tempfile.mkstemp(dir=directory)
    try:
        mode = 'w' if text else 'wb'
        kwargs = {'encoding': 'ascii'} if text else {}
        with os.fdopen(fd, mode, **kwargs) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        if os.path.exists(name):
            os.unlink(name)
        raise
    return name


def refresh_master(path, transport=None, *, publish_digest=True):
    """Download, validate, and publish the instrument master (and digest by default) under LOCK_EX."""
    path = Path(path)
    with httpx.Client(timeout=60,trust_env=False,follow_redirects=False,transport=transport) as client:
        with client.stream('GET',MASTER_URL) as r:
            r.raise_for_status()
            raw = bytearray()
            for chunk in r.iter_bytes():
                raw.extend(chunk)
                if len(raw)>MAX_BYTES:
                    raise ValueError('Instrument master too large')
    index = parse_master(raw.decode('utf-8-sig'))
    if len(index)<100:
        raise ValueError('Incomplete instrument master')
    digest = hashlib.sha256(raw).hexdigest()
    sidecar = path.with_suffix('.sha256')
    with _master_lock(path, shared=False):
        csv_tmp = _write_temp(path.parent, raw)
        sha_tmp = None
        try:
            if publish_digest:
                sha_tmp = _write_temp(path.parent, digest + '\n', text=True)
            os.replace(csv_tmp, path)
            if publish_digest:
                os.replace(sha_tmp, sidecar)
            _fsync_dir(path.parent)
        finally:
            if os.path.exists(csv_tmp):
                os.unlink(csv_tmp)
            if sha_tmp is not None and os.path.exists(sha_tmp):
                os.unlink(sha_tmp)
    return len(index)


def publish_master_digest(path, expected=None):
    """Publish integrity metadata for the private, validated local master.

    Only an independently reviewed seed or the official refresh caller uses
    this function. A crash between CSV replacement and digest replacement
    leaves a mismatch, never silently accepts arbitrary local changes.
    """
    from .account_store import _check_file
    path = Path(path)
    sidecar = path.with_suffix('.sha256')
    with _master_lock(path, shared=False):
        _check_file(path)
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if expected is not None and digest != expected:
            raise ValueError('Reviewed instrument master checksum mismatch')
        if len(parse_master(raw.decode('utf-8-sig'))) < 100:
            raise ValueError('Incomplete instrument master')
        sha_tmp = _write_temp(path.parent, digest + '\n', text=True)
        try:
            os.replace(sha_tmp, sidecar)
            _fsync_dir(path.parent)
        finally:
            if os.path.exists(sha_tmp):
                os.unlink(sha_tmp)
    return digest


def managed_master(path):
    """Read one private CSV snapshot and its published digest; fail on mismatch."""
    from .account_store import _check_file
    path = Path(path)
    sidecar = path.with_suffix('.sha256')
    with _master_lock(path, shared=True):
        _check_file(path)
        _check_file(sidecar)
        expected = sidecar.read_text(encoding='ascii').strip()
        raw = path.read_bytes()
    if not re.fullmatch(r'[a-f0-9]{64}', expected) or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('Managed instrument master checksum mismatch')
    result = parse_master(raw.decode('utf-8-sig'))
    if len(result) < 100:
        raise ValueError('Incomplete instrument master')
    return result
