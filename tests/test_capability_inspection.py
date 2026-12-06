import json
import sqlite3
import unittest
from contextlib import contextmanager
from bridge.capability_inspection import CapabilityInspections


class Runtime:
    def __init__(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript('''CREATE TABLE render_requests(revision_id,request_id,payload,cancelled);
CREATE TABLE compositions(id,current_revision);
CREATE TABLE media_agents(id,last_seen,revoked);
CREATE TABLE native_assets(asset_id,agent_id,local_id,payload);''')
        self.conn.execute('INSERT INTO render_requests VALUES(?,?,?,0)', ('r','q',json.dumps({'spec':{'plan_id':'p'}})))
        self.conn.execute("INSERT INTO compositions VALUES('c','r')")
        self.conn.execute("INSERT INTO media_agents VALUES('agent',99,0)")
        self.conn.execute('INSERT INTO native_assets VALUES(?,?,?,?)', ('a','agent','private-local',json.dumps({'revision':'s','duration':10,'media_type':'video'})))
        self.conn.commit()

    @contextmanager
    def db(self):
        with self.conn:
            yield self.conn


def plan(db, revision):
    return {'plan_id':'p','plan':{'composition_id':'c','segments':[{'source':{'asset_id':'a','revision':'s'},'source_interval':{'end':4_000_000}}]}}


def result():
    return {'revision':'s','network_allowed':False,'original_access':'original_item_resolved','duration_us':10_000_000,'width':1920,'height':1080,'nominal_fps_milli':30000,'audio_tracks':1,'h264_encoder_advertised':True,'temporary_free_bytes':1000000000}


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.runtime = Runtime()
        self.now = 100
        self.service = CapabilityInspections(self.runtime, plan, lambda: self.now)

    def create(self):
        return self.service.create('r','q','a',True)

    def test_scoped_lifecycle_and_expiring_evidence(self):
        job = self.create(); key = job['inspection_id']
        self.assertEqual(self.create(), job)
        self.assertNotIn('private-local', str(job))
        self.assertIsNone(self.service.claim('other')['job'])
        claim = self.service.claim('agent')['job']
        self.assertEqual(claim['local_identifier'], 'private-local')
        self.assertFalse(claim['network_allowed'])
        self.assertIsNone(self.service.claim('agent')['job'])
        with self.assertRaises(ValueError): self.service.finish('other',key,result())
        self.service.finish('agent',key,result())
        view = self.service.status('r',key)
        self.assertEqual(view['state'],'completed')
        self.assertFalse(view['render_authorized'])
        self.assertNotIn('private-local',str(view))
        with self.assertRaises(ValueError): self.service.finish('agent',key,result())
        self.now += 300
        self.assertEqual(self.service.status('r',key)['state'],'evidence_expired')
        self.assertIsNone(self.service.status('r',key)['evidence'])

    def test_consent_and_scope(self):
        for revision, request, asset, confirmed in [('r','q','a',False),('r','q','a',1),('r','q','b',True),('r','bad','a',True)]:
            with self.assertRaises(ValueError): self.service.create(revision,request,asset,confirmed)
        key = self.create()['inspection_id']
        with self.assertRaises(ValueError): self.service.status('other',key)

    def test_expired_and_cancelled_claims(self):
        key = self.create()['inspection_id']; self.service.claim('agent')
        self.now += 120
        with self.assertRaises(ValueError): self.service.finish('agent',key,result())
        self.assertEqual(self.service.status('r',key)['state'],'expired')
        self.runtime.conn.execute('UPDATE media_agents SET last_seen=?',(self.now,)); self.runtime.conn.commit()
        new = self.create()['inspection_id']; self.assertNotEqual(key,new)
        self.assertEqual(self.service.status('r',new,cancel=True)['state'],'cancelled')
        self.assertIsNone(self.service.claim('agent')['job'])

    def test_revocation_and_cancelled_request(self):
        key = self.create()['inspection_id']; self.service.claim('agent')
        self.runtime.conn.execute('UPDATE media_agents SET revoked=1'); self.runtime.conn.commit()
        with self.assertRaises(ValueError): self.service.finish('agent',key,result())
        self.assertEqual(self.service.status('r',key)['state'],'source_or_request_changed')
        self.runtime.conn.execute('UPDATE media_agents SET revoked=0'); self.runtime.conn.execute('UPDATE render_requests SET cancelled=1'); self.runtime.conn.commit()
        with self.assertRaises(ValueError): self.service.finish('agent',key,result())

    def test_strict_metadata_only_result(self):
        key = self.create()['inspection_id']; self.service.claim('agent')
        for patch in ({'url':'private'}, {'network_allowed':True}, {'revision':'wrong'}, {'width':True}, {'original_access':'network_required'}, {'temporary_free_bytes':-1}):
            with self.subTest(patch=patch):
                with self.assertRaises(ValueError): self.service.finish('agent',key,{**result(),**patch})
        self.assertEqual(self.service.finish('agent',key,result())['state'],'completed')

    def test_active_is_agent_scoped_and_respects_cancellation(self):
        key = self.create()['inspection_id']
        self.assertEqual(self.service.active('agent',key), {'active': False})
        self.service.claim('agent')
        self.assertEqual(self.service.active('agent',key), {'active': True})
        self.assertEqual(self.service.active('other',key), {'active': False})
        self.assertEqual(self.service.active('agent','missing'), {'active': False})
        self.service.status('r',key,cancel=True)
        self.assertEqual(self.service.active('agent',key), {'active': False})


    def test_latest_attempt_scope_and_freshness(self):
        key = self.create()['inspection_id']
        self.service.claim('agent')
        self.service.finish('agent',key,result())
        def latest():
            with self.runtime.db() as db:
                return self.service.latest_for_plan(db,'r','q',plan(db,'r'),self.now)['a']
        self.assertEqual(latest()['state'],'completed')
        self.assertEqual(latest()['evidence_valid_for_seconds'],300)
        self.assertNotIn('private-local',str(latest()))
        self.now = 99
        self.assertEqual(latest()['state'],'evidence_expired')
        self.now = 100
        self.runtime.conn.execute('UPDATE media_agents SET revoked=1'); self.runtime.conn.commit()
        self.assertIsNone(latest()['evidence'])
        self.runtime.conn.execute('UPDATE media_agents SET revoked=0'); self.runtime.conn.commit()
        newer = self.create()['inspection_id']
        self.assertNotEqual(newer,key)
        self.assertEqual(latest()['state'],'queued')
        self.assertIsNone(latest()['evidence'])
        self.service.status('r',newer,cancel=True)
        self.assertEqual(latest()['state'],'cancelled')
        self.assertIsNone(latest()['evidence'])
        with self.runtime.db() as db:
            self.assertIsNone(self.service.latest_for_plan(db,'r','other',plan(db,'r'),self.now)['a'])
