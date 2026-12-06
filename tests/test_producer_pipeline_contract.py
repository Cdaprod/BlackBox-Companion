"""Actual pure producer chain: render plan -> request -> admission -> P09 -> P10.

No production runtime, Photos, media, filesystem access, external side effects or CI.
"""
import copy
import unittest
from bridge.render_plan import build_render_plan, digest
from bridge.render_request import build_render_request, PROFILE
from bridge.render_admission import assess_admission
from bridge.derivative_lineage import prepare_draft, validate_draft
from bridge.deliverable_contract import build_deliverable_draft, validate_deliverable_draft


def produced(captions=False):
    output={'container':'mp4','fit':'contain','width':1280,'height':720}
    timeline=[];recipes={}; selections={};sources={};revisions={}
    for index,asset in enumerate(('source-one','source-two')):
        source={'asset_id':asset,'revision':'r1'}
        interval={'start':0,'end':2000000,'rate':1000000}
        selection_id='clip:'+asset
        recipe_id='recipe:'+asset
        timeline.append({'source':source,'source_interval':interval,'selection_id':selection_id,
                         'recipe_revision':recipe_id,'timeline_start':index*2000000,'duration':2000000})
        component={'schema_version':1,'source':source,'interval':interval,'selection_id':selection_id,
                   'output':output,'operations':[]}
        recipes[recipe_id]={'content':component,'content_hash':digest(component)}
        selections[selection_id]={'asset_id':asset,'revision':'r1','start':0.0,'end':2.0}
        sources[asset]={'revision':'r1','provider':'apple_photos',
                        'references':[{'revision':'r1','duration':3.0,'media_type':'video'}]}
        revisions[asset]='r1'
    cues=[{'start_us':500000,'end_us':1500000,'provenance':'operator_authored',
           'text':'Caf\u00e9 and raindrops \u2602'}] if captions else []
    content={'schema_version':1,'rate':1000000,'destination':'personal','audio':'preserve',
             'timeline':timeline,'duration':4000000,'output':output,'captions':cues}
    composition={'composition_id':'composition-e2e','revision_id':'revision-e2e',
                 'content':content,'content_hash':digest(content)}
    preflight=build_render_plan(composition,recipes,selections,sources)
    request=build_render_request(preflight,preflight['plan_id'],PROFILE,
                                 'sidecar_vtt' if captions else 'none',True)
    artifact={'sha256':'a'*64,'bytes':300000,'container':'mp4','width':1280,
              'height':720,'duration_us':4000000}
    return preflight,request,artifact,revisions


def admission(preflight, request):
    return assess_admission({'request_id':request['request_id'],'plan_id':preflight['plan_id'],
                             'state':'blocked', 'resources':{'render_admission':'not_implemented'},
                             'common_connected_agent_count':0,
                             'sources':[{'asset_id':x['source']['asset_id'],'revision':x['source']['revision']}
                                        for x in preflight['plan']['segments']],
                             'blockers':['render_resource_admission_not_implemented']},request)


class ActualProducerContractTests(unittest.TestCase):
    def test_producer_to_review_contract_with_unicode_caption(self):
        p,r,a,rev=produced(captions=True)
        self.assertEqual(r['request_id'],digest(r['spec']))
        self.assertEqual(p['plan_id'],digest(p['plan']))
        self.assertEqual(admission(p,r)['state'],'blocked')
        derivative=prepare_draft(p,r,a,rev)
        self.assertTrue(validate_draft(derivative,p,r,rev))
        metadata={'title':'Caf\u00e9 evening','description':'Rain \u2602','keywords':['storm','night']}
        caption={'sha256':'c'*64,'bytes':140}
        manifest=build_deliverable_draft(derivative,p,r,rev,'personal_studio_review',metadata,caption)
        self.assertTrue(validate_deliverable_draft(manifest,derivative,p,r,rev))
        for key in ('destination_authorized','download_ready','publication_allowed','files_created'):
            self.assertIs(manifest[key],False)

    def test_native_producer_no_caption_contract(self):
        p,r,a,rev=produced(captions=False)
        self.assertEqual(r['spec']['caption_delivery'],'none')
        draft=prepare_draft(p,r,a,rev)
        manifest=build_deliverable_draft(draft,p,r,rev,'personal_studio_review',
                                         {'title':'A','description':'B','keywords':[]},None)
        self.assertIsNone(manifest['binding']['captions'])
        self.assertEqual(admission(p,r)['conditions']['render_executor'],'not_implemented')

    def test_source_revision_changes_fail_every_downstream_contract(self):
        p,r,a,rev=produced(captions=True)
        draft=prepare_draft(p,r,a,rev)
        rev['source-one']='r2'
        with self.assertRaises(ValueError): validate_draft(draft,p,r,rev)
        with self.assertRaises(ValueError): prepare_draft(p,r,a,rev)

    def test_changed_request_rejected_after_plan_created(self):
        p,r,a,rev=produced()
        tampered=copy.deepcopy(r)
        tampered['spec']['profile']='different'
        with self.assertRaises(ValueError):prepare_draft(p,tampered,a,rev)

    def test_producer_requires_caption_sidecar_when_cues_exist(self):
        p,r,a,rev=produced(captions=True)
        with self.assertRaises(ValueError): build_render_request(p,p['plan_id'],PROFILE,'none',True)


if __name__ == '__main__':unittest.main()
