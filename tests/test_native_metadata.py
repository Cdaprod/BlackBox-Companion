import json
import sqlite3
import unittest
from contextlib import contextmanager
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.native_metadata import project, install


class Runtime:
    def __init__(self):
        self.conn = sqlite3.connect(':memory:', check_same_thread=False)
        self.conn.executescript('''CREATE TABLE media_assets(id,source,revision);
CREATE TABLE native_assets(asset_id,agent_id,local_id,payload);
CREATE TABLE media_agents(id,revoked);
CREATE TABLE semantic_sentinel(value);
INSERT INTO media_assets VALUES('a','apple_photos','r1'),('f','filesystem','r1');
INSERT INTO semantic_sentinel VALUES('do not modify or expose');''')

    @contextmanager
    def db(self):
        with self.conn:
            yield self.conn

    def reference(self, agent, revision='r1', revoked=0, **changes):
        local = 'private-local-' + agent
        payload = {'local_identifier': local, 'cloud_identifier': 'private-cloud', 'revision': revision,
                   'filename': 'Photos date · clip.mov', 'duration': 10, 'width': 1920, 'height': 1080,
                   'media_type': 'video', 'capture_kind': 'unknown', 'caption': 'private unexpected field',
                   'keywords': ['not in contract'], 'classification_evidence': {'url': 'private-url'}}
        payload.update(changes)
        self.conn.execute('INSERT INTO media_agents VALUES(?,?)', (agent, revoked))
        self.conn.execute('INSERT INTO native_assets VALUES(?,?,?,?)', ('a', agent, local, json.dumps(payload)))
        self.conn.commit()


class NativeMetadataTests(unittest.TestCase):
    def setUp(self):
        self.r = Runtime()
        self.addCleanup(self.r.conn.close)

    def read(self, revision='r1'):
        with self.r.db() as db:
            return project(db, 'a', revision)

    def test_projection_allowlist_and_authority(self):
        self.r.reference('one')
        before = list(self.r.conn.iterdump())
        report = self.read(); fields = report['native_fields']
        self.assertEqual(fields['display_filename']['value'], 'Photos date · clip.mov')
        self.assertEqual(fields['duration_seconds']['value'], 10)
        self.assertEqual(fields['pixel_width']['value'], 1920)
        self.assertEqual(fields['capture_kind']['state'], 'unknown')
        for field in ('caption', 'keywords', 'original_filename', 'creation_date', 'location', 'codec'):
            self.assertEqual(fields[field]['state'], 'not_collected')
            self.assertIsNone(fields[field]['value'])
        self.assertEqual(report['authority']['native']['authority'], 'apple_photos')
        self.assertFalse(report['authority']['semantic']['merged_into_native'])
        self.assertFalse(report['authority']['commercial']['merged_into_native'])
        for flag in ('live_provider_verified', 'writeback_allowed', 'media_written', 'render_authorized', 'publishing_allowed'):
            self.assertFalse(report[flag])
        self.assertIsNone(report['metadata_observed_at'])
        self.assertNotIn('private-', json.dumps(report))
        self.assertNotIn('do not modify', json.dumps(report))
        self.assertEqual(before, list(self.r.conn.iterdump()))

    def test_fingerprint_separate_from_revision_and_reference_count(self):
        self.r.reference('one')
        one = self.read()
        self.r.reference('two')
        two = self.read()
        self.assertEqual(one['metadata_fingerprint'], two['metadata_fingerprint'])
        self.assertEqual(two['current_reference_count'], 2)
        self.r.conn.execute("UPDATE media_assets SET revision='r2'")
        self.r.conn.commit()
        self.r.reference('three', revision='r2')
        self.assertEqual(self.read('r2')['metadata_fingerprint'], one['metadata_fingerprint'])
        with self.assertRaises(ValueError): self.read()
        self.r.conn.execute("DELETE FROM native_assets WHERE agent_id='three'")
        self.r.conn.commit()
        self.r.reference('four', revision='r2', filename='new.mov')
        self.assertNotEqual(self.read('r2')['metadata_fingerprint'], one['metadata_fingerprint'])
        self.assertEqual(self.read('r2')['source_revision'], 'r2')

    def test_conflict_partial_and_revocation(self):
        self.r.reference('one')
        self.r.reference('two', width=1080, height=None, duration=10.0)
        self.r.reference('old', revision='old', width=1)
        self.r.reference('revoked', revoked=1, width=1)
        report = self.read(); fields = report['native_fields']
        self.assertEqual(report['current_reference_count'], 2)
        self.assertEqual(fields['pixel_width']['state'], 'conflicting')
        self.assertIsNone(fields['pixel_width']['value'])
        self.assertEqual(fields['pixel_height']['state'], 'partial')
        self.assertEqual(fields['duration_seconds']['state'], 'observed')
        self.r.conn.execute("UPDATE media_agents SET revoked=1 WHERE id IN ('one','two')")
        self.r.conn.commit()
        self.assertEqual(self.read()['state'], 'no_current_authorized_reference')
        self.assertIsNone(self.read()['metadata_fingerprint'])
        self.assertIsNone(self.read()['native_fields']['pixel_width']['value'])

    def test_bad_payload_and_bounded_coverage(self):
        self.r.reference('one', width=True, duration=-1, filename='bad\nname', media_type='image')
        fields = self.read()['native_fields']
        for field in ('pixel_width', 'duration_seconds', 'display_filename'):
            self.assertEqual(fields[field]['state'], 'unknown')
        self.r.reference('mismatch', local_identifier='not-own-locator')
        self.assertEqual(self.read()['current_reference_count'], 1)
        for i in range(63): self.r.reference(str(i))
        with self.assertRaises(ValueError): self.read()

    def test_owner_http_contract(self):
        self.r.reference('one')
        app = FastAPI()
        def owner(req):
            if req.headers.get('x-owner') != 'yes': raise HTTPException(401)
        install(app, self.r, owner)
        with TestClient(app) as client:
            path = '/api/media/assets/a/native-metadata?revision=r1'
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.get(path, headers={'authorization':'Bearer agent'}).status_code, 401)
            headers = {'x-owner':'yes'}
            result = client.get(path, headers=headers)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.headers['cache-control'], 'private, no-store')
            self.assertEqual(result.json(), self.read())
            self.assertEqual(client.get(path.replace('r1','old'), headers=headers).status_code, 409)
            self.assertEqual(client.get(path.replace('/a/','/f/'), headers=headers).status_code, 404)
            self.assertEqual(client.post(path, headers=headers).status_code, 405)


if __name__ == '__main__':
    unittest.main()
