"""P10 portable synthetic-only manifest and destination contracts."""
import copy
import unittest
from bridge.derivative_lineage import _digest, prepare_draft
from bridge.deliverable_contract import build_deliverable_draft, validate_deliverable_draft
from test_derivative_lineage import fixture


def candidate(with_captions=False):
    preflight, request, artifact, revisions = fixture()
    request['spec']['caption_delivery']='sidecar_vtt' if with_captions else 'none'
    request['request_id']=_digest(request['spec'])
    derivative=prepare_draft(preflight,request,artifact,revisions)
    metadata={'title':'Family documentary','description':'Personal source review','keywords':['archive','family']}
    caption={'sha256':'c'*64,'bytes':140} if with_captions else None
    return derivative,preflight,request,revisions,metadata,caption


class DeliverableTests(unittest.TestCase):
    def build(self,captions=False):
        d,p,r,rev,m,c = candidate(captions)
        result=build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,c)
        return result,(d,p,r,rev,m,c)

    def test_deterministic_never_authorized(self):
        result,inputs=self.build()
        d,p,r,rev,m,c=inputs
        self.assertTrue(validate_deliverable_draft(result,d,p,r,rev))
        self.assertEqual(result,build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,c))
        self.assertIs(result['download_ready'],False)
        self.assertIs(result['destination_authorized'],False)
        self.assertIs(result['publication_allowed'],False)
        self.assertIs(result['files_created'],False)

    def test_no_stock_destination_or_network_policy(self):
        d,p,r,rev,m,c = candidate()
        for destination in ('blackbox_stock','ftp://files','personal','public','',None):
            with self.subTest(destination=destination), self.assertRaises(ValueError):
                build_deliverable_draft(d,p,r,rev,destination,m,c)

    def test_video_binding_and_no_storage_path(self):
        result,inputs=self.build()
        d,p,r,rev,m,c=inputs
        self.assertEqual(result['binding']['video']['sha256'],d['lineage']['artifact']['sha256'])
        self.assertNotIn('path',result['binding'])
        self.assertNotIn('url',result['binding'])

    def test_caption_required_iff_request_requires_sidecar(self):
        result,inputs=self.build(True)
        d,p,r,rev,m,c=inputs
        self.assertTrue(validate_deliverable_draft(result,d,p,r,rev))
        self.assertEqual(result['binding']['captions']['sha256'],c['sha256'])
        with self.assertRaises(ValueError):build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,None)
        d,p,r,rev,m,c=candidate()
        with self.assertRaises(ValueError):build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,{'sha256':'c'*64,'bytes':10})

    def test_changes_to_captions_or_metadata_change_id(self):
        result,inputs=self.build(True)
        d,p,r,rev,m,c=inputs
        c['sha256']='d'*64
        self.assertNotEqual(result['manifest_id'],build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,c)['manifest_id'])
        c['sha256']='c'*64;m['title']='Revised'
        self.assertNotEqual(result['manifest_id'],build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,c)['manifest_id'])

    def test_stale_source_or_plan_refused(self):
        result,inputs=self.build()
        d,p,r,rev,m,c=inputs
        rev['a']='r2'
        with self.assertRaises(ValueError):validate_deliverable_draft(result,d,p,r,rev)

    def test_missing_or_extra_metadata_rejected(self):
        d,p,r,rev,m,c=candidate()
        m['rights_cleared']=True
        with self.assertRaises(ValueError):build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,c)
        del m['rights_cleared'];del m['title']
        with self.assertRaises(ValueError):build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,c)

    def test_invalid_unicode_duplicates_and_controls_rejected(self):
        for title in ('bad\ud800','non-normalized e\u0301','control\nline',''):
            d,p,r,rev,m,c=candidate();m['title']=title
            with self.subTest(title=ascii(title)),self.assertRaises(ValueError):
                build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,c)
        d,p,r,rev,m,c=candidate();m['keywords']=['Family','family']
        with self.assertRaises(ValueError):build_deliverable_draft(d,p,r,rev,'personal_studio_review',m,c)

    def test_unexpected_manifest_grant_fails(self):
        result,inputs=self.build()
        d,p,r,rev,m,c=inputs
        for key in ('download_ready','publication_allowed','rights_cleared','destination_authorized','files_created'):
            altered=copy.deepcopy(result);altered[key]=True
            with self.subTest(key=key),self.assertRaises(ValueError):
                validate_deliverable_draft(altered,d,p,r,rev)

    def test_mismatched_caption_sidecar_is_rejected(self):
        result,inputs=self.build(True)
        d,p,r,rev,m,c=inputs
        result['binding']['captions']['sha256']='e'*64
        with self.assertRaises(ValueError):validate_deliverable_draft(result,d,p,r,rev)

    def test_boolean_and_integer_schema_aliases_rejected(self):
        result,inputs=self.build()
        d,p,r,rev,m,c=inputs
        for key,value in (('schema_version',True),('originals_unchanged',1),
                          ('download_ready',0)):
            altered=copy.deepcopy(result);altered[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):
                validate_deliverable_draft(altered,d,p,r,rev)
        altered=copy.deepcopy(result);altered['binding']['schema_version']=True
        with self.assertRaises(ValueError):validate_deliverable_draft(altered,d,p,r,rev)

    def test_nested_video_scalar_alias_rejected(self):
        result,inputs=self.build()
        d,p,r,rev,m,c=inputs
        result['binding']['video']['bytes']=float(result['binding']['video']['bytes'])
        with self.assertRaises(ValueError):validate_deliverable_draft(result,d,p,r,rev)

    def test_extra_locator_or_link_rejected(self):
        result,inputs=self.build()
        d,p,r,rev,m,c=inputs
        result['binding']['url']='https://example.com/output'
        with self.assertRaises(ValueError):validate_deliverable_draft(result,d,p,r,rev)


if __name__ == '__main__':unittest.main()
