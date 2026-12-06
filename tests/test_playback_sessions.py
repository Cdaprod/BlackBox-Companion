import copy
import sqlite3
import unittest
from contextlib import contextmanager
from bridge.playback_sessions import PlaybackSessions


class Runtime:
    def __init__(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row

    @contextmanager
    def db(self):
        with self.conn:
            yield self.conn


class PlaybackSessionTests(unittest.TestCase):
    def setUp(self):
        self.runtime = Runtime()
        self.now = 100
        self.current = 'r'
        self.report = {'manifest_id': 'm', 'manifest': {'network_allowed': False}, 'sources': [
            {'asset_id': a, 'revision': 'v1', 'required_end_us': 7_000_000} for a in ('a','b')]}
        self.refs = {a: [{'agent_id': 'one', 'local_identifier': 'private-'+a, 'revision': 'v1',
                         'duration': 10, 'last_seen': 99, 'media_type': 'video'}] for a in ('a','b')}
        self.service = PlaybackSessions(self.runtime, self.snapshot, lambda: self.now)

    def snapshot(self, db, revision, now):
        if revision != self.current:
            raise ValueError('Composition changed')
        return copy.deepcopy(self.report), copy.deepcopy(self.refs)

    def create(self):
        return self.service.create('r','m',True)

    def claim(self):
        row = self.create()
        return row['session_id'], self.service.claim('one')['job']

    def test_consent_and_common_agent(self):
        for args in [('r','m',False),('r','m',1),('r','wrong',True),('old','m',True)]:
            with self.assertRaises(ValueError): self.service.create(*args)
        for change in ({'agent_id':'two'},{'revision':'v0'},{'duration':6},{'last_seen':55},{'last_seen':101},{'media_type':'image'},{'local_identifier':''}):
            with self.subTest(change=change):
                old = self.refs['b'][0].copy()
                self.refs['b'][0].update(change)
                with self.assertRaises(ValueError): self.create()
                self.refs['b'][0] = old

    def test_claim_and_agent_reported_playback(self):
        self.assertEqual(self.service.status('r')['state'],'not_requested')
        row = self.create(); key = row['session_id']
        self.assertEqual(self.create(),row)
        self.assertNotIn('private-',str(row))
        self.assertFalse(self.service.active('one',key)['active'])
        self.assertIsNone(self.service.claim('two')['job'])
        job = self.service.claim('one')['job']
        self.assertEqual(job['sources'][1]['local_identifier'],'private-b')
        self.assertFalse(job['manifest']['network_allowed'])
        self.assertEqual(job['deadline_seconds'],180)
        self.assertIsNone(self.service.claim('one')['job'])
        self.assertTrue(self.service.active('one',key)['active'])
        for agent, manifest, event in [('two','m','started'),('one','wrong','started'),('one','m','completed'),('one','m','anything')]:
            with self.assertRaises(ValueError): self.service.event(agent,key,manifest,event)
        started = self.service.event('one',key,'m','started')
        self.assertTrue(started['playback_started'])
        self.assertFalse(started['playback_verified'])
        self.assertFalse(started['render_authorized'])
        self.assertFalse(started['media_written'])
        self.assertFalse(started['publishing_allowed'])
        with self.assertRaises(ValueError): self.service.event('one',key,'m','started')
        self.assertEqual(self.service.event('one',key,'m','completed')['state'],'completed')
        self.assertEqual(self.service.status('r')['state'],'completed')
        self.assertFalse(self.service.active('one',key)['active'])

    def test_cancel_expire_and_no_reclaim(self):
        key, _ = self.claim()
        with self.assertRaises(ValueError): self.service.status('other',key,cancel=True)
        self.assertEqual(self.service.status('r',key,cancel=True)['state'],'cancelled')
        self.assertFalse(self.service.active('one',key)['active'])
        with self.assertRaises(ValueError): self.service.event('one',key,'m','started')
        key = self.create()['session_id']
        self.now += 60
        self.assertIsNone(self.service.claim('one')['job'])
        self.assertEqual(self.service.status('r',key)['state'],'expired')
        for refs in self.refs.values(): refs[0]['last_seen'] = self.now
        key, _ = self.claim(); self.now += 180
        self.assertFalse(self.service.active('one',key)['active'])
        self.assertEqual(self.service.status('r',key)['state'],'expired')

    def test_source_and_manifest_invalidation_is_terminal(self):
        for fault in ('revision','locator','revoked','manifest','composition'):
            with self.subTest(fault=fault):
                key, _ = self.claim()
                old_refs, old_report = copy.deepcopy(self.refs), copy.deepcopy(self.report)
                if fault == 'revision': self.refs['a'][0]['revision'] = 'v2'
                elif fault == 'locator': self.refs['a'][0]['local_identifier'] = 'new'
                elif fault == 'revoked': self.refs['a'] = []
                elif fault == 'manifest': self.report['manifest_id'] = 'new'
                else: self.current = 'new'
                self.assertFalse(self.service.active('one',key)['active'])
                self.refs, self.report, self.current = old_refs, old_report, 'r'
                self.assertEqual(self.service.status('r',key)['state'],'source_or_manifest_changed')
                with self.assertRaises(ValueError): self.service.event('one',key,'m','started')

    def test_one_active_session_and_failed_terminal(self):
        key, _ = self.claim()
        # A distinct current composition is valid, but the existing lease remains active.
        old_snapshot = self.service.snapshot
        def both(db, revision, now):
            if revision == 'other':
                report, refs = old_snapshot(db,'r',now)
                report['manifest_id'] = 'other-manifest'
                return report, refs
            return old_snapshot(db,revision,now)
        self.service.snapshot = both
        with self.assertRaisesRegex(ValueError,'Another playback'):
            self.service.create('other','other-manifest',True)
        self.assertEqual(self.service.event('one',key,'m','failed')['state'],'failed')
        self.assertEqual(self.service.create('other','other-manifest',True)['state'],'queued')
