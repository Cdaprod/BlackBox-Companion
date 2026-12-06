import copy
import json
import sqlite3
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.metadata_comparison import compare, install, latest_evidence
from bridge.metadata_observations import MetadataObservations


def proposal():
    return {'asset_id':'a','source_revision':'r1','proposal_id':'p','evidence_snapshot_id':'e',
            'caption':{'state':'proposed','value':'Suggested caption','evidence':[],'reason':'verbatim_sampled_description'},
            'keywords':{'state':'proposed','items':[{'value':x,'basis':'test','evidence':[]} for x in ('workshop','fabrication','FABRICATION','hand tools')], 'reason':'test'},
            'caption_candidates':[],'operator_context':[],'warnings':[]}


def observation(caption, keywords, observed=100):
    return {'observation_id':'o','metadata_fingerprint':'f','observed_at':observed,'fields':{'caption':caption,'keywords':keywords}}


class Runtime:
    def __init__(self):
        self.conn=sqlite3.connect(':memory:',check_same_thread=False)
        self.conn.row_factory=sqlite3.Row
        self.conn.executescript('''CREATE TABLE retrieval_records(id PRIMARY KEY,asset_id,revision,provider,level,payload,vector);
CREATE TABLE context_nodes(node_id PRIMARY KEY,active);
CREATE TABLE context_current(asset_id,revision,kind,node_id);
CREATE TABLE asset_contexts(id PRIMARY KEY,asset_id,revision,payload);
CREATE TABLE media_assets(id,source,revision);
CREATE TABLE native_assets(asset_id,agent_id,local_id,payload);
CREATE TABLE media_agents(id,revoked,last_seen);
INSERT INTO media_assets VALUES('a','apple_photos','r1');
INSERT INTO media_agents VALUES('one',0,99);
INSERT INTO native_assets VALUES('a','one','private-local','{"revision":"r1","local_identifier":"private-local"}');''')

    @contextmanager
    def db(self):
        with self.conn: yield self.conn


