"""Standalone P09 contract regressions: no live registry or original media."""
import copy
import json
import sqlite3
from contextlib import closing
import unittest
from bridge.derivative_lineage import DRAFT_SCHEMA, _digest, prepare_draft, validate_draft, stage_synthetic


def fixture():
    segments = []
    for i, asset in enumerate(('a', 'b')):
        segments.append({'source': {'asset_id': asset, 'revision': 'r1'},
                         'selection_id': 'clip:'+asset, 'recipe_revision': 'recipe:'+asset,
                         'recipe_content_hash': 'content:'+asset,
                         'source_interval': {'start': 0, 'end': 1000000, 'rate': 1000000},
                         'timeline_start': i*1000000, 'duration': 1000000})
    plan = {'schema_version': 1, 'composition_id': 'composition1', 'composition_revision': 'revision1',
            'composition_content_hash': 'hash1', 'destination': 'personal', 'segments': segments,
            'duration': 2000000, 'output': {'container':'mp4','width':1920,'height':1080}}
    preflight = {'plan_id': _digest(plan), 'plan': plan, 'state': 'metadata_preflight_passed'}
    spec = {'schema_version':1, 'plan_id': preflight['plan_id'], 'composition_id': 'composition1',
            'composition_revision': 'revision1', 'destination':'personal',
            'duration_us': 2000000, 'output': plan['output']}
    request = {'spec': spec, 'request_id': _digest(spec), 'state':'awaiting_media_preflight',
               'render_authorized':False, 'media_written':False, 'preparation_confirmed':True,
               'publishing_allowed':False}
    artifact = {'sha256':'a'*64,'bytes':200000,'container':'mp4','width':1920,
                'height':1080,'duration_us':2000000}
    return preflight, request, artifact, {'a':'r1','b':'r1'}


