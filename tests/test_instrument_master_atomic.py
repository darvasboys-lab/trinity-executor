"""Regression tests for flock-synchronized atomic instrument master publication."""
import fcntl
from hashlib import sha256
import os
import threading
import time
from unittest.mock import patch

import httpx
import pytest

from executor.instruments import managed_master, publish_master_digest, refresh_master

HEADER = (
    'SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,'
    'SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_SERIES,SEM_LOT_UNITS\n'
)


def _sample_csv(prefix='SYM', count=100):
    return HEADER + ''.join(
        f'NSE,E,{i},EQUITY,{prefix}{i},5,EQ,1\n' for i in range(1, count + 1)
    )


def test_refresh_master_default_always_publishes_digest(tmp_path):
    master = tmp_path / 'scrip_master.csv'
    sidecar = tmp_path / 'scrip_master.sha256'
    csv_v1 = _sample_csv('OLD', 105)
    csv_v2 = _sample_csv('NEW', 110)

    # Default call (no publish_digest kwarg) must publish both CSV and .sha256.
    count1 = refresh_master(
        master,
        httpx.MockTransport(lambda req: httpx.Response(200, text=csv_v1)),
    )
    assert count1 == 105
    assert sidecar.read_text(encoding='ascii').strip() == sha256(csv_v1.encode()).hexdigest()
    loaded1 = managed_master(master)
    assert 'OLD1' in loaded1 and len(loaded1) == 105

    count2 = refresh_master(
        master,
        httpx.MockTransport(lambda req: httpx.Response(200, text=csv_v2)),
    )
    assert count2 == 110
    assert sidecar.read_text(encoding='ascii').strip() == sha256(csv_v2.encode()).hexdigest()
    loaded2 = managed_master(master)
    assert 'NEW1' in loaded2 and 'OLD1' not in loaded2


def test_refresh_master_invalid_download_preserves_existing_pair(tmp_path):
    master = tmp_path / 'scrip_master.csv'
    sidecar = tmp_path / 'scrip_master.sha256'
    csv_v1 = _sample_csv('KEEP', 100)

    refresh_master(
        master,
        httpx.MockTransport(lambda req: httpx.Response(200, text=csv_v1)),
    )
    digest_v1 = sidecar.read_text(encoding='ascii')

    for bad_body in ('not a csv', _sample_csv('SMALL', 10)):
        with pytest.raises(ValueError):
            refresh_master(
                master,
                httpx.MockTransport(lambda req, b=bad_body: httpx.Response(200, text=b)),
            )
    assert master.read_text(encoding='utf-8-sig') == csv_v1
    assert sidecar.read_text(encoding='ascii') == digest_v1
    assert 'KEEP1' in managed_master(master)


def test_refresh_master_interrupted_sidecar_replace_fails_safely(tmp_path):
    master = tmp_path / 'scrip_master.csv'
    sidecar = tmp_path / 'scrip_master.sha256'
    csv_v1 = _sample_csv('V1S', 100)
    csv_v2 = _sample_csv('V2S', 102)

    refresh_master(
        master,
        httpx.MockTransport(lambda req: httpx.Response(200, text=csv_v1)),
    )
    real_replace = os.replace

    def fail_on_sidecar(src, dst):
        if str(dst) == str(sidecar):
            raise OSError('Simulated crash before sidecar replace')
        return real_replace(src, dst)

    with patch('executor.instruments.os.replace', side_effect=fail_on_sidecar):
        with pytest.raises(OSError, match='Simulated crash'):
            refresh_master(
                master,
                httpx.MockTransport(lambda req: httpx.Response(200, text=csv_v2)),
            )

    names = {p.name for p in tmp_path.iterdir()}
    assert names == {'scrip_master.csv', 'scrip_master.sha256', 'scrip_master.csv.lock'}
    with pytest.raises(ValueError, match='checksum mismatch'):
        managed_master(master)
    publish_master_digest(master)
    assert 'V2S1' in managed_master(master)


def test_managed_master_waits_for_writer_lock(tmp_path):
    master = tmp_path / 'scrip_master.csv'
    csv_v1 = _sample_csv('LCK', 100)
    refresh_master(
        master,
        httpx.MockTransport(lambda req: httpx.Response(200, text=csv_v1)),
    )
    lock_path = tmp_path / 'scrip_master.csv.lock'
    entered = threading.Event()
    finished = threading.Event()
    result = {}

    def reader():
        entered.set()
        result['data'] = managed_master(master)
        finished.set()

    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        thread = threading.Thread(target=reader)
        thread.start()
        assert entered.wait(timeout=2)
        time.sleep(0.15)
        assert not finished.is_set(), 'Reader must block while writer holds LOCK_EX'
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    assert finished.wait(timeout=3)
    thread.join(timeout=2)
    assert 'LCK1' in result['data']
