"""Protected systemd unit backups must use narrowly scoped sudo."""
from pathlib import Path
import pytest
from scripts import install_production_scheduler as installer


def test_protected_units_backed_up_without_unprivileged_read(tmp_path,monkeypatch):
    name='trinity-executor-prepare.service'
    old=tmp_path/name;old.write_text('protected');old.chmod(0o000)
    calls=[]
    monkeypatch.setattr(installer,'output',lambda *args: (calls.append(args) or '/var/backups/trinity-executor-scheduler.fixture'))
    monkeypatch.setattr(installer,'run',lambda *args:calls.append(args))
    assert installer.backup_units([name,'trinity-executor-execute.timer'],unit_dir=tmp_path)==Path('/var/backups/trinity-executor-scheduler.fixture')
    assert calls==[
        ('sudo','mktemp','-d','/var/backups/trinity-executor-scheduler.XXXXXXXX'),
        ('sudo','cp','--preserve=mode,ownership,timestamps','--',str(old),'/var/backups/trinity-executor-scheduler.fixture/'+name)]
    assert old.stat().st_mode & 0o777==0


def test_backup_refuses_symlink_and_unrelated_unit(tmp_path,monkeypatch):
    monkeypatch.setattr(installer,'output',lambda *args:pytest.fail('No privileged call expected'))
    (tmp_path/'trinity-executor-prepare.service').symlink_to(tmp_path/'missing')
    with pytest.raises(ValueError):installer.backup_units(['trinity-executor-prepare.service'],unit_dir=tmp_path)
    with pytest.raises(ValueError):installer.backup_units(['trinity-telegram.service'],unit_dir=tmp_path)
