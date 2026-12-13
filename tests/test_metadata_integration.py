"""Full constructor/route integration on a disposable inventory; no live services."""
import asyncio
import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.inventory import Inventory
from bridge.assets import Runtime
from bridge.native_agents import NativeAgents, install
from bridge.curation import install as install_curation
from bridge.media_intelligence import Observation
from bridge.semantic_tags import VOCABULARY
from bridge.metadata_authorizations import FLAG, PINS
from bridge.metadata_audit import SyntheticMutationAudit


class RuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        env=patch.dict(os.environ,{'VECTOR_INDEX':'sqlite',FLAG:'false'})
        env.start();self.addCleanup(env.stop)
        self.r=Runtime(Inventory(Path(self.tmp.name)/'catalog.sqlite3'))
        self.n=NativeAgents(self.r);self.r.native=self.n
        self.now=time.time()+2;self.n.metadata_observations.clock=lambda:self.now
        def forbidden(*args,**kwargs):raise AssertionError('Unexpected external model/service call')
        self.r.ollama=forbidden;self.n.embed_service=forbidden;self.n.perception.call=forbidden
        app=FastAPI()
        def owner(req):
            if req.headers.get('x-owner')!='yes':raise HTTPException(401)
        install(app,self.n,owner);install_curation(app,self.n.curation,owner)
        self.client=TestClient(app);self.addCleanup(self.client.close)
        self.owner={'x-owner':'yes'}
        self.agent_id,self.agent=self.pair()
        self.asset=self.discover(self.agent)

    def pair(self):
        res=self.client.post('/api/media/agents/pair',headers=self.owner,json={'name':'Synthetic Mac'})
        self.assertEqual(res.status_code,200,res.text)
        p=res.json();return p['agent_id'],{'authorization':'Bearer '+p['token']}

    def discover(self,agent,cloud=None,revision='r1',local='local1'):
        ref={'local_identifier':local,'cloud_identifier':cloud,'revision':revision,'filename':'clip.mov','duration':10,'width':1920,'height':1080}
        res=self.client.post('/api/media/agent/discover',headers=agent,json={'assets':[ref]})
        self.assertEqual(res.status_code,200,res.text);return res.json()['assets'][0]['asset_id']

    def root(self,asset=None):
        return '/api/media/assets/'+(asset or self.asset)

    def get(self,suffix,asset=None,revision='r1'):
        return self.client.get(self.root(asset)+suffix,params={'revision':revision},headers=self.owner)

    def request(self,asset=None,fields=None,revision='r1'):
        self.now=time.time()+1
        return self.client.post(self.root(asset)+'/metadata-observations',headers=self.owner,json={
            'revision':revision,'fields':fields or ['caption','keywords'],'confirmed':True})

    def finish(self,row,agent=None,revision='r1'):
        agent=agent or self.agent
        claim=self.client.post('/api/media/agent/metadata-observations/claim',headers=agent)
        self.assertEqual(claim.json()['job']['request_id'],row['request_id'])
        return self.client.post('/api/media/agent/metadata-observations/'+row['request_id']+'/result',headers=agent,json={
            'revision_before':revision,'revision_after':revision,'network_allowed':False,
            'fields':{'caption':{'state':'empty','value':None},'keywords':{'state':'observed','value':['Workshop']}}})

    def test_discovery_reassignment_and_legacy_alias_repair(self):
        old=self.asset
        row=self.request().json();self.assertEqual(self.finish(row).status_code,200)
        new=self.discover(self.agent,cloud='cloud1')
        self.assertNotEqual(new,old)
        self.assertEqual(self.get('/metadata-observations/'+row['request_id'],old).json()['state'],'source_changed')
        self.assertEqual(self.get('/native-metadata',old).json()['state'],'no_current_authorized_reference')
        self.assertEqual(self.get('/metadata-proposal',old).status_code,409)
        self.assertEqual(self.request(old).status_code,409)
        with self.r.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM media_assets WHERE id IN (?,?)',(old,new)).fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM native_assets WHERE agent_id=? AND local_id=?',(self.agent_id,'local1')).fetchone()[0],1)
            # Historical pre-fix alias: simulate old catalog state, not a Photos edit.
            db.execute('INSERT INTO native_assets SELECT ?,agent_id,local_id,payload FROM native_assets WHERE asset_id=?',(old,new))
        self.assertEqual(self.get('/native-metadata',new).json()['state'],'no_current_authorized_reference')
        self.assertEqual(self.request(new).status_code,409)
        other_id,other=self.pair()
        self.assertEqual(self.discover(other,cloud='cloud1',local='local2'),new)
        self.assertEqual(self.get('/native-metadata',new).json()['current_reference_count'],1)
        self.assertEqual(self.discover(self.agent,cloud='cloud1'),new)
        self.assertEqual(self.get('/native-metadata',new).json()['current_reference_count'],2)
        with self.r.db() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM native_assets WHERE asset_id=? AND agent_id=?',(old,self.agent_id)).fetchone())
            self.assertIsNotNone(db.execute('SELECT 1 FROM native_assets WHERE asset_id=? AND agent_id=?',(new,other_id)).fetchone())

    def test_revision_revoke_and_owner_route_boundaries(self):
        for suffix in ('/native-metadata','/metadata-observations','/metadata-proposal','/metadata-comparison','/metadata-approval-records'):
            self.assertEqual(self.client.get(self.root()+suffix,params={'revision':'r1'},headers=self.agent).status_code,401)
        row=self.request().json();self.assertEqual(self.finish(row).status_code,200)
        self.assertEqual(self.discover(self.agent,revision='r2'),self.asset)
        self.assertEqual(self.get('/metadata-observations/'+row['request_id']).json()['state'],'source_changed')
        self.assertEqual(self.get('/native-metadata').status_code,409)
        self.assertEqual(self.get('/native-metadata',revision='r2').json()['state'],'registered_observation')
        row=self.request(revision='r2').json()
        self.assertEqual(self.client.delete('/api/media/agents/'+self.agent_id,headers=self.owner).status_code,200)
        self.assertEqual(self.get('/metadata-observations/'+row['request_id'],revision='r2').json()['state'],'source_changed')
        self.assertEqual(self.client.post('/api/media/agent/metadata-observations/claim',headers=self.agent).status_code,401)
        self.assertEqual(self.get('/native-metadata',revision='r2').json()['state'],'no_current_authorized_reference')

    def test_gallery_and_metadata_caption_share_current_description_evidence(self):
        for key,value in [('a'*64,'A tool operates.'),('b'*64,'A tool operates. A workbench is visible.')]:
            o=Observation(asset_id=self.asset,content_revision='r1',analysis_key=key,
                representation='fast',representation_revision='r1',level='L0',start_seconds=1,end_seconds=2,
                predicate='sampled_video_description',value=value,epistemic_state='inferred',
                evidence_ids=['sha256:'+'a'*64],coverage='sampled_frames',producer='fixture:model')
            self.n.retrieval.upsert_observations({'asset_id':self.asset,'revision':'r1','observations':[o.model_dump()]},key)
        card=self.n.perception.enrich_cards([self.r.get(self.asset)])[0]['context']
        proposal=self.get('/metadata-proposal').json()
        self.assertEqual(card['description'],proposal['caption']['value'])
        self.assertEqual(card['description'],'A tool operates. A workbench is visible.')
        self.assertEqual(card['description_state'],'reconciled_sampled_description')
        self.assertFalse(proposal['writeback_allowed'])
        self.assertEqual(self.discover(self.agent,revision='r2'),self.asset)
        self.assertIsNone(self.n.perception.enrich_cards([self.r.get(self.asset)])[0]['context']['description'])

    def test_native_and_browser_share_descriptions_and_generated_keywords(self):
        from bridge.native_agents import InspectPage
        key='d'*64
        o=Observation(asset_id=self.asset,content_revision='r1',analysis_key=key,
            representation='fast',representation_revision='r1',level='L0',start_seconds=1,end_seconds=2,
            predicate='sampled_video_description',value='A tool operates on a workbench.',epistemic_state='inferred',
            evidence_ids=['sha256:'+'a'*64],coverage='sampled_frames',producer='fixture:model')
        self.n.retrieval.upsert_observations({'asset_id':self.asset,'revision':'r1','observations':[o.model_dump()]},key)
        with self.r.db() as db:
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',(key,self.asset,'r1','completed',time.time(),json.dumps({'keywords':['Tool','tool','workbench'],'observations':[o.model_dump()]}),None))
            db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',(key,self.agent_id,json.dumps({'purpose':'understanding','local_identifier':'local1'}),0))
        req=InspectPage(assets=[{'local_identifier':'local1','revision':'r1'}])
        native=self.n.inspect_page(self.agent_id,req)['assets'][0]
        card=self.n.perception.enrich_cards([self.r.get(self.asset)])[0]['context']
        self.assertEqual(native['description'],card['description'])
        self.assertEqual(native['keywords'],card['keywords'])
        self.assertEqual(card['keywords'],['Tool','workbench'])
        other=self.n.pair('Other')['agent_id']
        self.assertNotIn('description',self.n.inspect_page(other,req)['assets'][0])
        self.assertFalse(self.get('/metadata-proposal').json()['writeback_allowed'])

    def test_prior_revision_description_visible_but_not_current_evidence(self):
        from bridge.native_agents import InspectPage
        from bridge.metadata_proposals import display_context, sampled_context, understanding_gaps
        key='f'*64
        value='A detailed historical view of a machine and tools on a workbench.'
        o=Observation(asset_id=self.asset,content_revision='r1',analysis_key=key,
            representation='fast',representation_revision='r1',level='L0',start_seconds=1,end_seconds=2,
            predicate='sampled_video_description',value=value,epistemic_state='inferred',
            evidence_ids=['sha256:'+'a'*64],coverage='sampled_frames',producer='fixture:model')
        self.n.retrieval.upsert_observations({'asset_id':self.asset,'revision':'r1','observations':[o.model_dump()]},key)
        with self.r.db() as db:
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',(key,self.asset,'r1','completed',time.time(),json.dumps({'keywords':['machine','tools'],'observations':[o.model_dump()]}),None))
            db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',(key,self.agent_id,json.dumps({'purpose':'understanding','local_identifier':'local1'}),0))
        self.assertEqual(self.discover(self.agent,revision='r2'),self.asset)
        with self.r.db() as db:
            current=sampled_context(db,self.asset,'r2')
            self.assertIsNone(current['description'])
            self.assertIn('description_missing',understanding_gaps(current)['gaps'])
            restored=display_context(db,self.asset,'r2')
            self.assertEqual(restored['historical_context']['description'],value)
            self.assertEqual(restored['keywords'],[])
        req=InspectPage(assets=[{'local_identifier':'local1','revision':'r2'}])
        native=self.n.inspect_page(self.agent_id,req)['assets'][0]
        self.assertIn('Previous revision',native['description'])
        self.assertIn(value,native['description'])
        self.assertEqual(native['semantic_source'],'historical_revision_observation')
        card=self.n.perception.enrich_cards([self.r.get(self.asset)])[0]['context']
        self.assertEqual(card['historical_context']['keywords'],['machine','tools'])
        self.assertIsNone(card['description'])
        self.assertIsNone(self.get('/metadata-proposal',revision='r2').json()['caption']['value'])
        with self.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(self.agent_id,))
        with self.r.db() as db:self.assertNotIn('historical_context',display_context(db,self.asset,'r2'))

    def test_video_catalog_filters_before_pagination(self):
        for i in range(51):
            ref={'local_identifier':'still'+str(i),'revision':'r1','filename':'z-image-'+str(i)+'.jpeg',
                 'media_type':'image','duration':0,'width':1920,'height':1080}
            r=self.client.post('/api/media/agent/discover',headers=self.agent,json={'assets':[ref]})
            self.assertEqual(r.status_code,200,r.text)
        rows=self.r.catalog('',0,'video')
        self.assertEqual([a['asset_id'] for a in rows],[self.asset])
        self.assertEqual(len(self.r.catalog('',0,'image')),50)
        self.assertEqual(len(self.r.catalog('',50,'image')),1)

    def test_global_enrichment_admits_unselected_video_and_preserves_scope(self):
        from bridge.progressive import IndexingPolicy
        from bridge.native_agents import VisionResult
        with self.r.db() as db:
            raw=db.execute('SELECT payload FROM native_assets WHERE asset_id=?',(self.asset,)).fetchone()[0]
            payload=json.loads(raw);payload['capture_kind']='camera'
            db.execute('UPDATE native_assets SET payload=? WHERE asset_id=?',(json.dumps(payload),self.asset))
            db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',('visual',self.asset,'r1','completed',time.time(),json.dumps({'purpose':'direct_perception'}),None))
        calls=[]
        async def analyze(asset,**kwargs):
            calls.append((asset,kwargs));return {'key':'semantic','state':'queued'}
        self.n.analyze=analyze
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True)
        self.assertTrue(asyncio.run(self.n.indexer.enrich(policy)))
        self.assertEqual(calls,[(self.asset,{'purpose':'understanding','hydrate':True,'expected_revision':'r1'})])
        self.assertFalse(asyncio.run(self.n.indexer.enrich(policy)))
        self.assertEqual(VisionResult(description='A tool operates.',keywords=[' Tool ','tool','work  bench','']).keywords,['Tool','work bench'])

    def test_progressive_enrichment_reuses_completed_authorized_run(self):
        from bridge.progressive import IndexingPolicy
        key='c'*64
        o=Observation(asset_id=self.asset,content_revision='r1',analysis_key=key,
            representation='fast',representation_revision='r1',level='L0',start_seconds=1,end_seconds=2,
            predicate='sampled_video_description',value='A metal tool operates on a wooden workbench beside a vise and a collection of small hand tools. The camera shows the tool from the side as the workpiece moves steadily beneath it in the sampled frames.',epistemic_state='inferred',
            evidence_ids=['sha256:'+'a'*64],coverage='sampled_frames',producer='fixture:model')
        self.n.retrieval.upsert_observations({'asset_id':self.asset,'revision':'r1','observations':[o.model_dump()]},key)
        with self.r.db() as db:
            raw=db.execute('SELECT payload FROM native_assets WHERE asset_id=?',(self.asset,)).fetchone()[0]
            payload=json.loads(raw);payload['capture_kind']='camera'
            db.execute('UPDATE native_assets SET payload=? WHERE asset_id=?',(json.dumps(payload),self.asset))
            db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',('visual',self.asset,'r1','completed',time.time(),json.dumps({'purpose':'direct_perception'}),None))
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',(key,self.asset,'r1','completed',time.time(),json.dumps({'observations':[o.model_dump()],'keywords':['tool','workbench','vise','wood','metal','hand tools','workpiece','machinery']}),None))
            db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',(key,self.agent_id,json.dumps({'purpose':'understanding','local_identifier':'local1'}),0))
        async def forbidden(*args,**kwargs):raise AssertionError('Unnecessary resampling')
        self.n.analyze=forbidden
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True,asset_ids=[self.asset])
        self.assertTrue(asyncio.run(self.n.indexer.enrich(policy)))
        with self.r.db() as db:
            row=db.execute('SELECT state,attempts,job_key FROM semantic_enrichment WHERE asset_id=?',(self.asset,)).fetchone()
            self.assertEqual(tuple(row),('completed',0,key))

    def test_rich_caption_missing_keywords_hydrates_text_only(self):
        from bridge.progressive import IndexingPolicy
        key='c'*64
        o=Observation(asset_id=self.asset,content_revision='r1',analysis_key=key,
            representation='fast',representation_revision='r1',level='L0',start_seconds=1,end_seconds=2,
            predicate='sampled_video_description',value='A metal tool operates on a wooden workbench beside a vise and a collection of small hand tools. The camera shows the tool from the side as the workpiece moves steadily beneath it in the sampled frames.',epistemic_state='inferred',
            evidence_ids=['sha256:'+'a'*64],coverage='sampled_frames',producer='fixture:model')
        self.n.retrieval.upsert_observations({'asset_id':self.asset,'revision':'r1','observations':[o.model_dump()]},key)
        with self.r.db() as db:
            raw=db.execute('SELECT payload FROM native_assets WHERE asset_id=?',(self.asset,)).fetchone()[0]
            payload=json.loads(raw);payload['capture_kind']='camera'
            db.execute('UPDATE native_assets SET payload=? WHERE asset_id=?',(json.dumps(payload),self.asset))
            db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',('visual',self.asset,'r1','completed',time.time(),json.dumps({'purpose':'direct_perception'}),None))
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',(key,self.asset,'r1','completed',time.time(),json.dumps({'observations':[o.model_dump()]}),None))
            db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',(key,self.agent_id,json.dumps({'purpose':'understanding','local_identifier':'local1'}),0))
        def vision(profile,endpoint,body):
            self.assertEqual(endpoint,'/api/chat')
            self.assertNotIn('images',body['messages'][0])
            self.assertEqual(body['keep_alive'],0)
            return {'message':{'content':json.dumps({'keywords':['metal tool','wooden workbench','vise','hand tools','workpiece','camera','side','sampled frames','fabricated location']})}}
        self.n.vision=vision
        async def forbidden(*args,**kwargs):raise AssertionError('Unnecessary resampling')
        self.n.analyze=forbidden
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True,asset_ids=[self.asset])
        self.assertTrue(asyncio.run(self.n.indexer.enrich(policy)))
        with self.r.db() as db:
            row=db.execute('SELECT state,attempts,job_key FROM semantic_enrichment WHERE asset_id=?',(self.asset,)).fetchone()
            self.assertEqual(tuple(row),('completed',1,key))
            from bridge.metadata_proposals import sampled_context
            context=sampled_context(db,self.asset,'r1')
            self.assertEqual(len(context['keywords']),8)
            self.assertNotIn('fabricated location',context['keywords'])

    def test_weak_completed_evidence_admits_one_versioned_upgrade(self):
        from bridge.progressive import IndexingPolicy
        key='c'*64
        o=Observation(asset_id=self.asset,content_revision='r1',analysis_key=key,
            representation='fast',representation_revision='r1',level='L0',start_seconds=1,end_seconds=2,
            predicate='sampled_video_description',value='A tool operates.',epistemic_state='inferred',
            evidence_ids=['sha256:'+'a'*64],coverage='sampled_frames',producer='fixture:model')
        self.n.retrieval.upsert_observations({'asset_id':self.asset,'revision':'r1','observations':[o.model_dump()]},key)
        with self.r.db() as db:
            raw=db.execute('SELECT payload FROM native_assets WHERE asset_id=?',(self.asset,)).fetchone()[0]
            payload=json.loads(raw);payload['capture_kind']='camera'
            db.execute('UPDATE native_assets SET payload=? WHERE asset_id=?',(json.dumps(payload),self.asset))
            db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',('visual',self.asset,'r1','completed',time.time(),json.dumps({'purpose':'direct_perception'}),None))
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',(key,self.asset,'r1','completed',time.time(),json.dumps({'observations':[o.model_dump()]}),None))
            db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',(key,self.agent_id,json.dumps({'purpose':'understanding','local_identifier':'local1'}),0))
        calls=[]
        async def analyze(*args,**kwargs):calls.append(kwargs);return {'key':'upgrade','state':'queued'}
        self.n.analyze=analyze
        with self.r.db() as db:db.execute('INSERT INTO semantic_enrichment VALUES(?,?,"completed",1,?,12345)',(self.asset,'r1',key))
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True,asset_ids=[self.asset])
        self.assertTrue(asyncio.run(self.n.indexer.enrich(policy)))
        with self.r.db() as db:
            row=db.execute('SELECT state,attempts,job_key FROM semantic_enrichment WHERE asset_id=?',(self.asset,)).fetchone()
            self.assertEqual(tuple(row),('queued',2,'upgrade'))
        self.assertEqual(calls,[{'purpose':'understanding','hydrate':True,'expected_revision':'r1'}])
        self.assertFalse(asyncio.run(self.n.indexer.enrich(policy)))

    def test_gap_matrix_and_persisted_neighbors_are_revision_bound(self):
        from bridge.progressive import IndexingPolicy
        from bridge.metadata_proposals import hydration_status
        target=self.discover(self.agent,local='local2')
        space=json.dumps({'model':'fixture','dimensions':3},sort_keys=True)
        with self.r.db() as db:
            for aid,key in [(self.asset,'a'*64),(target,'b'*64)]:
                self.n.retrieval._write(db,key+':visual:0',aid,'r1',space,'L3','apple_photos',
                    {'value':'Sampled frame','level':'L3','coverage':'sampled_frames'},[1.,0.,0.])
            db.execute('UPDATE retrieval_records SET synced=1 WHERE vector IS NOT NULL')
            gaps=hydration_status(db,self.asset,'r1')
            self.assertIn('description_missing',gaps['gaps'])
            self.assertIn('keywords_missing',gaps['gaps'])
            self.assertEqual(gaps['fields']['visual_vectors'],'available')
        policy=IndexingPolicy(enabled=True,asset_ids=[self.asset,target])
        self.assertTrue(self.n.production.hydrate_related(policy))
        with self.r.db() as db:
            row=db.execute("SELECT payload FROM media_relationships WHERE id LIKE 'visual-neighbors:%'").fetchone()
            record=json.loads(row[0]);origin=record['asset_id']
            self.assertEqual(len(record['neighbors']),1)
            other=record['neighbors'][0]['asset_id']
            self.assertEqual(self.n.production.visual_neighbors(db,origin,'r1')['neighbors'][0]['asset_id'],other)
        with self.r.db() as db:
            db.execute("UPDATE media_assets SET revision='r2' WHERE id=?",(other,))
            self.assertEqual(self.n.production.visual_neighbors(db,origin,'r1')['neighbors'],[])

    def test_initial_hydration_checkpoint_and_incremental_new_revision(self):
        from bridge.progressive import IndexingPolicy
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True)
        with self.r.db() as db:
            raw=db.execute('SELECT payload FROM native_assets WHERE asset_id=?',(self.asset,)).fetchone()[0]
            data=json.loads(raw);data['capture_kind']='camera'
            db.execute('UPDATE native_assets SET payload=? WHERE asset_id=?',(json.dumps(data),self.asset))
            db.execute('UPDATE indexing_policy SET payload=?',(policy.model_dump_json(),))
        self.assertEqual(self.n.indexer.status()['hydration_lifecycle']['phase'],'initial_backfill')
        space=json.dumps({'model':'fixture','dimensions':3},sort_keys=True)
        seed='a'*64+':visual:0'
        with self.r.db() as db:
            self.n.retrieval._write(db,seed,self.asset,'r1',space,'L3','apple_photos',{'value':'Frame','level':'L3'},[1.,0.,0.])
            self.n.retrieval._write(db,'description-vector',self.asset,'r1',space,'L0','apple_photos',{'value':'Description','level':'L0','predicate':'sampled_video_description'},[1.,0.,0.])
            db.execute('UPDATE retrieval_records SET synced=1')
            db.execute('INSERT INTO indexing_progress VALUES(?,?,?,1,0,NULL,NULL,?)',(self.asset,'r1','indexed',time.time()))
            db.execute('INSERT INTO semantic_enrichment VALUES(?,?,?,1,NULL,-1)',(self.asset,'r1','completed'))
            db.execute('INSERT INTO media_relationships VALUES(?,?)',('visual-neighbors:'+self.asset,json.dumps({'revision':'r1','node_id':seed,'space':space,'checked_at':0,'neighbors':[],'coverage':'sampled'})))
        status=self.n.indexer.status()['hydration_lifecycle']
        self.assertEqual(status['phase'],'incremental')
        self.assertTrue(status['automatic_scope_complete'])
        self.n.indexer.checkpoint_if_drained()
        self.assertIsNotNone(self.n.indexer.status()['hydration_lifecycle']['initial_checkpoint'])
        self.n.production.last_neighbor_scan=0
        self.assertFalse(self.n.production.hydrate_related(policy))
        added=self.discover(self.agent,local='new-video')
        with self.r.db() as db:
            raw=db.execute('SELECT payload FROM native_assets WHERE asset_id=?',(added,)).fetchone()[0]
            data=json.loads(raw);data['capture_kind']='camera'
            db.execute('UPDATE native_assets SET payload=? WHERE asset_id=?',(json.dumps(data),added))
        status=self.n.indexer.status()['hydration_lifecycle']
        self.assertEqual(status['phase'],'incremental_catchup')
        self.assertEqual(status['counts']['ready'],1)
        self.assertEqual(status['counts']['pending'],1)

    def test_actual_retrieval_context_comparison_approval_and_synthetic_audit(self):
        key='d'*64
        observation=Observation(asset_id=self.asset,content_revision='r1',analysis_key=key,
            representation='fast',representation_revision='r1',level='L0',start_seconds=1,end_seconds=2,
            predicate='sampled_video_description',value='A tool on a workbench',epistemic_state='inferred',
            evidence_ids=['sha256:'+'a'*64],coverage='sampled_frames',producer='fixture:model')
        self.r.observations.append(observation)
        self.n.retrieval.upsert_observations({'asset_id':self.asset,'revision':'r1','observations':[observation.model_dump()]},key)
        space={'modality':'shared_text_visual','dimensions':2,'model':'fixture'}
        nodes=[]
        with self.r.db() as db:
            for i in (1,2):
                node=key+':visual:'+str(i);nodes.append(node)
                payload={'value':'Direct visual evidence; no generated description','level':'L3',
                         'start_seconds':i,'end_seconds':i,'coverage':'sampled_frames','epistemic_state':'observed',
                         'representation':'fast','evidence_ids':['sha256:'+hashlib.sha256(str(i).encode()).hexdigest()],
                         'sampling':{},'producer':space}
                self.n.retrieval._write(db,node,self.asset,'r1',json.dumps(space,sort_keys=True),'L3','apple_photos',payload,[1.,0.])
        # Cached synthetic encoder vectors only. Exercise the production classifier/writer.
        def encoder(path,body=None):
            if path!='/space':raise AssertionError('Unexpected model request')
            return space
        self.n.perception.call=encoder
        self.n.tags.vocabulary=lambda actual:({name:[1.,0.] if name=='workshop' else [0.,1.] for name in VOCABULARY},True)
        self.assertEqual(self.n.tags.classify(2,True,nodes)['vectors_scored'],2)
        def context(value):
            res=self.client.post('/api/assets/'+self.asset+'/context',headers=self.owner,
                json={'revision':'r1','confirmed':True,'visibility':'private','facts':[{'kind':'activity','value':value}]})
            self.assertEqual(res.status_code,200,res.text)
        context('woodworking')
        prop=self.get('/metadata-proposal');self.assertEqual(prop.status_code,200,prop.text)
        p=prop.json();self.assertEqual(p['caption']['value'],'A tool on a workbench')
        self.assertEqual({k['value'] for k in p['keywords']['items']},{'workshop','woodworking'})
        self.assertEqual(p['operator_context'][0]['value'],'woodworking')
        row=self.request().json();self.assertEqual(self.finish(row).status_code,200)
        c=self.get('/metadata-comparison').json()
        self.assertEqual(c['caption']['action'],'review_addition')
        self.assertEqual([k['value'] for k in c['keywords']['additions']],['woodworking'])
        body={**{k:c[k] for k in PINS},'revision':'r1','confirmed':True,'selection':{'caption':True,'keywords':['woodworking']}}
        self.assertEqual(self.client.post(self.root()+'/metadata-approval-records',headers=self.owner,json=body).status_code,403)
        with patch.dict(os.environ,{FLAG:'true'}):
            result=self.client.post(self.root()+'/metadata-approval-records',headers=self.owner,json=body)
            self.assertEqual(result.status_code,200,result.text);a=result.json()
            self.assertFalse(a['writeback_allowed'])
            receipt={'execution_id':'1'*32,'grant_id':'2'*32,'approval_record_id':a['record_id'],
                'intent_id':a['intent_id'],'asset_id':self.asset,'revision_before':'r1','revision_after':'r2',
                'started_at':self.now,'finished_at':self.now,'outcome':'verified','submission_attempted':True}
            audit=SyntheticMutationAudit(synthetic_only=True,clock=lambda:self.now)
            try:
                r=audit.record(a,c,receipt)
                self.assertEqual(r['state'],'provider_reported_match_unverified')
                v=audit.verify(r['execution_id'],{'read_id':'3'*32,'receipt_id':r['receipt_id'],'asset_id':self.asset,
                    'revision_before':'r2','revision_after':'r2','observed_at':self.now,
                    'caption':'A tool on a workbench','keywords':['Workshop','woodworking']})
                self.assertEqual(v['state'],'synthetic_values_match');self.assertFalse(v['photos_mutated'])
            finally:audit.close()
            context('fabrication')
            changed=self.get('/metadata-comparison').json()
            self.assertNotEqual(changed['comparison_id'],c['comparison_id'])
            self.assertEqual(changed['operator_context'][0]['value'],'fabrication')
            self.assertEqual(self.get('/metadata-approval-records/'+a['record_id']).json()['state'],'invalidated')
            self.assertEqual(self.client.post(self.root()+'/metadata-approval-records',headers=self.owner,json=body).status_code,409)
        self.assertFalse(self.r.get(self.asset)['privacy']['publishing_allowed'])
        self.assertEqual(self.r.get(self.asset)['revision'],'r1')
        self.assertEqual(self.client.post('/api/media/agent/metadata-approval-records/claim',headers=self.agent).status_code,404)
        with self.r.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='synthetic_mutation_audit'").fetchone())
