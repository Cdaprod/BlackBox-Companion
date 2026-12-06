import copy
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.metadata_authorizations import ApprovalRecords, request_intent, install, FLAG, PINS
from bridge.metadata_comparison import compare, latest_evidence
from bridge.metadata_observations import MetadataObservations
from bridge.metadata_proposals import propose
from test_metadata_comparison import Runtime, proposal, observation


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.r=Runtime();self.addCleanup(self.r.conn.close);self.now=100;self.enabled=False
        self.p=proposal();self.p['proposal_id']='a'*64;self.p['evidence_snapshot_id']='b'*64
        self.o=observation({'state':'empty','value':None},{'state':'observed','value':['Workshop','WORKSHOP']})
        self.o['observation_id']='c'*64;self.o['metadata_fingerprint']='d'*64
        self.service=ApprovalRecords(self.r,self.snapshot,lambda:self.now,lambda:self.enabled)

    def snapshot(self,db,asset,revision,now):
        if asset!='a' or revision!='r1':raise ValueError('Changed source')
        return compare(self.p,self.o,now)

    def body(self,caption=True,words=None):
        r=self.snapshot(None,'a','r1',self.now)
        return {**{k:r[k] for k in PINS},'revision':'r1','confirmed':True,'selection':{'caption':caption,'keywords':['fabrication'] if words is None else words}}

    def test_default_disabled_and_explicit_exact_scope(self):
        with self.assertRaises(PermissionError):self.service.create('a',self.body())
        self.assertEqual(self.service.status('a','r1')['state'],'not_recorded')
        self.enabled=True
        for change in ({'confirmed':1},{'confirmed':False},{'revision':'r2'},{'proposal_id':'f'*64},{'native_metadata_fingerprint':'f'*64},{'selection':{'caption':False,'keywords':[]}},{'selection':{'caption':1,'keywords':[]}},{'selection':{'caption':False,'keywords':['workshop']}},{'selection':{'caption':False,'keywords':['fabrication','fabrication']}},{'extra':True}):
            with self.subTest(change=change),self.assertRaises(ValueError):self.service.create('a',{**self.body(),**change})
        row=self.service.create('a',self.body());self.assertEqual(row['state'],'recorded')
        self.assertEqual(row['expires_at'],160)
        self.assertEqual(set(row['intent']['fields']),{'caption','keywords'})
        self.assertNotIn('Suggested caption',json.dumps(row));self.assertNotIn('fabrication',json.dumps(row));self.assertNotIn('Workshop',json.dumps(row))
        for flag in ('execution_available','writeback_allowed','render_authorized','publishing_allowed','media_written','photos_mutated','live_provider_verified'):self.assertFalse(row[flag])
        self.now=101;self.assertEqual(self.service.create('a',self.body()),row)
        with self.assertRaises(ValueError):self.service.create('a',self.body(False))

    def test_preserve_caption_keywords_and_capacity(self):
        self.enabled=True;self.o['fields']['caption']={'state':'observed','value':'Existing caption'}
        with self.assertRaises(ValueError):self.service.create('a',self.body())
        row=self.service.create('a',self.body(False));self.assertEqual(set(row['intent']['fields']),{'keywords'})
        self.service.status('a','r1',row['record_id'],cancel=True)
        self.o['fields']['keywords']={'state':'observed','value':['existing '+str(i) for i in range(64)]}
        with self.assertRaises(ValueError):self.service.create('a',self.body(False))
        for state in ('denied','unsupported','unavailable','not_collected'):
            self.o['fields']['keywords']={'state':state,'value':None}
            with self.assertRaises(ValueError):self.service.create('a',self.body(False))

    def test_terminal_invalidation_cancel_and_expiry(self):
        self.enabled=True;row=self.service.create('a',self.body());key=row['record_id']
        with self.assertRaises(ValueError):self.service.status('other','r1',key,cancel=True)
        self.p['evidence_snapshot_id']='f'*64
        self.assertEqual(self.service.status('a','r1',key)['state'],'invalidated')
        self.p['evidence_snapshot_id']='b'*64
        self.assertEqual(self.service.status('a','r1',key)['state'],'invalidated')
        new=self.service.create('a',self.body());self.assertNotEqual(new['record_id'],key)
        self.assertEqual(self.service.status('a','r1',new['record_id'],cancel=True)['reason'],'owner_cancelled')
        self.assertEqual(self.service.status('a','r1',new['record_id'])['state'],'cancelled')
        row=self.service.create('a',self.body());self.enabled=False
        self.assertEqual(self.service.status('a','r1',row['record_id'])['reason'],'recording_disabled')
        self.enabled=True;self.now=390;row=self.service.create('a',self.body());self.assertEqual(row['expires_at'],400)
        self.now=400;self.assertEqual(self.service.status('a','r1',row['record_id'])['state'],'expired')
        with self.assertRaises(ValueError):self.service.create('a',self.body())

    def test_native_identity_and_clock_rollback(self):
        self.enabled=True;row=self.service.create('a',self.body());self.o['observation_id']='e'*64
        self.assertEqual(self.service.status('a','r1',row['record_id'])['state'],'invalidated')
        row=self.service.create('a',self.body());self.now=99
        self.assertEqual(self.service.status('a','r1',row['record_id'])['state'],'expired')

    def test_http_default_gate_and_real_snapshot(self):
        observations=MetadataObservations(self.r,lambda:self.now);native=SimpleNamespace(r=self.r,metadata_observations=observations)
        def project(db,asset,revision):
            row=db.execute('SELECT revision FROM media_assets WHERE id=?',(asset,)).fetchone()
            if not row or row[0]!=revision:raise ValueError('Changed')
            return {'state':'registered_observation'}
        def auth(req):
            if req.headers.get('x-owner')!='yes':raise HTTPException(401)
        row=observations.create('a','r1',['caption'],True);observations.claim('one')
        observations.finish('one',row['request_id'],{'revision_before':'r1','revision_after':'r1','network_allowed':False,'fields':{'caption':{'state':'empty','value':None}}})
        p={'asset_id':'a','content_revision':'r1','representation_revision':'r1','predicate':'sampled_video_description','epistemic_state':'inferred','coverage':'sampled_frames','producer':'model:version','value':'A machine on a workbench','start_seconds':0,'end_seconds':2,'evidence_ids':['sha256:'+'a'*64]}
        with self.r.db() as db:
            db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?,?,?,?)',('d','a','r1','apple_photos','L0',json.dumps(p),None))
            current=compare(propose(db,'a','r1','v1',project),latest_evidence(db,observations,'a','r1',100),100)
        body={**{k:current[k] for k in PINS},'revision':'r1','confirmed':True,'selection':{'caption':True,'keywords':[]}}
        app=FastAPI();install(app,native,auth,project,'v1');url='/api/media/assets/a/metadata-approval-records';headers={'x-owner':'yes'}
        with patch.dict(os.environ,{FLAG:'false'}),TestClient(app) as client:
            self.assertEqual(client.post(url,json=body).status_code,401)
            self.assertEqual(client.post(url,headers=headers,json=body).status_code,403)
            self.assertFalse(client.get(url+'?revision=r1',headers=headers).json()['recording_enabled'])
            os.environ[FLAG]='true'
            self.assertEqual(client.post(url,headers=headers,content='x'*32769).status_code,413)
            response=client.post(url,headers=headers,json=body);self.assertEqual(response.status_code,200);self.assertEqual(response.headers['cache-control'],'private, no-store');record=response.json()
            self.assertNotIn('private-local',json.dumps(record));self.assertNotIn(p['value'],json.dumps(record))
            self.assertEqual(client.post('/api/media/agent/metadata-approval-records/claim',headers=headers).status_code,404)
            self.assertEqual(client.get(url+'?revision=r1').status_code,401)
            with self.r.db() as db:db.execute('UPDATE media_agents SET revoked=1')
            exact=url+'/'+record['record_id']+'?revision=r1'
            self.assertEqual(client.get(exact,headers=headers).json()['state'],'invalidated')
            self.assertEqual(client.delete(exact,headers=headers).json()['state'],'invalidated')
            self.assertEqual(client.post(url,headers=headers,json=body).status_code,409)
            self.assertEqual(self.r.conn.execute('SELECT revision FROM media_assets').fetchone()[0],'r1')
