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

    def test_bad_source_and_generic_pair(self):
        r=relation();r['sources'][1]['asset_id']='b';self.assertIsNone(candidate(r))
        r=relation();r['shared_concepts']=['tools','tools'];self.assertIsNone(candidate(r))
    def test_tampered_payload_does_not_execute(self):
        self.s.reconcile()
        with self.p.r.db() as db:db.execute("UPDATE discovery_plans SET payload='{}'")
        self.assertEqual(self.s.list()['discoveries'],[])
if __name__=='__main__':unittest.main()
