"""Cross-language checks against the existing Royal Gold/Telegram signal module."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
from executor.strategy import holding_signal

SOURCE = Path(os.environ.get('TRINITY_PARITY_SOURCE', str(Path(__file__).resolve().parents[2]/'trinity_v2_signal.js')))
NODE = shutil.which('node')


@pytest.mark.parametrize('closes,expected', [
    ([100,107.49],('HOLD',20)),
    ([100,107.50],('HOLD',30)),
    ([100,107.50,103],('HOLD',30)),
    ([100,107.50,103,98],('SELL',30)),
    ([100,107.50,103,98,110],('SELL',30)),
])
def test_royal_gold_signal_parity(closes,expected):
    if not SOURCE.is_file() or not NODE:
        pytest.skip('Existing Trinity JS source or Node not available; set TRINITY_PARITY_SOURCE')
    days=['2026-12-15','2026-12-16','2026-12-17','2026-12-18','2026-12-21'][:len(closes)]
    pairs=[(99,95),(105,98),(105,99),(105,99),(105,99)]
    rows=[[d,c,*pairs[i]] for i,(d,c) in enumerate(zip(days,closes))]
    holding={'symbol':'A','bought':days[0],'price':105,'quantity':1}
    panel={'date':days[-1],'sessions':days,'prices':{'A':{'fresh':True}},'history':{'A':rows}}
    marks={'A':rows[-1][1:]}
    py=holding_signal(holding,panel,days,marks)
    js=json.loads(subprocess.check_output([NODE,'-e',"const fs=require('fs'),s=require(process.argv[1]);const x=JSON.parse(fs.readFileSync(0,'utf8'));process.stdout.write(JSON.stringify(s.signal(x.h,x.p,true)));",str(SOURCE.resolve())],input=json.dumps({'h':holding,'p':panel}),text=True))
    assert (py['action'],py['active_ema'])==(js['label'],js['ema'])==expected
    assert py.get('break_date')==js.get('breakDate')
    assert py.get('activation_date')==js.get('activation')
    assert py.get('purchase_close')==js.get('entry')==100


@pytest.mark.parametrize('rows,expected',[
    ([[100,95,None],[100,95,90],[107.49,100,96]],('HOLD',20)),
    ([[100,95,None],[100,95,90],[107.5,100,96]],('HOLD',30)),
    ([[100,95,None],[94,95,90],[110,100,96]],('SELL',20)),
    ([[100,95,None],[107.5,100,96],[98,105,99]],('SELL',30)),
])
def test_legacy_contract_against_pinned_ema_reference(rows,expected):
    """Compare EMA math with the pinned pre-legacy JS reference.

    The reference predates the bridge: supply the validated purchase day as
    ordinary history and a positive unused EMA30 on that one day only.
    Python is tested with the actual nullable legacy schema, not the projection.
    """
    if not SOURCE.is_file() or not NODE:
        pytest.skip('Existing Trinity JS source or Node not available; set TRINITY_PARITY_SOURCE')
    days=['2026-12-11','2026-12-14','2026-12-15']
    holding={'symbol':'A','bought':days[0],'quantity':1}
    panel={'date':days[-1],'sessions':days[1:],'prices':{'A':{'fresh':True}},
           'history':{'A':[[d,*r] for d,r in zip(days[1:],rows[1:])]},
           'legacyPurchaseHistory':{'date':days[0],'source':'checksum-verified point-in-time vault','marks':{'A':rows[0]}}}
    py=holding_signal(holding,panel,days[1:],{'A':rows[-1]})
    reference={**panel,'sessions':days,'history':{'A':[[days[0],rows[0][0],rows[0][1],rows[0][1]],*panel['history']['A']]}}
    js=json.loads(subprocess.check_output([NODE,'-e',"const fs=require('fs'),s=require(process.argv[1]);const x=JSON.parse(fs.readFileSync(0,'utf8'));process.stdout.write(JSON.stringify(s.signal(x.h,x.p,true)));",str(SOURCE.resolve())],input=json.dumps({'h':holding,'p':reference}),text=True))
    assert (py['action'],py['active_ema'])==(js['label'],js['ema'])==expected
    assert py.get('break_date')==js.get('breakDate')
    assert py.get('activation_date')==js.get('activation')
    assert py.get('purchase_close')==js.get('entry')==100