class ComparisonTests(unittest.TestCase):
    def test_preserve_native_and_deduplicate_only_additions(self):
        p=proposal();native=observation({'state':'observed','value':'Existing caption\n  exact'}, {'state':'observed','value':['Workshop','WORKSHOP','ＨＡＮＤ  TOOLS']})
        original=copy.deepcopy(native)
        result=compare(p,native,100)
        self.assertEqual(native,original)
        self.assertEqual(result['caption']['action'],'preserve_existing')
        self.assertEqual(result['caption']['native']['value'],'Existing caption\n  exact')
        self.assertEqual(result['keywords']['native']['value'],native['fields']['keywords']['value'])
        self.assertEqual([x['value'] for x in result['keywords']['additions']],['fabrication'])
        self.assertEqual([x['value'] for x in result['keywords']['duplicates']],['workshop','FABRICATION','hand tools'])
        self.assertEqual(result['keywords']['remaining_capacity'],61)
        for flag in ('writeback_allowed','render_authorized','publishing_allowed','media_accessed','inference_invoked','media_written','live_provider_verified'):self.assertFalse(result[flag])

    def test_empty_unknown_and_abstention(self):
        p=proposal();empty={'state':'empty','value':None}
        r=compare(p,observation(empty,empty),100)
        self.assertEqual(r['caption']['action'],'review_addition');self.assertEqual(r['keywords']['remaining_capacity'],64)
        for state in ('denied','unsupported','unavailable','not_collected'):
            absent={'state':state,'value':None};r=compare(p,observation(absent,absent),100)
            self.assertEqual(r['caption']['action'],'blocked');self.assertEqual(r['keywords']['additions'],[])
        p['caption']={'state':'abstained','value':None,'evidence':[],'reason':'competing_sampled_descriptions'}
        self.assertEqual(compare(p,observation(empty,empty),100)['caption']['action'],'abstained')

    def test_identity_expiry_and_capacity(self):
        p=proposal();o=observation({'state':'empty','value':None},{'state':'observed','value':['existing '+str(i) for i in range(64)]})
        first=compare(p,o,100);second=compare(p,o,101)
        self.assertEqual(first['comparison_id'],second['comparison_id']);self.assertEqual(first['keywords']['remaining_capacity'],0)
        for now in (99,400):
            r=compare(p,o,now);self.assertIsNone(r['native_observation_id']);self.assertEqual(r['caption']['action'],'blocked');self.assertNotEqual(r['comparison_id'],first['comparison_id'])
        p['evidence_snapshot_id']='new';self.assertNotEqual(compare(p,o,100)['comparison_id'],first['comparison_id'])

    def test_http_current_snapshot_and_invalidation(self):
        runtime=Runtime();self.addCleanup(runtime.conn.close);now=[100]
        service=MetadataObservations(runtime,lambda:now[0]);native=SimpleNamespace(r=runtime,metadata_observations=service)
        def project(db,asset,revision):
            row=db.execute('SELECT revision FROM media_assets WHERE id=?',(asset,)).fetchone()
            if not row:raise LookupError()
            if row[0]!=revision:raise ValueError()
            return {'state':'registered_observation'}
        def auth(req):
            if req.headers.get('x-owner')!='yes':raise HTTPException(401)
        app=FastAPI();install(app,native,auth,project,'v1');url='/api/media/assets/a/metadata-comparison?revision=r1';headers={'x-owner':'yes'}
        row=service.create('a','r1',['caption','keywords'],True);service.claim('one')
        service.finish('one',row['request_id'],{'revision_before':'r1','revision_after':'r1','network_allowed':False,'fields':{'caption':{'state':'observed','value':'Existing'},'keywords':{'state':'empty','value':None}}})
        with TestClient(app) as client:
            self.assertEqual(client.get(url).status_code,401);before=runtime.conn.total_changes
            res=client.get(url,headers=headers);self.assertEqual(res.status_code,200);first=res.json();self.assertEqual(res.headers['cache-control'],'private, no-store');self.assertEqual(before,runtime.conn.total_changes)
            self.assertEqual(first['caption']['native']['value'],'Existing');self.assertNotIn('private-local',json.dumps(first));self.assertEqual(client.post(url,headers=headers).status_code,405)
            with runtime.db() as db:db.execute('UPDATE media_agents SET revoked=1')
            self.assertIsNone(client.get(url,headers=headers).json()['native_observation_id'])
            with runtime.db() as db:db.execute('UPDATE media_agents SET revoked=0')
            now[0]=400;self.assertIsNone(client.get(url,headers=headers).json()['native_observation_id'])
            self.assertEqual(client.get(url.replace('r1','r2'),headers=headers).status_code,409)
            self.assertEqual(runtime.conn.execute('SELECT state FROM native_metadata_observations').fetchone()[0],'completed')

    def test_latest_never_falls_back_and_integrity(self):
        runtime=Runtime();self.addCleanup(runtime.conn.close);service=MetadataObservations(runtime,lambda:100)
        row=service.create('a','r1',['caption'],True);service.claim('one');service.finish('one',row['request_id'],{'revision_before':'r1','revision_after':'r1','network_allowed':False,'fields':{'caption':{'state':'empty','value':None}}})
        with runtime.db() as db:
            self.assertIsNotNone(latest_evidence(db,service,'a','r1',100))
            result=json.loads(db.execute('SELECT result FROM native_metadata_observations').fetchone()[0]);result['fields']['caption']={'state':'observed','value':'Changed'}
            db.execute('UPDATE native_metadata_observations SET result=?',(json.dumps(result),));self.assertIsNone(latest_evidence(db,service,'a','r1',100))
        new=service.create('a','r1',['keywords'],True)
        self.assertNotEqual(new['request_id'],row['request_id'])
        with runtime.db() as db:self.assertIsNone(latest_evidence(db,service,'a','r1',100))
