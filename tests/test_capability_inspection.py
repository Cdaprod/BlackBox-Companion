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
        recovered = self.service.claim('agent')['job']
        self.assertEqual(recovered['inspection_id'], key)
        self.assertEqual(recovered['local_identifier'], claim['local_identifier'])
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

    def test_failure_receipt_is_scoped_and_does_not_reclaim(self):
        key=self.create()['inspection_id']; self.service.claim('agent')
        with self.assertRaises(ValueError): self.service.fail('other',key,'inspection','timeout',100)
        with self.assertRaises(ValueError): self.service.fail('agent',key,'inspection','timeout',-1)
        self.service.fail('agent',key,'inspection','timeout',100)
        self.assertEqual(self.service.status('r',key)['failure'],{'stage':'inspection','reason':'timeout','elapsed_ms':100})
        self.assertIsNone(self.service.claim('agent')['job'])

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


    def test_technical_inspection_bound_to_exact_current_track_interval(self):
        asset='a'*64;draft='b'*64;revision='c'*64;plan_id='d'*64
        self.runtime.conn.execute('UPDATE native_assets SET asset_id=?',(asset,));self.runtime.conn.commit()
        current=[revision]
        def track_plan(db,d,r):
            if d!=draft or r!=current[0]:raise ValueError('Stale draft')
            return {'plan_id':plan_id,'plan':{'segments':[{'source':{'asset_id':asset,'revision':'s'},'source_interval':{'start':1000000,'end':2000000}}]}}
        self.service.track_plan=track_plan
        for args in ((draft,revision,plan_id,asset,False),(draft,revision,'e'*64,asset,True),(draft,revision,plan_id,'f'*64,True)):
            with self.assertRaises(ValueError):self.service.create_technical(*args)
        view=self.service.create_technical(draft,revision,plan_id,asset,True);key=view['inspection_id']
        claim=self.service.claim('agent')['job']
        self.assertEqual(claim['technical_interval'],{'start':1000000,'end':2000000})
        self.assertFalse(claim['network_allowed'])
        detail={'codec_fourcc':1752589105,'natural_width':1920,'natural_height':1080,'transform_ppm':[1000000,0,0,1000000,0,0],
                'primaries':'ITU_R_2020','transfer':'SMPTE_ST_2084_PQ','matrix':'ITU_R_2020',
                'frames':[{'requested_us':i,'actual_us':i,'width':192,'height':108,'color_space':'kCGColorSpaceITUR_2100_PQ'} for i in (1250000,1500000,1750000)]}
        import copy
        with self.assertRaises(ValueError):self.service.finish('agent',key,result())
        wrong=copy.deepcopy(detail);wrong['frames'][0]['actual_us']=900000
        with self.assertRaises(ValueError):self.service.finish('agent',key,{**result(),'technical':wrong})
        wrong=copy.deepcopy(detail);wrong['frames'][0]['pixels']='forbidden'
        with self.assertRaises(ValueError):self.service.finish('agent',key,{**result(),'technical':wrong})
        with self.assertRaises(ValueError):self.service.finish('other',key,{**result(),'technical':detail})
        current[0]='e'*64
        self.assertFalse(self.service.active('agent',key)['active'])
        with self.assertRaises(ValueError):self.service.finish('agent',key,{**result(),'technical':detail})
        current[0]=revision
        self.service.finish('agent',key,{**result(),'technical':detail})
        view=self.service.status(revision,key)
        self.assertEqual(view['evidence']['technical'],detail)
        self.assertFalse(view['render_authorized']);self.assertFalse(view['media_written']);self.assertFalse(view['publishing_allowed'])
        self.assertNotIn('private-local',str(view))
        self.service.status(revision,key,cancel=True)
        self.assertIsNone(self.service.status(revision,key)['evidence'])

    def test_dialogue_only_track_inspection_is_metadata_only_and_revision_bound(self):
        asset='a'*64;draft='b'*64;revision='c'*64;plan_id='d'*64
        self.runtime.conn.execute('UPDATE native_assets SET asset_id=?',(asset,))
        self.runtime.conn.commit()
        dialogue={'source':{'asset_id':asset,'revision':'s'},'source_interval':{'start':4000000,'end':5400000}}
        spec={'plan_id':plan_id,'plan':{'segments':[], 'dialogue_segments':[dialogue]}}
        self.service.track_plan=lambda db,d,r:spec
        view=self.service.create_technical(draft,revision,plan_id,asset,True)
        key=view['inspection_id']
        self.assertIn('metadata only',view['limitations'][0])
        claim=self.service.claim('agent')['job']
        self.assertFalse(claim['network_allowed'])
        self.assertNotIn('technical_interval',claim)
        self.assertFalse(view['media_written'])
        for patch in ({'technical':{}},{'network_allowed':True},{'revision':'other'},{'url':'forbidden'}):
            with self.assertRaises(ValueError):self.service.finish('agent',key,{**result(),**patch})
        self.service.finish('agent',key,result())
        view=self.service.status(revision,key)
        self.assertEqual(view['state'],'completed')
        self.assertEqual(view['evidence'],result())
        self.assertFalse(view['render_authorized'])
        self.assertFalse(view['publishing_allowed'])
        with self.runtime.db() as db:
            self.assertEqual(self.service.latest_for_plan(db,revision,'technical:'+draft+':'+plan_id,spec,self.now)[asset]['inspection_id'],key)
        dialogue['source_interval']['end']=11000000
        self.assertEqual(self.service.status(revision,key)['state'],'source_or_request_changed')
        with self.assertRaises(ValueError):self.service.create_technical(draft,revision,plan_id,asset,True)
        dialogue['source_interval']['end']=5400000
        key=self.service.create_technical(draft,revision,plan_id,asset,True)['inspection_id']
        self.service.claim('agent')
        self.runtime.conn.execute('UPDATE media_agents SET revoked=1');self.runtime.conn.commit()
        self.assertFalse(self.service.active('agent',key)['active'])
        with self.assertRaises(ValueError):self.service.finish('agent',key,result())
        self.service.status(revision,key,cancel=True)
        self.assertIsNone(self.service.status(revision,key)['evidence'])
        self.runtime.conn.execute('UPDATE media_agents SET revoked=0');self.runtime.conn.commit()
        spec['plan']['segments']=[{'source':{'asset_id':asset,'revision':'different'},'source_interval':{'start':0,'end':1000000}}]
        with self.assertRaises(ValueError):self.service.create_technical(draft,revision,plan_id,asset,True)

