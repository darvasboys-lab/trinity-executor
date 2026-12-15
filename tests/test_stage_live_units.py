from hashlib import sha256
import pytest
from scripts.stage_live_units import render_units

def test_stage_units_are_explicit_and_disabled(tmp_path):
    root=tmp_path/'executor';(root/'data').mkdir(parents=True)
    master=root/'data/scrip_master.csv';master.write_bytes(b'reviewed-master')
    calendar=root/'2026.json';calendar.write_bytes(b'reviewed-calendar')
    digest=lambda p:sha256(p.read_bytes()).hexdigest()
    args=dict(root=root,active_app=tmp_path/'v2/current/app',accounts=tmp_path/'v2/accounts',
              auth_dir=tmp_path/'v2/auth',private_env=tmp_path/'bot.env',
              calendars=[(calendar,digest(calendar))],master_hash=digest(master),
              trade_timezone='Asia/Kolkata',user='fixture',send_private=True)
    units=render_units(**args)
    assert len(units)==6
    for job,t in [('execute','15:20:00'),('cutoff','15:25:00'),('reconcile','15:30:00')]:
        service=units[f'trinity-executor-{job}.service']
        timer=units[f'trinity-executor-{job}.timer']
        assert 'Persistent=false' in timer and t+' Asia/Kolkata' in timer
        assert '--calendar-sha256 '+digest(calendar) in service and '--trade-timezone Asia/Kolkata' in service
        assert '--send-private' in service and '$TRINITY_' not in service
    assert '--master-sha256 '+digest(master) in units['trinity-executor-execute.service']
    with pytest.raises(ValueError):render_units(**{**args,'master_hash':'0'*64})
    with pytest.raises(ValueError):render_units(**{**args,'trade_timezone':'unverified'})


def test_full_scheduler_managed_master(tmp_path):
    root=tmp_path/'executor';(root/'data').mkdir(parents=True)
    master=root/'data/scrip_master.csv';master.write_bytes(b'master')
    cal=root/'2026.json';cal.write_bytes(b'calendar')
    digest=lambda p:sha256(p.read_bytes()).hexdigest()
    units=render_units(root=root,active_app=tmp_path/'v2/current/app',accounts=tmp_path/'v2/accounts',
        auth_dir=tmp_path/'v2/auth',private_env=tmp_path/'bot.env',calendars=[(cal,digest(cal))],
        master_hash=digest(master),trade_timezone='Asia/Kolkata',user='fixture',send_private=True,
        jobs=('prepare','execute','cutoff','reconcile','maintenance'),managed_master=True,scheduled_test_noop=True)
    assert len(units)==10
    for job in ('prepare','execute','maintenance'):
        service=units[f'trinity-executor-{job}.service']
        assert '--managed-master' in service and '--master-sha256' not in service
    for job in ('execute','cutoff'):
        assert '--scheduled-test-noop' in units[f'trinity-executor-{job}.service']
    assert '--scheduled-test-noop' not in units['trinity-executor-reconcile.service']


def test_managed_master_rejects_unpublished_changes(tmp_path):
    from executor.instruments import publish_master_digest,managed_master
    master=tmp_path/'scrip_master.csv'
    header='SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_SERIES,SEM_LOT_UNITS\n'
    data=header+''.join(f'NSE,E,{i},EQUITY,SYM{i},5,EQ,1\n' for i in range(1,101))
    master.write_text(data);master.chmod(0o600)
    with pytest.raises(ValueError):publish_master_digest(master,'0'*64)
    publish_master_digest(master,sha256(master.read_bytes()).hexdigest())
    assert len(managed_master(master))==100
    master.write_text(data.replace('SYM1,','NEW1,'))
    with pytest.raises(ValueError):managed_master(master)
    publish_master_digest(master)
    assert 'NEW1' in managed_master(master)
