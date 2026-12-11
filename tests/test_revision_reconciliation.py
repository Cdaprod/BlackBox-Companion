"""V04 cross-component reconciliation against the actual production SQLite DDL and source methods."""
import ast
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from bridge.production import ticks

ROOT = Path(__file__).resolve().parents[1] / 'bridge'


def method_ast(file, cls, name):
    tree = ast.parse((ROOT / file).read_text(encoding='utf-8'))
    klass = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    return next(n for n in klass.body if isinstance(n, ast.FunctionDef) and n.name == name)


def production_ddl(file, cls, anchor):
    scripts = [call.args[0].value for call in ast.walk(method_ast(file, cls, '__init__'))
               if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
               and call.func.attr == 'executescript' and call.args and
               isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)
               and anchor in call.args[0].value]
    if len(scripts) != 1:
        raise AssertionError('Production DDL anchor changed: ' + file)
    return scripts[0]


def extract_method(file, cls, name, environment):
    element = method_ast(file, cls, name)
    module = ast.Module(body=[element], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = dict(environment)
    exec(compile(module, str(ROOT / file), 'exec'), namespace)
    return namespace[name]


class Runtime:
    def __init__(self, path):
        self.path = path
        with self.db() as db:
            for spec in [('assets.py','Runtime','media_assets'),
                         ('native_agents.py','NativeAgents','media_agents'),
                         ('retrieval.py','Retrieval','retrieval_records'),
                         ('production.py','Production','media_relationships')]:
                db.executescript(production_ddl(*spec))

    @contextmanager
    def db(self):
        with sqlite3.connect(self.path) as db:
            yield db

    def get(self, asset_id):
        with self.db() as db:
            row = db.execute('SELECT revision FROM media_assets WHERE id=?', (asset_id,)).fetchone()
        if not row:
            raise KeyError(asset_id)
        return {'asset_id':asset_id,'revision':row[0]}


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Runtime(Path(tmp.name) / 'scratch.sqlite3')
        self.now = 100.
        self.availability = extract_method('retrieval.py','Retrieval','availability',
                                           {'time':SimpleNamespace(time=lambda:self.now)})
        self.relationships = extract_method('production.py','Production','relationships',
                                            {'json':json,'sqlite3':sqlite3,'ticks':ticks})
        self.service = SimpleNamespace(r=self.r)
        self.r.native = SimpleNamespace(perception=SimpleNamespace(enrich_cards=lambda cards:cards))
        for asset in ('a','b'):
            self.asset(asset,'r1')

    def asset(self, asset, revision):
        with self.r.db() as db:
            db.execute('INSERT OR REPLACE INTO media_assets VALUES(?,?,?,?,?,?)',
                       (asset,'apple_photos','locator:'+asset,asset+'.mov',revision,None))

    def native(self, asset, agent, revision, duration, revoked=0):
        with self.r.db() as db:
            db.execute('INSERT OR REPLACE INTO media_agents VALUES(?,?,?,?,?)',
                       (agent,agent,agent,self.now-1,revoked))
            db.execute('INSERT OR REPLACE INTO native_assets VALUES(?,?,?,?)',
                       (asset,agent,agent,json.dumps({'revision':revision,'duration':duration})))

    def duration(self, asset):
        query = next(value.value for value in ast.walk(method_ast('retrieval.py','Retrieval','search'))
                     if isinstance(value, ast.Constant) and isinstance(value.value,str)
                     and 'SELECT r.asset_id,r.payload,a.filename,a.source,r.revision' in value.value)
        with self.r.db() as db:
            db.execute('INSERT OR REPLACE INTO retrieval_records(id,asset_id,revision,space,level,provider,payload) VALUES(?,?,?,?,?,?,?)',
                       ('asset:'+asset,asset,'r1','','L0','apple_photos','{}'))
            return db.execute(query,('asset:'+asset,)).fetchone()[6]

    def test_availability_rejects_stale_and_revoked_native_references(self):
        self.native('a','agent','old',99)
        with self.r.db() as db:
            self.assertEqual(self.availability(self.service,db,'a','apple_photos')['state'],'disconnected')
        self.native('a','agent','r1',14)
        with self.r.db() as db:
            self.assertEqual(self.availability(self.service,db,'a','apple_photos')['state'],'agent_online')
            db.execute("UPDATE media_agents SET revoked=1 WHERE id='agent'")
            self.assertEqual(self.availability(self.service,db,'a','apple_photos')['state'],'disconnected')

    def test_hydration_rejects_stale_revoked_and_conflicting_durations(self):
        self.native('a','agent','old',99)
        self.assertIsNone(self.duration('a'))
        self.native('a','agent','r1',14)
        self.assertEqual(self.duration('a'),14)
        self.native('a','other','r1',42,revoked=1)
        self.assertEqual(self.duration('a'),14)
        with self.r.db() as db:
            db.execute("UPDATE media_agents SET revoked=0 WHERE id='other'")
        self.assertIsNone(self.duration('a'))

    def make_relationship(self):
        sources=[]
        with self.r.db() as db:
            for asset in ('a','b'):
                selection='clip:'+asset
                db.execute('INSERT INTO virtual_clips VALUES(?,?)',
                           (selection,json.dumps({'asset_id':asset,'revision':'r1','start':0,'end':3})))
                evidence=[]
                for at in (1.,2.):
                    identity='concepts:'+asset+':'+str(at)
                    evidence.append(identity)
                    db.execute('INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload) VALUES(?,?,?,?,?,?,?)',
                               (identity,asset,'r1','','L3','apple_photos',
                                json.dumps({'start_seconds':at,'candidates':[{'label':'rain'},{'label':'street'}]})))
                sources.append({'asset_id':asset,'revision':'r1','selection_id':selection,
                                'evidence_ids':evidence,
                                'concept_sample_times':{'rain':[1.,2.],'street':[1.,2.]}})
            db.execute('INSERT INTO media_relationships VALUES(?,?)',
                       ('relation',json.dumps({'kind':'shared_inferred_concepts',
                                               'shared_concepts':['rain','street'],'sources':sources})))

    def listed(self):
        return self.relationships(self.service)['relationships']

    def test_active_evidence_invalidation_without_deleting_provenance(self):
        self.make_relationship()
        self.assertEqual(len(self.listed()),1)
        with self.r.db() as db:
            db.execute("INSERT INTO context_nodes VALUES('concepts:a:1.0',0)")
        self.assertEqual(self.listed(),[])
        with self.r.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM media_relationships').fetchone()[0],1)
            db.execute("UPDATE context_nodes SET active=1")
        self.assertEqual(len(self.listed()),1)

    def test_changed_labels_and_selections_invalidate_cached_relationship(self):
        self.make_relationship()
        with self.r.db() as db:
            db.execute("UPDATE retrieval_records SET payload=? WHERE id='concepts:a:1.0'",
                       (json.dumps({'start_seconds':1.,'candidates':[{'label':'street'}]}),))
        self.assertEqual(self.listed(),[])
        with self.r.db() as db:
            db.execute("UPDATE retrieval_records SET payload=? WHERE id='concepts:a:1.0'",
                       (json.dumps({'start_seconds':1.,'candidates':[{'label':'rain'},{'label':'street'}]}),))
        self.assertEqual(len(self.listed()),1)
        with self.r.db() as db:
            db.execute("UPDATE virtual_clips SET payload=? WHERE id='clip:a'",
                       (json.dumps({'asset_id':'a','revision':'old'}),))
        self.assertEqual(self.listed(),[])

    def test_duration_scalar_type_and_range_rejected(self):
        for value in ('twelve','12',True,-5,0,None,1e999):
            self.native('a','agent','r1',value)
            self.assertIsNone(self.duration('a'), 'Invalid duration accepted: %r' % value)
        self.native('a','agent','r1',12.5)
        self.assertEqual(self.duration('a'),12.5)

    def test_duplicate_shared_concepts_do_not_inflate_reconciliation(self):
        self.make_relationship()
        with self.r.db() as db:
            relation=json.loads(db.execute('SELECT payload FROM media_relationships').fetchone()[0])
            relation['shared_concepts'].append('rain')
            db.execute('UPDATE media_relationships SET payload=?',(json.dumps(relation),))
        self.assertEqual(self.listed(),[])

    def test_missing_evidence_sample_timestamp_is_not_assumed_zero(self):
        self.make_relationship()
        with self.r.db() as db:
            db.execute("UPDATE retrieval_records SET payload=? WHERE id='concepts:a:1.0'",
                       (json.dumps({'candidates':[{'label':'rain'},{'label':'street'}]}),))
            relation=json.loads(db.execute('SELECT payload FROM media_relationships').fetchone()[0])
            relation['sources'][0]['concept_sample_times']={'rain':[0,2.0],'street':[0,2.0]}
            db.execute('UPDATE media_relationships SET payload=?',(json.dumps(relation),))
        self.assertEqual(self.listed(),[])

    def test_boolean_evidence_sample_timestamp_is_not_numeric(self):
        self.make_relationship()
        with self.r.db() as db:
            db.execute("UPDATE retrieval_records SET payload=? WHERE id='concepts:a:1.0'",
                       (json.dumps({'start_seconds':True,'candidates':[{'label':'rain'},{'label':'street'}]}),))
            relation=json.loads(db.execute('SELECT payload FROM media_relationships').fetchone()[0])
            relation['sources'][0]['concept_sample_times']={'rain':[1,2.0],'street':[1,2.0]}
            db.execute('UPDATE media_relationships SET payload=?',(json.dumps(relation),))
        self.assertEqual(self.listed(),[])

    def test_relationship_evidence_reads_use_one_sqlite_snapshot(self):
        self.make_relationship()
        trace=[]
        original=self.r.db
        from contextlib import contextmanager
        @contextmanager
        def instrumented():
            with original() as db:
                db.set_trace_callback(trace.append)
                yield db
        self.r.db=instrumented
        self.assertEqual(len(self.listed()),1)
        observed=[sql.strip().upper() for sql in trace]
        self.assertIn('BEGIN',observed)
        self.assertLess(observed.index('BEGIN'),next(i for i,s in enumerate(observed)
                          if s.startswith('SELECT ID,PAYLOAD FROM MEDIA_RELATIONSHIPS')))

    def test_malformed_native_json_is_unknown_not_search_failure(self):
        self.native('a','agent','r1',14)
        with self.r.db() as db:
            db.execute("UPDATE native_assets SET payload='{bad' WHERE asset_id='a'")
        with self.r.db() as db:
            self.assertEqual(self.availability(self.service,db,'a','apple_photos')['state'],'disconnected')
        self.assertIsNone(self.duration('a'))

    def test_malformed_concept_candidate_is_rejected_without_mutation(self):
        self.make_relationship()
        with self.r.db() as db:
            db.execute("UPDATE retrieval_records SET payload=? WHERE id='concepts:a:1.0'",
                       (json.dumps({'start_seconds':1.,'candidates':['rain']}),))
        self.assertEqual(self.listed(),[])
        with self.r.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM media_relationships').fetchone()[0],1)

    def test_revision_changed_but_historical_evidence_is_retained(self):
        self.make_relationship()
        self.asset('a','r2')
        self.assertEqual(self.listed(),[])
        with self.r.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM media_relationships').fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM retrieval_records WHERE id LIKE 'concepts:%'").fetchone()[0],4)


if __name__=='__main__':
    unittest.main()
