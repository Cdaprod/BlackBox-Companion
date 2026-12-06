import json
import sqlite3
import unittest
from contextlib import contextmanager
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.metadata_observations import MetadataObservations, install, invalidate_reference, invalidate_agent, invalidate_asset


class Runtime:
    def __init__(self):
        self.conn=sqlite3.connect(':memory:',check_same_thread=False)
        self.conn.row_factory=sqlite3.Row
        self.conn.executescript('''CREATE TABLE media_assets(id,source,revision);
CREATE TABLE native_assets(asset_id,agent_id,local_id,payload);
CREATE TABLE media_agents(id,revoked,last_seen);
INSERT INTO media_assets VALUES('a','apple_photos','r1');
INSERT INTO media_agents VALUES('one',0,99),('two',0,99);
INSERT INTO native_assets VALUES('a','one','local-one','{"revision":"r1","local_identifier":"local-one"}');
CREATE TABLE semantic_sentinel(value); INSERT INTO semantic_sentinel VALUES('untouched');''')

    @contextmanager
    def db(self):
        with self.conn: yield self.conn


class MetadataObservationTests(unittest.TestCase):
    def setUp(self):
        self.r=Runtime();self.now=100
        self.s=MetadataObservations(self.r,lambda:self.now)
        self.addCleanup(self.r.conn.close)

    def create(self,fields=None):
        return self.s.create('a','r1',fields or ['caption','keywords','favorite'],True)

    def report(self):
        return {'revision_before':'r1','revision_after':'r1','network_allowed':False,'fields':{
            'caption':{'state':'empty','value':None},'keywords':{'state':'observed','value':['workshop','fabrication']},'favorite':{'state':'observed','value':False}}}

    def test_scope_and_typed_states(self):
        for fields,confirmed in [([],True),(['location'],True),(['caption','caption'],True),(['caption'],1),(['caption'],False)]:
            with self.assertRaises(ValueError):self.s.create('a','r1',fields,confirmed)
        row=self.create();key=row['request_id'];self.assertEqual(self.create(),row)
        with self.assertRaises(ValueError):self.create(['hidden'])
        self.assertNotIn('local-one',json.dumps(row))
        self.assertIsNone(self.s.claim('two')['job'])
        job=self.s.claim('one')['job'];self.assertEqual(job['local_identifier'],'local-one');self.assertFalse(job['network_allowed'])
        self.assertIsNone(self.s.claim('one')['job'])
        for field,value in [('caption',{'state':'empty','value':''}),('keywords',{'state':'observed','value':['x','x']}),('favorite',{'state':'observed','value':0}),('favorite',{'state':'empty','value':None}),('location',{'state':'observed','value':'x'})]:
            body=self.report();body['fields'][field]=value
            with self.assertRaises(ValueError):self.s.finish('one',key,body)
        body=self.report();body['revision_after']='r2'
        with self.assertRaises(ValueError):self.s.finish('one',key,body)
        body=self.report();body['network_allowed']=True
        with self.assertRaises(ValueError):self.s.finish('one',key,body)
        with self.assertRaises(ValueError):self.s.finish('two',key,self.report())
        self.s.finish('one',key,self.report());view=self.s.status('a','r1')
        self.assertEqual(view['observation']['fields']['favorite']['value'],False)
        self.assertEqual(view['observation']['fields']['caption']['state'],'empty')
        self.assertEqual(view['observation']['fields']['keywords']['value'],['fabrication','workshop'])
        self.assertFalse(view['writeback_allowed']);self.assertFalse(view['render_authorized'])
        self.assertNotIn('local-one',json.dumps(view))
        with self.assertRaises(ValueError):self.s.finish('one',key,self.report())
        self.assertEqual(self.r.conn.execute('SELECT value FROM semantic_sentinel').fetchone()[0],'untouched')
        self.assertEqual(self.r.conn.execute('SELECT revision FROM media_assets').fetchone()[0],'r1')

    def test_fingerprint_and_supersession(self):
        key=self.create()['request_id'];self.s.claim('one');self.s.finish('one',key,self.report())
        first=self.s.status('a','r1')['observation']
        new=self.create()['request_id'];self.assertNotEqual(key,new)
        self.assertIsNone(self.s.status('a','r1',key)['observation'])
        self.s.claim('one');body=self.report();body['fields']['keywords']['value'].reverse();self.s.finish('one',new,body)
        second=self.s.status('a','r1')['observation']
        self.assertEqual(first['metadata_fingerprint'],second['metadata_fingerprint'])
        self.assertNotEqual(first['observation_id'],second['observation_id'])
        self.now+=300;self.assertEqual(self.s.status('a','r1')['state'],'evidence_expired')
        self.assertIsNone(self.s.status('a','r1')['observation'])

    def test_invalidation_and_cancel(self):
        key=self.create()['request_id'];self.s.claim('one')
        self.assertFalse(self.s.active('two',key)['active']);self.assertTrue(self.s.active('one',key)['active'])
        with self.r.db() as db:invalidate_reference(db,'one','local-one','r1')
        self.assertTrue(self.s.active('one',key)['active'])
        with self.r.db() as db:invalidate_reference(db,'one','local-one','r2')
        self.assertFalse(self.s.active('one',key)['active'])
        with self.assertRaises(ValueError):self.s.finish('one',key,self.report())
        key=self.create()['request_id'];self.s.claim('one');self.s.finish('one',key,self.report())
        with self.r.db() as db:invalidate_agent(db,'one')
        self.assertIsNone(self.s.status('a','r1',key)['observation'])
        key=self.create()['request_id'];self.s.claim('one')
        self.assertEqual(self.s.status('a','r1',key,cancel=True)['state'],'cancelled')
        self.assertFalse(self.s.active('one',key)['active'])
        key=self.create()['request_id'];self.now+=120
        self.assertIsNone(self.s.claim('one')['job']);self.assertEqual(self.s.status('a','r1',key)['state'],'expired')

    def test_typed_dates_filename_and_unavailable_states(self):
        fields=['creation_date','modification_date','original_filename','hidden','caption','keywords']
        key=self.create(fields)['request_id'];self.s.claim('one')
        body={'revision_before':'r1','revision_after':'r1','network_allowed':False,'fields':{
            'creation_date':{'state':'observed','value':0},'modification_date':{'state':'unavailable','value':None},
            'original_filename':{'state':'observed','value':'clip.mov'},'hidden':{'state':'denied','value':None},
            'caption':{'state':'unsupported','value':None},'keywords':{'state':'empty','value':None}}}
        for field,value in [('creation_date',True),('original_filename','../clip.mov'),('original_filename','a'*513)]:
            bad=json.loads(json.dumps(body));bad['fields'][field]['value']=value
            with self.assertRaises(ValueError):self.s.finish('one',key,bad)
        self.s.finish('one',key,body)
        self.assertEqual(self.s.status('a','r1')['observation']['fields'],body['fields'])
        with self.r.db() as db:
            invalidate_asset(db,'a','r2');db.execute("UPDATE media_assets SET revision='r2'")
        self.assertIsNone(self.s.status('a','r1',key)['observation'])
        with self.r.db() as db:db.execute("UPDATE media_assets SET revision='r1'")
        self.assertEqual(self.s.status('a','r1',key)['state'],'source_changed')

    def test_http_scope_and_body_limit(self):
        app=FastAPI();native=self
        native.metadata_observations=self.s
        def owner(req):
            if req.headers.get('x-owner')!='yes':raise HTTPException(401)
        install(app,native,owner)
        path='/api/media/assets/a/metadata-observations';agent='/api/media/agent/metadata-observations';headers={'x-owner':'yes'}
        with TestClient(app) as c:
            body={'revision':'r1','fields':['caption'],'confirmed':True}
            self.assertEqual(c.post(path,json=body).status_code,401)
            self.assertEqual(c.post(agent+'/claim',headers=headers).status_code,401)
            self.assertEqual(c.post(path,headers=headers,content='x'*32769).status_code,413)
            res=c.post(path,headers=headers,json=body);self.assertEqual(res.status_code,200);self.assertEqual(res.headers['cache-control'],'private, no-store')
            key=res.json()['request_id'];auth={'authorization':'Bearer one'}
            self.assertEqual(c.post(agent+'/claim',headers=auth).json()['job']['request_id'],key)
            self.assertEqual(c.get(path+'?revision=r1',headers=auth).status_code,401)
            self.assertEqual(c.post(agent+'/'+key+'/result',headers=auth,json={'revision_before':'r1','revision_after':'r1','network_allowed':False,'fields':{'caption':{'state':'observed','value':'A private caption'}}}).status_code,200)
            self.assertEqual(c.get(path+'?revision=r1',headers=headers).json()['observation']['fields']['caption']['value'],'A private caption')
            self.assertEqual(c.delete(path+'/'+key+'?revision=r1',headers=headers).json()['state'],'cancelled')
            self.assertIsNone(c.get(path+'?revision=r1',headers=headers).json()['observation'])

    def authenticate(self,req):
        if req.headers.get('authorization')!='Bearer one':raise HTTPException(401)
        return 'one'
