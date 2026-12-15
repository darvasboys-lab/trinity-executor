"""Exact NSE cash equity symbol resolution and atomic public master refresh."""
import csv
import io
import os
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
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


def load_master(path):
    return parse_master(Path(path).read_text(encoding='utf-8-sig'))


def refresh_master(path,transport=None):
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
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return len(index)
