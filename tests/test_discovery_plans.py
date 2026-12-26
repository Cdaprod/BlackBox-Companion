import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from bridge.discovery_plans import DiscoveryPlans,candidate,identity

def relation():
    return {'kind':'shared_inferred_concepts','relationship_id':'rel1','shared_concepts':['tools','workshop'],
            'sources':[{'asset_id':'b','revision':'r1','selection_id':'cb'},{'asset_id':'a','revision':'r1','selection_id':'ca'}]}

class Runtime:
    def __init__(self,path):self.path=path;self.assets={x:{'revision':'r1','source':'apple_photos','media_type':'video'} for x in ('a','b')}
    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path)
        try:
            with db:yield db
        finally:db.close()
    def get(self,key):return self.assets[key]

class Production:
    def __init__(self,r):self.r=r;self.relations=[relation()];self.drafts=[]
    def relationships(self,rows=None):
        return {'relationships':self.relations if rows is None else [dict(json.loads(raw),relationship_id=key) for key,raw in rows]}
    def compose_discovery(self,plan):self.drafts.append(plan);return {'draft':True}

class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.p=Production(Runtime(Path(temp.name)/'test.sqlite'))
        self.s=DiscoveryPlans(self.p)
    def test_persistence_replay_and_review(self):
        self.assertEqual(self.s.reconcile(),1)
        self.assertEqual(self.s.reconcile(),0)
        service=DiscoveryPlans(self.p)
        plan=service.list()['discoveries'][0]
        self.assertEqual([x['asset_id'] for x in plan['sources']],['a','b'])
        self.assertFalse(plan['render_authorized'])
        self.assertTrue(service.draft(plan['opportunity_id'])['draft'])
    def test_stale_retained_but_never_actionable(self):
        self.s.reconcile();key=self.s.list()['discoveries'][0]['opportunity_id']
        self.p.r.assets['a']['revision']='r2'
        self.assertEqual(self.s.list()['discoveries'],[])
        with self.assertRaises(ValueError):self.s.draft(key)
        with self.p.r.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM discovery_plans').fetchone()[0],1)
    def test_cache_eviction_preserves_current_persisted_evidence(self):
        self.s.reconcile();self.p.relations=[]
        self.assertEqual(len(self.s.list()['discoveries']),1)
    def test_revoked_native_reference(self):
        self.s.reconcile();self.p.r.assets['a'].pop('media_type')
        self.assertEqual(self.s.list()['discoveries'],[])
    def test_limited_discoveries_skip_stale_prefix_without_full_enrichment(self):
        from unittest.mock import patch
        from bridge.discovery_plans import canonical
        for i in range(10):
            r=relation();r['relationship_id']='rel'+str(i)
            plan=candidate(r)
            with self.p.r.db() as db:db.execute('INSERT INTO discovery_plans VALUES(?,?)',(identity(plan),canonical(plan)))
        invalid={'rel9','rel8'}
        original=self.p.relationships
        def scoped(rows=None):
            result=original(rows)
            return {'relationships':[r for r in result['relationships'] if r['relationship_id'] not in invalid]}
        with patch.object(self.p,'relationships',side_effect=scoped) as calls:
            page=self.s.list(limit=2)['discoveries']
            self.assertEqual([p['relationship_id'] for p in page],['rel7','rel6'])
            self.assertEqual(calls.call_count,2)
            self.assertTrue(all(len(call.args[0])<=2 for call in calls.call_args_list))
        with self.assertRaises(ValueError):self.s.list(limit=0)

    def test_saved_discovery_pages_bound_raw_rows_and_exact_lookup(self):
        from unittest.mock import patch
        from bridge.discovery_plans import canonical
        keys={}
        for i in range(8):
            r=relation();r['relationship_id']='rel'+str(i)
            plan=candidate(r);keys[i]=identity(plan)
            with self.p.r.db() as db:
                db.execute('INSERT INTO discovery_plans VALUES(?,?)',(keys[i],canonical(plan)))
        original=self.p.relationships
        def scoped(rows=None):
            result=original(rows)
            return {'relationships':[r for r in result['relationships'] if r['relationship_id'] not in {'rel7','rel6'}]}
        with patch.object(self.p,'relationships',side_effect=scoped) as calls:
            first=self.s.page(2)
            self.assertEqual(first['discoveries'],[])
            self.assertEqual(first['scanned_rows'],2)
            self.assertIsNotNone(first['next_before'])
            second=self.s.page(2,first['next_before'])
            self.assertEqual([p['opportunity_id'] for p in second['discoveries']],[keys[5],keys[4]])
            self.assertEqual(calls.call_count,2)
            self.assertTrue(all(len(call.args[0])<=2 for call in calls.call_args_list))
            calls.reset_mock()
            self.assertEqual(self.s.get(keys[1])['opportunity_id'],keys[1])
            self.assertEqual(calls.call_count,1)
            self.assertEqual(len(calls.call_args.args[0]),1)
            # Exact identity lookup must survive more than one listing window.
            with self.p.r.db() as db:
                db.executemany('INSERT INTO discovery_plans VALUES(?,?)',
                               [('padding-'+str(i),'{}') for i in range(201)])
            self.assertEqual(self.s.get(keys[1])['opportunity_id'],keys[1])
            self.assertIsNone(self.s.get(keys[7]))
            self.assertTrue(self.s.draft(keys[1])['draft'])
            self.p.r.assets['a']['revision']='r2'
            self.assertIsNone(self.s.get(keys[1]))
            with self.assertRaises(ValueError):self.s.draft(keys[1])
        for limit,before in ((0,None),(21,None),(2,0),(2,'bad')):
            with self.assertRaises(ValueError):self.s.page(limit,before)

    def test_chapter_review_evidence_is_exact_and_deterministic(self):
        from bridge.discovery_plans import chapter_review_evidence, contextual_delivery
        source={'asset_id':'a','revision':'r1','duration_seconds':20,'capture_time_ms':1000,
            'time_basis':'typed_provider_creation_date','evidence':[
                {'record_id':'speech1','modality':'speech','start_seconds':1,'end_seconds':4,
                 'excerpt':'Assemble the cabinet','provenance':'native_speech'},
                {'record_id':'poster','modality':'visual','start_seconds':None,'end_seconds':None,
                 'excerpt':'Unobserved timing','provenance':'poster'}]}
        contextual_delivery([source])
        scene={k:source['scene_intervals'][0][k] for k in
            ('asset_id','revision','start_us','end_us','evidence_id','evidence_modality','interval_basis')}
        index={(v['asset_id'],v['revision'],v['evidence_id'],v['start_us'],v['end_us']):v
               for v in source['scene_intervals']}
        result=chapter_review_evidence([scene],index)
        self.assertEqual(result,chapter_review_evidence([scene],index))
        self.assertEqual(result['suggested_title'],'Assemble the cabinet')
        self.assertEqual(result['references'][0]['evidence_id'],'speech1')
        self.assertEqual(result['references'][0]['start_us'],1000000)
        self.assertFalse(result['narrative_verified'])
        self.assertFalse(result['render_authorized'])
        self.assertNotIn('Unobserved timing',str(result))
        for changes in ({'revision':'r2'},{'start_us':0},{'evidence_id':'poster'},{'evidence_modality':'visual'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                chapter_review_evidence([{**scene,**changes}],index)

    def test_chapter_projection_keeps_existing_plan_identity(self):
        from unittest.mock import patch
        from bridge.discovery_plans import contextual_chapter_proposal, contextual_editorial_proposal, canonical
        sources=[]
        with self.p.r.db() as db:
            db.executescript("CREATE TABLE contextual_relationships(id TEXT,payload TEXT,state TEXT,kind TEXT);"
                             "CREATE TABLE indexing_policy(id INTEGER,payload TEXT);"
                             "CREATE TABLE retrieval_records(id TEXT,payload TEXT);")
            for asset in ('a','b'):
                node='speech-'+asset
                observation={'modality':'audio','predicate':'spoken_text',
                    'start_seconds':1,'end_seconds':4,'value':'Cabinet assembly '+asset,
                    'provenance':'native_speech'}
                db.execute('INSERT INTO retrieval_records VALUES(?,?)',(node,json.dumps(observation)))
                sources.append({'asset_id':asset,'revision':'r1','evidence':[{'record_id':node,'channel':'text'}]})
            group={'kind':'contextual_collection_candidate','sources':sources,'title':'Workshop','discovery_type':'project'}
            key=identity(group)
            db.execute('INSERT INTO contextual_relationships VALUES(?,?,?,?)',(key,canonical(group),'current',group['kind']))
            with patch('bridge.discovery_plans.RelationshipLedger.valid',return_value=True), patch(
                    'bridge.discovery_plans.current_source',return_value=[{'duration':10}]):
                original=contextual_editorial_proposal(db,key)
                report=contextual_chapter_proposal(db,key)
                self.assertEqual(report,contextual_chapter_proposal(db,key))
                self.assertEqual(report['chapter_count'],1)
                chapter=report['chapters'][0]
                plan=chapter['plan']
                self.assertEqual(plan['scenes'],original['scenes'])
                self.assertEqual(plan['plan_id'],identity({k:v for k,v in plan.items()
                    if k not in ('plan_id','draft_available')}))
                evidence=chapter['review_evidence']
                self.assertEqual(evidence['suggested_title'],'Cabinet assembly a')
                self.assertEqual([r['evidence_id'] for r in evidence['references']],['speech-a','speech-b'])
                self.assertFalse(evidence['narrative_verified'])
                self.assertFalse(report['execution_authorized'])
                title=report['group_review_title']
                self.assertEqual(title['suggested_title'],'assembly · cabinet')
                self.assertFalse(title['narrative_verified'])
                self.assertTrue(title['requires_review'])
                self.assertEqual(set(title['term_evidence']),{'assembly','cabinet'})
                for refs in title['term_evidence'].values():
                    self.assertEqual({r['asset_id'] for r in refs},{'a','b'})
                    self.assertTrue(all(r in evidence['references'] for r in refs))
                self.assertEqual(report['chapter_plan_id'],identity({k:v for k,v in report.items()
                    if k!='chapter_plan_id'}))

    def test_group_title_requires_independent_timed_sources(self):
        from bridge.discovery_plans import group_review_title
        a={'asset_id':'a','revision':'r1','evidence_id':'a1','start_us':0,'end_us':1000000,
           'evidence_modality':'visual','interval_basis':'observed_interval','excerpt':'Cabinet assembly'}
        b={**a,'asset_id':'b','evidence_id':'b1','interval_basis':'observed_interval'}
        chapters=lambda refs:[{'review_evidence':{'references':refs}}]
        self.assertIsNone(group_review_title(chapters([a,{**a,'evidence_id':'a2'}]))['suggested_title'])
        self.assertIsNone(group_review_title(chapters([a,{**b,'excerpt':'Garden flowers'}]))['suggested_title'])
        self.assertIsNone(group_review_title(chapters([a,{**b,'interval_basis':'point_observation'}]))['suggested_title'])
        self.assertEqual(group_review_title(chapters([a,b])),group_review_title(chapters([b,a])))
        self.assertEqual(group_review_title(chapters([a,b]))['suggested_title'],'assembly · cabinet')

    def test_invalid_relationship_container_is_ignored(self):
        for value in (None,[],42,'invalid'):
            self.assertIsNone(candidate(value))
        self.p.relations.insert(0,None)
        self.assertEqual(self.s.reconcile(),1)

    def test_bad_source_and_generic_pair(self):
        r=relation();r['sources'][1]['asset_id']='b';self.assertIsNone(candidate(r))
        r=relation();r['shared_concepts']=['tools','tools'];self.assertIsNone(candidate(r))
    def test_tampered_payload_does_not_execute(self):
        self.s.reconcile()
        with self.p.r.db() as db:db.execute("UPDATE discovery_plans SET payload='{}'")
        self.assertEqual(self.s.list()['discoveries'],[])

    def test_event_archive_retains_capture_clock_and_concat_clock(self):
        from bridge.discovery_plans import event_review_manifest
        group={'sources':[
            {'asset_id':'c','revision':'r1','capture_time_ms':14000,'duration_seconds':8,'time_basis':'typed_provider_creation_date'},
            {'asset_id':'a','revision':'r1','capture_time_ms':1000,'duration_seconds':10,'time_basis':'typed_provider_creation_date'},
            {'asset_id':'b','revision':'r1','capture_time_ms':8000,'duration_seconds':3,'time_basis':'typed_provider_creation_date'},
        ]}
        timeline=event_review_manifest(group,{},mode='archive')['capture_timeline']
        self.assertEqual([s['asset_id'] for s in timeline['sources']],['a','b','c'])
        self.assertEqual([s['capture_offset_us'] for s in timeline['sources']],[0,7000000,13000000])
        self.assertEqual([s['sequence_start_us'] for s in timeline['sources']],[0,10000000,13000000])
        self.assertEqual([s['gap_from_prior_coverage_us'] for s in timeline['sources']],[None,-3000000,3000000])
        self.assertEqual(timeline['sequence_duration_us'],21000000)
        self.assertEqual(timeline['capture_span_us'],21000000)
        self.assertFalse(timeline['continuity_verified'])
        self.assertFalse(timeline['acquisition_authorized'])
        self.assertFalse(timeline['render_authorized'])
        self.assertEqual(timeline,event_review_manifest(group,{},mode='archive')['capture_timeline'])
        duplicate={'sources':group['sources']+[dict(group['sources'][0],revision='r2')]}
        with self.assertRaises(ValueError):event_review_manifest(duplicate,{},mode='archive')


    def test_timeline_overlap_projection_retains_paired_source_spans(self):
        from bridge.discovery_plans import capture_timeline,timeline_overlap_candidates
        clock=capture_timeline([
            {'asset_id':'a','revision':'r1','capture_time_ms':1000,'duration_seconds':10},
            {'asset_id':'b','revision':'r1','capture_time_ms':8000,'duration_seconds':8}])
        def visual(key,left,right):
            return {'evidence_id':key,'evidence_fingerprint':'fp-'+key,'modality':'visual',
                    'source_interval_us':[left,right]}
        mapped=[
            {'asset_id':'a','revision':'r1','observations':[visual('a-frame',7000000,9000000)],'audio':{'grant_enabled':True}},
            {'asset_id':'b','revision':'r1','observations':[visual('b-frame',0,2000000)],'audio':{'grant_enabled':True}}]
        overlap={'first_asset_id':'a','first_revision':'r1','second_asset_id':'b','second_revision':'r1',
                 'first_interval_us':[6000000,10000000],'second_interval_us':[0,4000000],
                 'approximate_offset_us':6000000,'matched_bins':4,'similarity':.98}
        result=timeline_overlap_candidates(clock,mapped,{'overlaps':[overlap,dict(overlap,second_revision='stale')]})
        self.assertEqual(len(result['acoustic']),1)
        self.assertEqual(result['acoustic'][0]['first']['source_interval_us'],[6000000,10000000])
        self.assertEqual(result['acoustic'][0]['second']['capture_interval_us'],[7000000,11000000])
        self.assertEqual(result['acoustic'][0]['second']['sequence_interval_us'],[10000000,14000000])
        self.assertFalse(result['acoustic'][0]['alignment_verified'])
        self.assertEqual(result['visual'][0]['metadata_intersection_us'],[7000000,9000000])
        self.assertFalse(result['visual'][0]['visual_match_verified'])
        self.assertFalse(result['continuity_verified'])
        mapped[1]['audio']['grant_enabled']=False
        self.assertEqual(timeline_overlap_candidates(clock,mapped,{'overlaps':[overlap]})['acoustic'],[])

if __name__=='__main__':unittest.main()


class RecordingYearBoundaryTests(unittest.TestCase):
    def test_recordings_across_new_year_are_reconciled_once(self):
        from contextlib import contextmanager
        from bridge.discovery_plans import RelationshipLedger, year_bounds
        with tempfile.TemporaryDirectory() as tmp:
            class Runtime:
                @contextmanager
                def db(self):
                    db = sqlite3.connect(Path(tmp) / 'recordings.sqlite')
                    try:
                        with db: yield db
                    finally: db.close()
            runtime = Runtime()
            with runtime.db() as db:
                db.executescript("""CREATE TABLE media_assets(id,source,revision);
                    CREATE TABLE media_agents(id,revoked);
                    CREATE TABLE native_assets(asset_id,agent_id,local_id,payload);
                    CREATE TABLE indexing_policy(id,payload);
                    INSERT INTO indexing_policy VALUES(1,'{}');
                    INSERT INTO media_agents VALUES('owner',0);""")
                boundary = year_bounds(2025)[0]
                for asset, stamp in [('before', boundary-30000), ('after', boundary+30000)]:
                    payload = dict(local_identifier=asset, revision='r1', media_type='video',
                                   duration=10, creation_date_ms=stamp)
                    db.execute('INSERT INTO media_assets VALUES(?,?,?)',(asset,'apple_photos','r1'))
                    db.execute('INSERT INTO native_assets VALUES(?,?,?,?)',(asset,'owner',asset,json.dumps(payload)))
            ledger = RelationshipLedger(runtime)
            self.assertEqual(ledger.reconcile_capture_year(2024)['candidates'], 1)
            self.assertEqual(ledger.reconcile_capture_year(2025)['candidates'], 0)
            groups = ledger.list()['relationships']
            self.assertEqual(len(groups), 1)
            self.assertEqual([s['asset_id'] for s in groups[0]['sources']], ['before','after'])
