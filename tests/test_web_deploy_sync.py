"""Offline regression of the static alias deployment check (no sudo/network)."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

SCRIPT=Path(__file__).resolve().parents[1]/'scripts'/'sync_executor_web.sh'


@pytest.fixture
def staged(tmp_path):
    app=tmp_path/'app';app.mkdir()
    (app/'scripts').mkdir();shutil.copyfile(SCRIPT,app/'scripts'/SCRIPT.name)
    (app/'web').mkdir()
    destination=tmp_path/'static';destination.mkdir()
    for name in ('index.html','executor.css','executor.js'):
        (app/'web'/name).write_text('new '+name)
        (destination/name).write_text('new '+name)
    def git(*args):
        return subprocess.check_output(['git','-C',str(app),*args],text=True).strip()
    git('init','-q');git('add','.');git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','-qm','fixture')
    sha=git('rev-parse','HEAD')
    bin_dir=tmp_path/'bin';bin_dir.mkdir()
    sudo=bin_dir/'sudo'
    sudo.write_text('#!/bin/sh\nif [ "$1" = nginx ]; then printf "%s\\n" "$FIXTURE_NGINX"; else exec "$@"; fi\n')
    sudo.chmod(0o700)
    config=f'location ^~ /executor/ {{\n alias {destination}/;\n}}\n'
    def check(extra='',revision=sha):
        env={**os.environ,'PATH':str(bin_dir)+os.pathsep+os.environ['PATH'],'FIXTURE_NGINX':config+extra}
        return subprocess.run(['bash',str(app/'scripts'/SCRIPT.name),'--check',revision],env=env,capture_output=True,text=True)
    return destination,check


def test_static_alias_check_detects_stale_assets(staged):
    destination,check=staged
    assert check().returncode==0
    (destination/'executor.js').write_text('old')
    result=check()
    assert result.returncode!=0 and 'executor.js: STALE' in result.stdout
    assert (destination/'executor.js').read_text()=='old'


def test_static_alias_check_refuses_ambiguous_alias_and_wrong_release(staged):
    _,check=staged
    assert check('location ^~ /executor/ {\n alias /other/path/;\n}\n').returncode!=0
    assert check(revision='a'*40).returncode!=0