class DerivativeLineageTests(unittest.TestCase):
    def make(self):
        p,r,a,rev = fixture()
        return prepare_draft(p,r,a,rev),p,r,a,rev

    def test_deterministic_unregistered_identity(self):
        d,p,r,a,rev = self.make()
        self.assertEqual(d, prepare_draft(p,r,a,rev))
        self.assertTrue(validate_draft(d,p,r,rev))
        self.assertEqual(d['state'],'unregistered')
        self.assertIs(d['registration_authorized'],False)
        self.assertIs(d['artifact_verified'],False)

    def test_revisions_and_recipe_bindings_change_identity(self):
        d,p,r,a,rev = self.make()
        p2=copy.deepcopy(p);p2['plan']['segments'][0]['recipe_revision']='recipe:changed'
        p2['plan_id']=_digest(p2['plan']);r2=copy.deepcopy(r);r2['spec']['plan_id']=p2['plan_id'];r2['request_id']=_digest(r2['spec'])
        self.assertNotEqual(d['draft_id'],prepare_draft(p2,r2,a,rev)['draft_id'])

    def test_stale_source_fails_closed(self):
        d,p,r,a,rev = self.make()
        rev['a']='r2'
        with self.assertRaisesRegex(ValueError,'Stale'):
            validate_draft(d,p,r,rev)

    def test_plan_or_request_mismatch_fails(self):
        d,p,r,a,rev=self.make()
        p['plan']['duration']=3
        with self.assertRaisesRegex(ValueError,'Plan identity'):
            validate_draft(d,p,r,rev)
        d,p,r,a,rev=self.make();r['request_id']='wrong'
        with self.assertRaisesRegex(ValueError,'Request identity'):
            validate_draft(d,p,r,rev)

    def test_forged_authority_denied(self):
        d,p,r,a,rev=self.make();d['registration_authorized']=True
        with self.assertRaises(ValueError):validate_draft(d,p,r,rev)
        d,p,r,a,rev=self.make();r['render_authorized']=True
        with self.assertRaises(ValueError):validate_draft(d,p,r,rev)

    def test_no_locators_or_extra_artifact_fields(self):
        p,r,a,rev=fixture();a['path']='/tmp/claimed-output.mp4'
        with self.assertRaises(ValueError):prepare_draft(p,r,a,rev)

    def test_malformed_digest_and_scalar_types(self):
        for key,value in [('sha256','not-a-digest'),('bytes',True),('duration_us',0),('width',1919)]:
            p,r,a,rev=fixture();a[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):prepare_draft(p,r,a,rev)

    def test_idempotent_sqlite_staging_preserves_existing_payload(self):
        d,p,r,a,rev=self.make()
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(DRAFT_SCHEMA)
            self.assertTrue(stage_synthetic(db,d,p,r,rev)['created'])
            self.assertFalse(stage_synthetic(db,d,p,r,rev)['created'])
            self.assertEqual(db.execute('SELECT count(*) FROM derivative_registration_drafts').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT state FROM derivative_registration_drafts').fetchone()[0],'unregistered')

    def test_sqlite_collision_detected(self):
        d,p,r,a,rev=self.make()
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(DRAFT_SCHEMA)
            db.execute('INSERT INTO derivative_registration_drafts VALUES(?,?,?)',(d['draft_id'],'{}','unregistered'))
            with self.assertRaisesRegex(ValueError,'collision'):
                stage_synthetic(db,d,p,r,rev)

    def test_sqlite_transaction_rejects_unregistered_mutation(self):
        d,p,r,a,rev=self.make()
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(DRAFT_SCHEMA)
            stage_synthetic(db,d,p,r,rev)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('UPDATE derivative_registration_drafts SET state=?',('registered',))

    def test_tampered_segment_or_artifact_fails(self):
        d,p,r,a,rev=self.make();d['lineage']['segments'][0]['selection_id']='new'
        with self.assertRaises(ValueError):validate_draft(d,p,r,rev)
        d,p,r,a,rev=self.make();d['lineage']['artifact']['sha256']='b'*64
        with self.assertRaises(ValueError):validate_draft(d,p,r,rev)

    def test_sqlite_immutable_payload_and_deletion(self):
        d,p,r,a,rev=self.make()
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(DRAFT_SCHEMA)
            stage_synthetic(db,d,p,r,rev)
            for statement in ("UPDATE derivative_registration_drafts SET payload='{}'",
                              'DELETE FROM derivative_registration_drafts'):
                with self.subTest(statement=statement),self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)
            self.assertEqual(db.execute('SELECT count(*) FROM derivative_registration_drafts').fetchone()[0],1)

    def test_noncontiguous_timeline_rejected(self):
        p,r,a,rev=fixture()
        p['plan']['segments'][1]['timeline_start']=999
        p['plan_id']=_digest(p['plan']);r['spec']['plan_id']=p['plan_id'];r['request_id']=_digest(r['spec'])
        with self.assertRaisesRegex(ValueError,'Noncontiguous'):
            prepare_draft(p,r,a,rev)

    def test_forged_preflight_version_and_confirmation_rejected(self):
        for mutate in ('boolean_schema','unconfirmed','unverified_preflight'):
            p,r,a,rev=fixture()
            if mutate=='boolean_schema':p['plan']['schema_version']=True;p['plan_id']=_digest(p['plan']);r['spec']['plan_id']=p['plan_id'];r['request_id']=_digest(r['spec'])
            elif mutate=='unconfirmed':r['preparation_confirmed']=False
            else:p['state']='blocked'
            with self.subTest(mutate=mutate),self.assertRaises(ValueError):prepare_draft(p,r,a,rev)

    def test_boolean_schema_version_not_accepted(self):
        d,p,r,a,rev=self.make()
        d['schema_version']=True
        with self.assertRaises(ValueError):validate_draft(d,p,r,rev)

    def test_nested_scalar_aliases_rejected(self):
        d,p,r,a,rev=self.make()
        d['lineage']['schema_version']=True
        with self.assertRaises(ValueError):validate_draft(d,p,r,rev)
        d,p,r,a,rev=self.make()
        d['lineage']['segments'][0]['source_interval']['start']=False
        with self.assertRaises(ValueError):validate_draft(d,p,r,rev)

    def test_unicode_producer_digest_compatibility(self):
        import hashlib
        def producer_digest(value):
            return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        p,r,a,rev=fixture()
        p['plan']['captions']=[{'text':'caf\u00e9'}]
        p['plan_id']=producer_digest(p['plan'])
        r['spec']['plan_id']=p['plan_id'];r['request_id']=producer_digest(r['spec'])
        self.assertTrue(validate_draft(prepare_draft(p,r,a,rev),p,r,rev))

    def test_no_writer_side_effects_to_existing_tables(self):
        d,p,r,a,rev=self.make()
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(DRAFT_SCHEMA)
            db.execute('CREATE TABLE media_assets(id TEXT)')
            db.execute("INSERT INTO media_assets VALUES('original')")
            stage_synthetic(db,d,p,r,rev)
            self.assertEqual(db.execute('SELECT id FROM media_assets').fetchall(),[('original',)])


if __name__=='__main__':unittest.main()
