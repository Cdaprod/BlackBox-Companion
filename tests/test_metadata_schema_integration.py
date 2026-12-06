"""Exercise exact production DDL without starting the bridge or native/model services."""
import ast
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge import native_metadata, metadata_observations, metadata_proposals, metadata_comparison, metadata_authorizations

ROOT = Path(__file__).resolve().parents[1] / 'bridge'


def production_ddl(file, cls, anchor):
    tree = ast.parse((ROOT / file).read_text())
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    init = next(n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == '__init__')
    scripts = [n.args[0].value for n in ast.walk(init) if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Attribute) and n.func.attr == 'executescript'
               and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)
               and anchor in n.args[0].value]
    if len(scripts) != 1:
        raise AssertionError(f'Production DDL anchor changed: {file} {anchor}')
    return scripts[0]


class SchemaRuntime:
    def __init__(self, path):
        self.path = path
        with self.db() as db:
            for spec in [('assets.py','Runtime','media_assets'),('native_agents.py','NativeAgents','media_agents'),
                         ('retrieval.py','Retrieval','retrieval_records'),('curation.py','Curation','asset_contexts')]:
                db.executescript(production_ddl(*spec))
            db.execute('CREATE INDEX IF NOT EXISTS native_assets_agent_local ON native_assets(agent_id,local_id)')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db: yield db
        finally: db.close()


class SchemaIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.r = SchemaRuntime(Path(self.tmp.name) / 'scratch.sqlite3'); self.now = 100
        self.a, self.b = 'a'*64, 'b'*64
        self.payload = json.dumps({'local_identifier':'local','revision':'r1','filename':'clip.mov','duration':10,'width':1920,'height':1080})
        with self.r.db() as db:
            db.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?)',(self.a,'apple_photos','node:agent:local','clip.mov','r1',None))
            db.execute('INSERT INTO media_agents VALUES(?,?,?,?,0)',('agent','Mac','hash',99))
            db.execute('INSERT INTO native_assets VALUES(?,?,?,?)',(self.a,'agent','local',self.payload))
        self.service = metadata_observations.MetadataObservations(self.r,lambda:self.now)
        def auth(req):
            if req.headers.get('x-owner')!='yes': raise HTTPException(401)
        def agent(req):
            if req.headers.get('authorization')!='Bearer fixture': raise HTTPException(401)
            return 'agent'
        native=SimpleNamespace(r=self.r,metadata_observations=self.service,authenticate=agent)
        app=FastAPI();metadata_observations.install(app,native,auth)
        metadata_proposals.install(app,self.r,auth,native_metadata.project,'v1')
        metadata_comparison.install(app,native,auth,native_metadata.project,'v1')
        metadata_authorizations.install(app,native,auth,native_metadata.project,'v1')
        native_metadata.install(app,self.r,auth)
        self.env=patch.dict('os.environ',{metadata_authorizations.FLAG:'false'});self.env.start();self.addCleanup(self.env.stop)
        self.client=TestClient(app);self.addCleanup(self.client.close)
        self.owner={'x-owner':'yes'};self.agent={'authorization':'Bearer fixture'}
        self.root='/api/media/assets/'+self.a;self.query='?revision=r1'

    def observation(self):
        row=self.service.create(self.a,'r1',['caption'],True);self.service.claim('agent');return row

    def finish(self,key):
        return self.client.post('/api/media/agent/metadata-observations/'+key+'/result',headers=self.agent,json={
            'revision_before':'r1','revision_after':'r1','network_allowed':False,'fields':{'caption':{'state':'empty','value':None}}})

    def test_late_result_terminal_reconciliation_survives_rejection(self):
        row=self.observation();key=row['request_id'];self.now=row['expires_at']
        self.assertEqual(self.finish(key).status_code,409)
        with self.r.db() as db:self.assertEqual(db.execute('SELECT state FROM native_metadata_observations WHERE id=?',(key,)).fetchone()[0],'expired')
        self.now=101
        self.assertFalse(self.service.active('agent',key)['active'])
        self.assertEqual(self.service.status(self.a,'r1',key)['state'],'expired')

    def test_legacy_ambiguous_local_reference_blocks_both_assets(self):
        row=self.observation();self.assertEqual(self.finish(row['request_id']).status_code,200)
        with self.r.db() as db:
            db.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?)',(self.b,'apple_photos','cloud:cloud1','clip.mov','r1',None))
            db.execute('INSERT INTO native_assets VALUES(?,?,?,?)',(self.b,'agent','local',self.payload))
        for asset in (self.a,self.b):
            root='/api/media/assets/'+asset
            result=self.client.get(root+'/native-metadata'+self.query,headers=self.owner)
            self.assertEqual(result.json()['state'],'no_current_authorized_reference')
            self.assertEqual(self.client.get(root+'/metadata-proposal'+self.query,headers=self.owner).status_code,409)
            self.assertEqual(self.client.post(root+'/metadata-observations',headers=self.owner,json={'revision':'r1','fields':['caption'],'confirmed':True}).status_code,409)
        self.assertIsNone(self.service.status(self.a,'r1',row['request_id'])['observation'])

    def test_failed_replacement_request_keeps_detected_expiry(self):
        row=self.observation();self.now=row['expires_at']
        with self.assertRaises(ValueError):self.service.create(self.b,'r1',['caption'],True)
        self.now=101
        self.assertEqual(self.service.status(self.a,'r1',row['request_id'])['state'],'expired')
