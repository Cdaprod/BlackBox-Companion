import json
import sqlite3
import unittest
from contextlib import contextmanager
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.metadata_proposals import propose, install, LIMIT


class Runtime:
    def __init__(self):
        self.conn=sqlite3.connect(':memory:',check_same_thread=False)
        self.conn.executescript('''CREATE TABLE retrieval_records(id PRIMARY KEY,asset_id,revision,provider,level,payload,vector);
CREATE TABLE context_nodes(node_id PRIMARY KEY,active);
CREATE TABLE context_current(asset_id,revision,kind,node_id);
CREATE TABLE asset_contexts(id PRIMARY KEY,asset_id,revision,payload);
CREATE TABLE media_assets(id,source,revision);
INSERT INTO media_assets VALUES('a','apple_photos','r1');
CREATE TABLE native_sentinel(value); INSERT INTO native_sentinel VALUES('native');
CREATE TABLE commercial_sentinel(value); INSERT INTO commercial_sentinel VALUES('commercial');''')
    @contextmanager
    def db(self):
        with self.conn: yield self.conn


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.r=Runtime();self.db=self.r.conn;self.authorized=True
        self.addCleanup(self.db.close)

    def project(self,db,asset,revision):
        row=db.execute('SELECT source,revision FROM media_assets WHERE id=?',(asset,)).fetchone()
        if not row or row[0]!='apple_photos':raise LookupError()
        if row[1]!=revision:raise ValueError()
        return {'state':'registered_observation' if self.authorized else 'no_current_authorized_reference'}

    def add(self,node,p,revision='r1',level='L0',vector=None):
        self.db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?,?,?,?)',(node,'a',revision,'apple_photos',level,json.dumps(p),vector));self.db.commit()

    def description(self,node='d',value='A machine on a workbench',revision='r1'):
        self.add(node,{'asset_id':'a','content_revision':revision,'representation_revision':revision,'predicate':'sampled_video_description','epistemic_state':'inferred','coverage':'sampled_frames','producer':'model:version','value':value,'start_seconds':0,'end_seconds':2,'evidence_ids':['sha256:'+'a'*64]},revision)

    def visual(self,node,time,hash_char,labels=('workshop','people'),version='v1'):
        space={'modality':'shared_text_visual','model':'encoder'}
        self.add(node,{'epistemic_state':'observed','coverage':'sampled_frames','producer':space,'start_seconds':time,'end_seconds':time,'evidence_ids':['sha256:'+hash_char*64]},level='L3',vector=b'vector')
        self.add('concepts:'+node,{'asset_id':'a','revision':'r1','node_id':node,'evidence_ids':[node],'epistemic_state':'inferred','coverage':'visual_embedding_classification','classification_state':'candidates_available','space':space,'start_seconds':time,'end_seconds':time,'vocabulary_version':version,'candidates':[{'label':label} for label in labels]},level='L3')

    def context(self,value='woodworking',kind='activity',active=1):
        key='c'*64;node=key+':0'
        report={'asset_id':'a','revision':'r1','facts':[{'kind':kind,'value':value}],'observations':[{'asset_id':'a','content_revision':'r1','predicate':'operator_context.'+kind,'value':kind+': '+value,'epistemic_state':'operator_confirmed','coverage':'operator_attestation','producer':'operator_attestation_v1','evidence_ids':['attestation:'+key],'start_seconds':0,'end_seconds':2}]}
        self.db.execute('INSERT INTO asset_contexts VALUES(?,?,?,?)',(key,'a','r1',json.dumps(report)));self.db.execute('INSERT INTO context_current VALUES(?,?,?,?)',('a','r1',kind,node));self.db.execute('INSERT INTO context_nodes VALUES(?,?)',(node,active));self.db.commit()

    def proposal(self):return propose(self.db,'a','r1','v1',self.project)

    def test_deterministic_attributed_and_read_only(self):
        self.description();self.visual('one',0,'a');self.visual('two',1,'b');self.context()
        before=self.db.total_changes;result=self.proposal();self.assertEqual(result,self.proposal());self.assertEqual(before,self.db.total_changes)
        self.assertEqual(result['caption']['value'],'A machine on a workbench');self.assertEqual(result['caption']['evidence'][0]['record_id'],'d')
        self.assertEqual([k['value'] for k in result['keywords']['items']],['woodworking','workshop'])
        self.assertEqual(len(result['keywords']['items'][1]['evidence']),4);self.assertIn('operator_context_not_reconciled_with_description',result['warnings'])
        self.assertEqual(result['operator_context'][0]['value'],'woodworking')
        for flag in ('media_accessed','inference_invoked','writeback_allowed','render_authorized','media_written','publishing_allowed'):self.assertFalse(result[flag])
        self.assertEqual(self.db.execute('SELECT value FROM native_sentinel').fetchone()[0],'native');self.assertEqual(self.db.execute('SELECT value FROM commercial_sentinel').fetchone()[0],'commercial')
        self.assertEqual(self.db.execute('SELECT revision FROM media_assets').fetchone()[0],'r1')

    def test_abstention_competing_descriptions_and_revision(self):
        first=self.proposal();self.assertEqual(first['caption']['state'],'abstained');self.assertEqual(first['keywords']['state'],'abstained')
        self.description('old','Old caption','r0');self.assertEqual(first,self.proposal())
        self.description('one','One');one=self.proposal();self.description('two','Two');two=self.proposal()
        self.assertEqual(two['caption']['reason'],'competing_sampled_descriptions');self.assertIsNone(two['caption']['value']);self.assertNotEqual(one['proposal_id'],two['proposal_id']);self.assertEqual(len(two['caption_candidates']),2)
        self.db.execute("UPDATE media_assets SET revision='r2'");self.db.commit()
        with self.assertRaises(ValueError):self.proposal()

    def test_reconcile_compatible_complete_sentences_and_deduplicate(self):
        self.description('a','A machine operates.')
        self.description('b','A machine operates. Metal chips are visible.')
        self.description('c','A machine operates.  Metal chips are visible.')
        result=self.proposal()
        self.assertEqual(result['caption']['value'],'A machine operates. Metal chips are visible.')
        self.assertEqual(result['caption']['reason'],'reconciled_sampled_description')
        self.assertEqual(len(result['caption_candidates']),2)
        self.assertEqual(len(result['caption_candidates'][0]['evidence']),1)
        self.description('d','The machine is stopped.')
        self.assertEqual(self.proposal()['caption']['state'],'abstained')

    def test_recover_completed_unindexed_current_report_only(self):
        self.db.executescript("""CREATE TABLE media_nodes(id,asset_id,analysis_key,level,payload);
CREATE TABLE media_analysis(key,asset_id,revision,state);""")
        self.description('seed','A machine operates.')
        payload=self.db.execute("SELECT payload FROM retrieval_records WHERE id='seed'").fetchone()[0]
        self.db.execute("DELETE FROM retrieval_records")
        self.db.execute("INSERT INTO media_nodes VALUES('job:L0','a','job','L0',?)",(payload,))
        self.db.execute("INSERT INTO media_analysis VALUES('job','a','r1','completed')")
        self.assertEqual(self.proposal()['caption']['value'],'A machine operates.')
        self.assertEqual(self.proposal()['caption']['evidence'][0]['record_id'],'job:L0')
        self.db.execute("UPDATE media_analysis SET state='running'")
        self.assertIsNone(self.proposal()['caption']['value'])
        self.db.execute("UPDATE media_analysis SET state='completed',revision='r0'")
        self.assertIsNone(self.proposal()['caption']['value'])
        self.db.execute("UPDATE media_analysis SET revision='r1'")
        self.db.execute("INSERT INTO context_nodes VALUES('job:0',0)")
        self.assertIsNone(self.proposal()['caption']['value'])

    def test_complementary_temporal_windows_not_conflicting_claims(self):
        self.description('first','A machine operates.')
        self.description('second','Metal chips are visible.')
        raw=self.db.execute("SELECT payload FROM retrieval_records WHERE id='second'").fetchone()[0]
        p=json.loads(raw);p.update(start_seconds=3,end_seconds=5,evidence_ids=['sha256:'+'b'*64])
        self.db.execute("UPDATE retrieval_records SET payload=? WHERE id='second'",(json.dumps(p),))
        result=self.proposal()
        self.assertEqual(result['caption']['reason'],'reconciled_sampled_intervals')
        self.assertEqual(result['caption']['value'],'Sampled 0–2 s: A machine operates. Sampled 3–5 s: Metal chips are visible.')
        self.assertEqual(len(result['caption']['evidence']),2)
        p['evidence_ids']=['sha256:'+'a'*64]
        self.db.execute("UPDATE retrieval_records SET payload=? WHERE id='second'",(json.dumps(p),))
        self.assertEqual(self.proposal()['caption']['state'],'abstained')

    def test_recover_immutable_log_without_nodes_or_index(self):
        self.db.executescript("""CREATE TABLE media_nodes(id,asset_id,analysis_key,level,payload);
CREATE TABLE media_analysis(key,asset_id,revision,state);
CREATE TABLE semantic_observations(id,asset_id,analysis_key,payload);""")
        self.description('seed')
        raw=self.db.execute("SELECT payload FROM retrieval_records WHERE id='seed'").fetchone()[0]
        self.db.execute("DELETE FROM retrieval_records")
        self.db.execute("INSERT INTO semantic_observations VALUES('log','a','job',?)",(raw,))
        self.db.execute("INSERT INTO media_analysis VALUES('job','a','r1','completed')")
        self.assertEqual(self.proposal()['caption']['evidence'][0]['record_id'],'log')
        self.db.execute("INSERT INTO context_nodes VALUES('job:L0',0)")
        self.assertIsNone(self.proposal()['caption']['value'])

    def test_repeated_samples_and_current_vocabulary(self):
        self.visual('one',0,'a');self.visual('two',1,'a');self.visual('three',0,'b',labels=('machinery',));self.visual('same',0,'c',labels=('machinery',));self.visual('old',2,'c',version='old')
        self.assertEqual(self.proposal()['keywords']['state'],'abstained')
        self.visual('four',2,'d');result=self.proposal();self.assertEqual([k['value'] for k in result['keywords']['items']],['workshop'])
        self.db.execute("DELETE FROM retrieval_records WHERE id IN ('one','two','three','four')");self.db.commit()
        self.assertEqual(self.proposal()['keywords']['state'],'abstained')

    def test_current_attestation_and_budget(self):
        self.context();one=self.proposal();self.assertEqual(one['caption']['reason'],'verbatim_operator_context');self.assertEqual(one['keywords']['items'][0]['basis'],'operator_confirmed_activity')
        self.db.execute('UPDATE context_nodes SET active=0');self.db.commit();two=self.proposal();self.assertEqual(two['operator_context'],[]);self.assertIsNone(two['caption']['value']);self.assertNotEqual(one['proposal_id'],two['proposal_id'])
        for i in range(LIMIT+1):self.description(str(i),'Repeated')
        self.assertEqual(self.proposal()['caption']['reason'],'description_coverage_incomplete')

    def test_owner_http_and_no_authorized_reference(self):
        app=FastAPI()
        def auth(req):
            if req.headers.get('x-owner')!='yes':raise HTTPException(401)
        install(app,self.r,auth,self.project,'v1');path='/api/media/assets/a/metadata-proposal';headers={'x-owner':'yes'}
        with TestClient(app) as client:
            self.assertEqual(client.get(path+'?revision=r1').status_code,401)
            response=client.get(path+'?revision=r1',headers=headers);self.assertEqual(response.status_code,200);self.assertEqual(response.headers['cache-control'],'private, no-store')
            self.assertEqual(client.get(path+'?revision=r2',headers=headers).status_code,409)
            self.assertEqual(client.post(path+'?revision=r1',headers=headers).status_code,405)
            self.authorized=False;self.assertEqual(client.get(path+'?revision=r1',headers=headers).status_code,409)
