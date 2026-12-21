"""Private holdings inspection and launch confirmation use only broker reads."""
import copy
from datetime import datetime, timezone
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from executor.account_store import AccountStore
from executor.app import create_app, PREFIX
from executor.auth import SessionAuth
from executor.dhan import DhanReader, DhanError
from executor.instruments import publish_master_digest
from executor.paths import initialize
from executor.portfolio import PortfolioJournal, starting_holdings_snapshot, StartingHoldingsBlocked


class Ledger:
    def __init__(self, home):
        self.home=home
        self.data={'positions':[], 'transactions':[], 'revision':1}

    def snapshot(self):
        return copy.deepcopy(self.data)

    def submit(self, *_):
        raise AssertionError('No ledger write allowed')


class StartingHoldingsTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/'executor'
        initialize(self.root,('udit','aman'))
        self.stores={u:AccountStore(self.root,u) for u in ('udit','aman')}
        self.ledgers={u:Ledger(Path(tmp.name)/'accounts'/u) for u in self.stores}
        self.ids={'udit':'101','aman':'202'}
        for u,store in self.stores.items():
            store.save_credentials(json.dumps({'client_id':self.ids[u],'access_token':'test-token-'+u}).encode())
        self.books={u:{'holdings':[],'positions':[]} for u in self.stores}
        self.calls=[]
        self.failure=None
        self.route_failure=False
        def session(req):
            u=req.headers['cookie'].split('=',1)[1]
            return httpx.Response(200,json={'authenticated':True,'user':u,'csrf':u+'-csrf'})
        self.client=TestClient(create_app(self.root,SessionAuth('https://example.test',transport=httpx.MockTransport(session)),
                                          ledger_loader=lambda u:self.ledgers[u]))
        self.addCleanup(self.client.close)
        def factory(store):
            u=store.db.parent.name
            def transport(req):
                self.assertEqual(req.method,'GET')
                self.assertEqual(req.headers['client-id'],self.ids[u])
                path=req.url.path.rsplit('/',1)[-1]
                self.calls.append((u,path))
                if path=='profile':
                    return httpx.Response(200,json={'dhanClientId':self.ids[u]})
                if path==self.failure:
                    return httpx.Response(503,json={'errorMessage':'private-fixture-secret'})
                self.assertIn(path,('holdings','positions'))
                return httpx.Response(200,json=self.books[u][path])
            return DhanReader({'client_id':self.ids[u],'access_token':'test-token-'+u},httpx.MockTransport(transport),store=store)
        def observation():
            if self.route_failure:
                raise DhanError('egress_mismatch')
        self.addCleanup(patch.stopall)
        patch('executor.app.routed',return_value=SimpleNamespace(observation=observation)).start()
        patch('executor.app.reader_for_account',side_effect=factory).start()

    def call(self,action='fetch',body=None,user='udit',csrf=True):
        return self.client.post(PREFIX+'/starting-holdings/'+action,json=body or {},headers={
            'Cookie':'__Host-trinity='+user,'Sec-Fetch-Site':'same-origin','Origin':'https://example.test',
            'X-Trinity-Action':'executor-v1','X-Trinity-CSRF':user+'-csrf' if csrf else 'bad'})

    def test_same_day_manual_purchase_after_confirmation_only_displays_books(self):
        j=PortfolioJournal(self.stores['udit'],self.ledgers['udit'])
        j.confirm_starting_holdings({'digest':'a'*64,'rows':[],'ledger_revision':1},{},confirm_empty=True)
        self.books['udit']['positions']=[{'tradingSymbol':'SBC','productType':'CNC','netQty':12,'dayBuyQty':12,'daySellQty':0,'dhanClientId':'101','secret':'private-fixture-secret'}]
        before=self.ledgers['udit'].snapshot()
        with j.store._connection() as db:
            lots=db.execute('SELECT * FROM owned_lots').fetchall()
        r=self.call()
        self.assertEqual(r.status_code,200)
        body=r.json()
        self.assertFalse(body['confirmation_allowed'])
        self.assertEqual(body['reason'],'position_book_not_flat')
        self.assertEqual(body['broker_holdings'],[])
        self.assertEqual(body['broker_positions'][0]['net_quantity'],12)
        self.assertNotIn('digest',body)
        self.assertNotIn('private-fixture-secret',r.text)
        self.assertNotIn('dhanClientId',r.text)
        r=self.call('confirm',{'digest':'a'*64,'strategy_quantities':{},'confirm_empty':True})
        self.assertEqual(r.status_code,409)
        self.assertEqual(r.json()['reason'],'position_book_not_flat')
        with j.store._connection() as db:
            self.assertEqual(db.execute('SELECT * FROM owned_lots').fetchall(),lots)
        self.assertEqual(self.ledgers['udit'].snapshot(),before)
        self.assertEqual(self.call(user='aman').json()['empty'],True)
        self.assertTrue(j.view(datetime.now(timezone.utc))['accounting']['import_confirmed'])

    def test_confirmed_flat_book_is_also_read_only(self):
        j=PortfolioJournal(self.stores['udit'],self.ledgers['udit'])
        j.confirm_starting_holdings({'digest':'a'*64,'rows':[],'ledger_revision':1},{},confirm_empty=True)
        self.books['udit']['holdings']=[{'tradingSymbol':'SBC','totalQty':5}]
        r=self.call().json()
        self.assertEqual(r['reason'],'launch_already_recorded')
        self.assertEqual(r['broker_holdings'],[{'symbol':'SBC','quantity':5}])
        self.assertFalse(r['confirmation_allowed'])
        self.assertNotIn('digest',r)

    def test_first_launch_still_requires_flat_book_and_verified_ledger(self):
        self.books['udit']['positions']=[{'tradingSymbol':'SBC','productType':'CNC','netQty':0,'dayBuyQty':12,'daySellQty':12}]
        r=self.call().json()
        self.assertFalse(r['confirmation_allowed'])
        self.assertEqual(r['reason'],'position_book_not_flat')
        with self.assertRaises(StartingHoldingsBlocked):
            starting_holdings_snapshot(None,'101',[],self.books['udit']['positions'],None)
        self.books['udit']['positions']=[]
        r=self.call().json()
        self.assertTrue(r['confirmation_allowed'])
        self.assertTrue(r['empty'])
        confirmed=self.call('confirm',{'digest':r['digest'],'strategy_quantities':{},'confirm_empty':True})
        self.assertEqual(confirmed.status_code,200)
        self.assertTrue(confirmed.json()['confirmed'])

    def test_movement_after_fetch_invalidates_confirmation(self):
        before=self.call().json()
        self.assertTrue(before['confirmation_allowed'])
        self.books['udit']['positions']=[{'tradingSymbol':'SBC','productType':'CNC','netQty':1,'dayBuyQty':1}]
        r=self.call('confirm',{'digest':before['digest'],'strategy_quantities':{},'confirm_empty':True})
        self.assertEqual(r.status_code,409)
        self.assertEqual(r.json()['reason'],'position_book_not_flat')
        with self.stores['udit']._connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM owned_lots").fetchone()[0],0)

    def test_missing_actual_ledger_has_its_own_diagnostic(self):
        with patch.object(self.ledgers['udit'],'snapshot',side_effect=OSError('private-ledger-path')):
            r=self.call()
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.json()['reason'],'actual_ledger_unavailable')
        self.assertNotIn('private-ledger-path',r.text)

    def test_independent_broker_failures_do_not_disclose_or_confirm(self):
        for endpoint in ('holdings','positions'):
            with self.subTest(endpoint=endpoint):
                self.failure=endpoint
                r=self.call()
                self.assertEqual(r.status_code,503)
                self.assertEqual(r.json()['reason'],'broker_'+endpoint+'_unavailable')
                self.assertNotIn('private-fixture-secret',r.text)
                self.assertNotIn('digest',r.json())
        self.failure=None
        self.books['udit']['positions']=[{'dhanClientId':'202','netQty':1,'tradingSymbol':'SBC'}]
        r=self.call()
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.json()['reason'],'account_identity_mismatch')
        self.assertNotIn('broker_holdings',r.json())
        self.assertNotIn('broker_positions',r.json())
        self.calls.clear()
        self.route_failure=True
        self.assertEqual(self.call().json()['reason'],'route_or_credentials_unavailable')
        self.assertEqual(self.calls,[])

    def test_invalid_position_and_csrf_denied(self):
        self.books['udit']['positions']=[{'tradingSymbol':'SBC','dayBuyQty':10}]
        r=self.call()
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.json()['reason'],'broker_quantities_unverified')
        self.calls.clear()
        self.assertEqual(self.call(csrf=False).status_code,403)
        self.assertFalse(self.calls)

    def test_first_launch_uses_managed_master(self):
        self.books['udit']['holdings']=[dict(tradingSymbol='SBC',exchange='NSE',securityId=1,dpQty=5,t1Qty=0,
                                              availableQty=5,collateralQty=0,totalQty=5)]
        p=self.root/'data'/'scrip_master.csv'
        p.parent.mkdir(mode=0o700,exist_ok=True)
        p.write_text('SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_SERIES,SEM_LOT_UNITS\n'+
                     ''.join(f'NSE,E,{i},EQUITY,{"SBC" if i==1 else "X"+str(i)},5,EQ,1\n' for i in range(1,101)))
        p.chmod(0o600)
        r=self.call()
        self.assertEqual(r.json()['reason'],'instrument_master_unavailable')
        publish_master_digest(p)
        r=self.call().json()
        self.assertTrue(r['confirmation_allowed'])
        self.assertEqual(r['rows'],[{'symbol':'SBC','quantity':5,'strategy_quantity':0}])
        p.write_text(p.read_text()+'\n')
        self.assertEqual(self.call().json()['reason'],'instrument_master_unavailable')


if __name__=='__main__':
    unittest.main()
