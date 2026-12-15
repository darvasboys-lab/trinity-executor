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
