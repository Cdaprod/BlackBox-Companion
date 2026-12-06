"""V04: source-extracted discovery, synthetic registry, no original/native access or CI."""
import ast
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from bridge.render_plan import digest

ROOT=Path(__file__).resolve().parents[1]/'bridge'


def source_method():
    tree=ast.parse((ROOT/'production.py').read_text(encoding='utf-8'))
    klass=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Production')
    method=next(n for n in klass.body if isinstance(n,ast.FunctionDef) and n.name=='discover_related')
    module=ast.Module(body=[method],type_ignores=[])
    ast.fix_missing_locations(module)
    scope={'time':time,'json':json,'digest':digest}
    exec(compile(module,str(ROOT/'production.py'),'exec'),scope)
    return scope['discover_related']


class SyntheticRegistry:
    def __init__(self,path):
        self.path=path
        self.native=SimpleNamespace(perception=SimpleNamespace(quality=SimpleNamespace(
            suggestions=lambda:{'suggestions':[{'asset_id':asset,'clip_id':'clip:'+asset,'stale':False,'start':0.,'end':3.}
                                                for asset in ('a','b')]})))
        with self.db() as db:
            db.executescript('''
                CREATE TABLE media_assets(id TEXT PRIMARY KEY,revision TEXT NOT NULL);
                CREATE TABLE retrieval_records(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,payload TEXT);
                CREATE TABLE context_nodes(node_id TEXT PRIMARY KEY,active INTEGER NOT NULL);
                CREATE TABLE media_relationships(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
            ''')

    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path)
        try:
            with db:yield db
        finally:db.close()


class RelatedDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.registry=SyntheticRegistry(Path(temp.name)/'registry.sqlite')
        self.service=SimpleNamespace(r=self.registry,last_related_scan=0)
        self.discover=source_method()
        with self.registry.db() as db:
            for asset in ('a','b'):
                db.execute('INSERT INTO media_assets VALUES(?,?)',(asset,'r1'))
                for t in (1.,2.):
                    identity='concepts:'+asset+':'+str(t)
                    payload={'start_seconds':t,'candidates':[{'label':'rain'},{'label':'street'}]}
                    db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?)',
                               (identity,asset,'r1',json.dumps(payload)))

    def run_discovery(self):
        self.service.last_related_scan=0
        return self.discover(self.service)

    def cached(self):
        with self.registry.db() as db:
            return [json.loads(row[0]) for row in db.execute('SELECT payload FROM media_relationships')]

    def modify(self,identity,payload):
        with self.registry.db() as db:
            db.execute('UPDATE retrieval_records SET payload=? WHERE id=?',
                       (payload if isinstance(payload,str) else json.dumps(payload),identity))

    def test_valid_multi_asset_evidence_generates_bounded_cache(self):
        self.assertTrue(self.run_discovery())
        relation=self.cached()[0]
        self.assertEqual(relation['shared_concepts'],['rain','street'])
        self.assertEqual(len(relation['sources']),2)
        self.assertFalse(self.run_discovery())

    def test_malformed_cached_json_is_ignored(self):
        with self.registry.db() as db:
            db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?)',
                       ('concepts:a:broken','a','r1','{broken'))
        self.assertTrue(self.run_discovery())
        self.assertEqual(len(self.cached()),1)

    def test_inactive_context_node_does_not_rebuild_relationship(self):
        with self.registry.db() as db:
            db.execute("INSERT INTO context_nodes VALUES('concepts:a:1.0',0)")
        self.assertFalse(self.run_discovery())
        self.assertEqual(self.cached(),[])

    def test_bad_candidate_type_is_not_reintroduced(self):
        self.modify('concepts:a:1.0',{'start_seconds':1.,'candidates':['rain']})
        self.assertFalse(self.run_discovery())
        self.assertEqual(self.cached(),[])

    def test_missing_and_boolean_timestamp_not_inferred(self):
        for bad in (None,True,'1.0',-1,float('inf')):
            with self.subTest(bad=bad):
                self.modify('concepts:a:1.0',{'start_seconds':bad,
                            'candidates':[{'label':'rain'},{'label':'street'}]})
                self.assertFalse(self.run_discovery())
                self.assertEqual(self.cached(),[])

    def test_missing_timestamp_is_not_zero_evidence(self):
        self.modify('concepts:a:1.0',{'candidates':[{'label':'rain'},{'label':'street'}]})
        self.assertFalse(self.run_discovery())

    def test_stale_revision_evidence_does_not_restore_suggestion(self):
        with self.registry.db() as db:
            db.execute("UPDATE media_assets SET revision='r2' WHERE id='a'")
        self.assertFalse(self.run_discovery())
        self.assertEqual(self.cached(),[])


if __name__=='__main__':unittest.main()
