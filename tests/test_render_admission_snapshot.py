"""Source-method P08e regression using synthetic SQLite and actual pure producers.

No production DB, runtime routes, external media, filesystem original reads, or CI.
"""
import ast
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import MethodType, SimpleNamespace
from bridge.render_admission import assess_admission
from bridge.render_request import build_render_request
from test_producer_pipeline_contract import produced

ROOT = Path(__file__).resolve().parents[1] / 'bridge'


def get_method(name):
    tree=ast.parse((ROOT/'production.py').read_text(encoding='utf-8'))
    klass=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Production')
    method=next(n for n in klass.body if isinstance(n,ast.FunctionDef) and n.name==name)
    body=ast.Module(body=[method],type_ignores=[])
    ast.fix_missing_locations(body)
    import shutil
    namespace={'json':json,'time':time,'shutil':shutil,'build_render_request':build_render_request,
               'assess_admission':assess_admission,'assess_execution':fake_assessment}
    exec(compile(body,str(ROOT/'production.py'),'exec'),namespace)
    return namespace[name]


def fake_assessment(request,plan,sources,governor,now,bridge_free,inspections):
    return {'request_id':request['request_id'],'plan_id':plan['plan_id'],'state':'blocked',
            'sources':[{'asset_id':s['source']['asset_id'],'revision':s['source']['revision']}
                       for s in plan['plan']['segments']],
            'resources':{'render_admission':'not_implemented'},
            'common_connected_agent_count':0,'blockers':['render_resource_admission_not_implemented']}


class SyntheticRuntime:
    def __init__(self,path):
        self.path=path
        self.inventory=SimpleNamespace(path=path)
        self.native=SimpleNamespace(retrieval=SimpleNamespace(governor=SimpleNamespace(status=lambda:{})))

    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path)
        try:
            with db: yield db
        finally: db.close()


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p,self.request,_,_=produced(True)
        self.revision=self.p['plan']['composition_revision']
        self.r=SyntheticRuntime(Path(tmp.name)/'test.sqlite3')
        with self.r.db() as db:
            db.executescript('''CREATE TABLE render_requests(revision_id TEXT PRIMARY KEY,payload TEXT,cancelled INTEGER);
CREATE TABLE compositions(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE native_assets(asset_id TEXT,agent_id TEXT,payload TEXT);
CREATE TABLE media_agents(id TEXT PRIMARY KEY,last_seen REAL,revoked INTEGER);
CREATE TABLE media_representations(asset_id TEXT,kind TEXT,payload TEXT);''')
            db.execute('INSERT INTO render_requests VALUES(?,?,0)',(self.revision,json.dumps(self.request)))
            db.execute('INSERT INTO compositions VALUES(?,?)', (self.p['plan']['composition_id'],self.revision))
        self.service=SimpleNamespace(r=self.r,capabilities=SimpleNamespace(latest_for_plan=lambda *_:{}),
                                    _render_plan=lambda db,revision:self.p)
        self.service.media_preflight=MethodType(get_method('media_preflight'),self.service)
        self.service.render_admission=MethodType(get_method('render_admission'),self.service)
        self.service.render_request_current=MethodType(get_method('render_request'),self.service)
        self.service.render_request=lambda revision: (_ for _ in ()).throw(AssertionError('second DB read is prohibited'))

    def test_admission_reuses_same_sqlite_request_snapshot(self):
        response=self.service.render_admission(self.revision)
        self.assertEqual(response['request_id'],self.request['request_id'])
        self.assertEqual(response['state'],'blocked')
        self.assertIs(response['render_authorized'],False)

    def test_media_preflight_retains_existing_response_and_optional_snapshot(self):
        ordinary=self.service.media_preflight(self.revision)
        paired,saved=self.service.media_preflight(self.revision,return_request=True)
        self.assertEqual(ordinary,paired)
        self.assertEqual(saved,self.request)
        with self.r.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM render_requests').fetchone()[0],1)

    def test_cancelled_request_denied(self):
        with self.r.db() as db:db.execute('UPDATE render_requests SET cancelled=1')
        with self.assertRaises(ValueError):self.service.render_admission(self.revision)

    def test_stale_composition_denied(self):
        with self.r.db() as db:db.execute("UPDATE compositions SET current_revision='new'")
        with self.assertRaises(ValueError):self.service.render_admission(self.revision)

    def test_render_request_status_is_bound_to_saved_source_plan(self):
        self.assertEqual(self.service.render_request_current(self.revision),self.request)
        forged=dict(self.request,render_authorized=0)
        with self.r.db() as db:db.execute('UPDATE render_requests SET payload=?',(json.dumps(forged),))
        result=self.service.render_request_current(self.revision)
        self.assertEqual(result['state'],'source_or_plan_changed')
        self.assertIs(result['render_authorized'],False)

    def test_render_request_revoked_or_superseded_is_denied(self):
        with self.r.db() as db:db.execute('UPDATE render_requests SET cancelled=1')
        self.assertEqual(self.service.render_request_current(self.revision)['state'],'cancelled')
        with self.r.db() as db:
            db.execute('UPDATE render_requests SET cancelled=0')
            db.execute("UPDATE compositions SET current_revision='r2'")
        self.assertEqual(self.service.render_request_current(self.revision)['state'],'superseded')

    def test_malformed_saved_request_is_conflict_not_server_error(self):
        for value in ({}, {'spec': {}}, {'spec': {'plan_id':'p'}, 'state':'cancelled'}, []):
            with self.subTest(value=value):
                with self.r.db() as db:
                    db.execute('UPDATE render_requests SET payload=?',(json.dumps(value),))
                with self.assertRaises(ValueError):
                    self.service.media_preflight(self.revision)

    def test_bool_int_forgery_denied_in_saved_request(self):
        forged=dict(self.request,render_authorized=0)
        with self.r.db() as db:db.execute('UPDATE render_requests SET payload=?',(json.dumps(forged),))
        with self.assertRaises(ValueError):self.service.render_admission(self.revision)


if __name__=='__main__':unittest.main()
