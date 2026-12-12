"""Source-extracted, read-only production registry projection against synthetic SQLite.

Pydantic validators and capability inspections are replaced by inert test doubles.
The actual pure build_render_plan and build_render_request functions are executed.
"""
import ast
import json
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import MethodType, SimpleNamespace
from bridge.native_reference import current_native_reference, safe_json_object
from bridge.render_plan import build_render_plan
from bridge.render_request import build_render_request, PROFILE
from bridge.production import Production
from test_native_reference_guard import plan_inputs

ROOT=Path(__file__).resolve().parents[1]/'bridge'


def extracted(name):
    tree=ast.parse((ROOT/'production.py').read_text(encoding='utf-8'))
    klass=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Production')
    method=next(n for n in klass.body if isinstance(n,ast.FunctionDef) and n.name==name)
    module=ast.Module(body=[method],type_ignores=[])
    ast.fix_missing_locations(module)
    class Model:
        @staticmethod
        def model_validate(value):return value
    env={'json':json,'shutil':shutil,'time':time,'Output':Model,'Caption':Model,
         'validate_captions':lambda *_:None,'build_render_plan':build_render_plan,
         'build_render_request':build_render_request,'current_native_reference':current_native_reference,
         'safe_json_object':safe_json_object,
         'assess_execution':lambda request,plan,sources,*_: {'state':'blocked','sources':sources}}
    exec(compile(module,str(ROOT/'production.py'),'exec'),env)
    return env[name]


class Registry:
    def __init__(self,path):
        self.inventory=SimpleNamespace(path=path)
        self.native=SimpleNamespace(retrieval=SimpleNamespace(governor=SimpleNamespace(status=lambda:{})))
        with self.db() as db:
            db.executescript('''
CREATE TABLE media_assets(id TEXT PRIMARY KEY,source TEXT,revision TEXT);
CREATE TABLE native_assets(asset_id TEXT,agent_id TEXT,payload TEXT);
CREATE TABLE media_agents(id TEXT PRIMARY KEY,last_seen REAL,revoked INTEGER);
CREATE TABLE recipe_revisions(id TEXT PRIMARY KEY,payload TEXT);
CREATE TABLE virtual_clips(id TEXT PRIMARY KEY,payload TEXT);
CREATE TABLE composition_revisions(id TEXT PRIMARY KEY,composition_id TEXT,parent_id TEXT,payload TEXT);
CREATE TABLE compositions(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE render_requests(revision_id TEXT PRIMARY KEY,payload TEXT,cancelled INTEGER);
CREATE TABLE media_representations(asset_id TEXT,kind TEXT,payload TEXT);
''')

    @contextmanager
    def db(self):
        db=sqlite3.connect(self.inventory.path)
        try:
            with db:yield db
        finally:db.close()


class NativeRegistryProjectionTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.registry=Registry(Path(temporary.name)/'test.sqlite3')
        self.composition,self.recipes,self.selections,self.sources=plan_inputs()
        self.revision=self.composition['revision_id']
        with self.registry.db() as db:
            for asset in ('a','b'):
                db.execute('INSERT INTO media_assets VALUES(?,?,?)',(asset,'apple_photos','r1'))
                db.execute('INSERT INTO media_agents VALUES(?,?,0)',('agent:'+asset,time.time()))
                db.execute('INSERT INTO native_assets VALUES(?,?,?)',
                           (asset,'agent:'+asset,json.dumps(self.sources[asset]['references'][0])))
                db.execute('INSERT INTO recipe_revisions VALUES(?,?)',('recipe:'+asset,
                           json.dumps(self.recipes['recipe:'+asset])))
                db.execute('INSERT INTO virtual_clips VALUES(?,?)',('clip:'+asset,
                           json.dumps(self.selections['clip:'+asset])))
            db.execute('INSERT INTO composition_revisions VALUES(?,?,?,?)',
                       (self.revision,self.composition['composition_id'],None,
                        json.dumps({'content':self.composition['content'],
                                    'content_hash':self.composition['content_hash']})))
            db.execute('INSERT INTO compositions VALUES(?,?)',
                       (self.composition['composition_id'],self.revision))
        self.service=SimpleNamespace(r=self.registry,capabilities=SimpleNamespace(latest_for_plan=lambda *_:{}))
        self.service.validate_contextual_origin=Production.validate_contextual_origin
        self.registry.get=lambda asset_id:{'revision':'r1','filename':asset_id+'.mov'}
        self.service._render_plan=MethodType(extracted('_render_plan'),self.service)
        self.service.composition=MethodType(extracted('composition'),self.service)
        self.service.media_preflight=MethodType(extracted('media_preflight'),self.service)
        self.plan=self.read_plan()
        request=build_render_request(self.plan,self.plan['plan_id'],PROFILE,'none',True)
        with self.registry.db() as db:
            db.execute('INSERT INTO render_requests VALUES(?,?,0)',(self.revision,json.dumps(request)))

    def read_plan(self):
        with self.registry.db() as db:return self.service._render_plan(db,self.revision)

    def add_ref(self,payload,asset='a',agent='agent:other',last_seen=None):
        with self.registry.db() as db:
            db.execute('INSERT OR IGNORE INTO media_agents VALUES(?,?,0)',
                       (agent,time.time() if last_seen is None else last_seen))
            db.execute('INSERT INTO native_assets VALUES(?,?,?)',(asset,agent,payload))

    def test_original_registry_snapshots_without_extra_cache(self):
        self.assertEqual(self.plan['state'],'metadata_preflight_passed')
        result=self.service.media_preflight(self.revision)
        self.assertEqual(result['state'],'blocked')
        self.assertEqual(len(result['sources']['a']['references']),1)

    def test_corrupt_native_rows_do_not_crash_or_authorize(self):
        for raw in ('{bad','[]','{"revision":"r1","duration":"three"}',
                    '{"revision":"r1","duration":true}',
                    '{"revision":"r1","duration":NaN}'):
            self.add_ref(raw,agent='invalid:'+str(len(raw)))
        self.assertEqual(self.read_plan()['plan_id'],self.plan['plan_id'])
        report=self.service.media_preflight(self.revision)
        self.assertEqual(len(report['sources']['a']['references']),1)
        self.assertEqual(report['state'],'blocked')

    def test_corrupt_fast_representation_is_ignored(self):
        with self.registry.db() as db:
            for raw in ('{bad','[]','{"evidence":null}'):
                db.execute('INSERT INTO media_representations VALUES(?,?,?)',('a','fast',raw))
        result=self.service.media_preflight(self.revision)
        self.assertEqual(result['sources']['a']['representations'],[])

    def test_invalid_agent_last_seen_cannot_appear_as_available(self):
        self.add_ref('{"revision":"r1","duration":4}',agent='agent:bad',last_seen='not-time')
        report=self.service.media_preflight(self.revision)
        self.assertEqual(len(report['sources']['a']['references']),1)

    def test_only_malformed_reference_fails_metadata_plan(self):
        with self.registry.db() as db:
            db.execute("DELETE FROM native_assets WHERE asset_id='a'")
        self.add_ref('[]')
        with self.assertRaises(ValueError):self.read_plan()

    def test_saved_revision_payload_cannot_override_registry_identity(self):
        for forged in ('composition_id','revision_id','parent_revision','render_authorized','media_written'):
            with self.subTest(forged=forged):
                payload={'content':self.composition['content'],
                         'content_hash':self.composition['content_hash'],forged:'attacker-override'}
                with self.registry.db() as db:
                    db.execute('UPDATE composition_revisions SET payload=? WHERE id=?',
                               (json.dumps(payload),self.revision))
                with self.assertRaisesRegex(ValueError,'Malformed composition revision'):
                    self.read_plan()

    def test_public_composition_projection_preserves_registry_identity(self):
        result=self.service.composition(self.revision)
        self.assertEqual(result['composition_id'],self.composition['composition_id'])
        self.assertEqual(result['revision_id'],self.revision)
        self.assertFalse(result['render_authorized'])
        self.assertFalse(result['media_written'])
        payload={'content':self.composition['content'],
                 'content_hash':self.composition['content_hash'],'composition_id':'forged'}
        with self.registry.db() as db:
            db.execute('UPDATE composition_revisions SET payload=? WHERE id=?',
                       (json.dumps(payload),self.revision))
        with self.assertRaisesRegex(ValueError,'Malformed composition revision'):
            self.service.composition(self.revision)

    def test_no_saved_or_original_mutations(self):
        with self.registry.db() as db:
            count_before=db.execute('SELECT count(*) FROM render_requests').fetchone()[0]
        self.service.media_preflight(self.revision)
        with self.registry.db() as db:
            count_after=db.execute('SELECT count(*) FROM render_requests').fetchone()[0]
        self.assertEqual(count_before,count_after)


if __name__=='__main__':unittest.main()
