"""Read-only native cache reconciliation against actual pure render plan producer."""
import copy
import unittest
from bridge.native_reference import current_native_reference, safe_json_object
from bridge.render_plan import build_render_plan, digest


def plan_inputs():
    output={'container':'mp4','width':1280,'height':720,'fit':'contain','crop_confirmed':False}
    timeline=[]; recipes={}; selections={}; sources={}
    for index,asset in enumerate(('a','b')):
        source={'asset_id':asset,'revision':'r1'}
        interval={'start':0,'end':2000000,'rate':1000000}
        key='recipe:'+asset; selection='clip:'+asset
        content={'schema_version':1,'source':source,'interval':interval,
                 'selection_id':selection,'output':output,'operations':[]}
        recipes[key]={'content':content,'content_hash':digest(content)}
        selections[selection]={'asset_id':asset,'revision':'r1','start':0.0,'end':2.0}
        sources[asset]={'revision':'r1','provider':'apple_photos',
                        'references':[{'revision':'r1','duration':3.0,'media_type':'video'}]}
        timeline.append({'source':source,'selection_id':selection,'recipe_revision':key,
                         'source_interval':interval,'timeline_start':index*2000000,'duration':2000000})
    content={'schema_version':1,'rate':1000000,'duration':4000000,'destination':'personal',
             'output':output,'audio':'preserve','timeline':timeline,'captions':[]}
    composition={'composition_id':'test','revision_id':'revision','content':content,
                 'content_hash':digest(content)}
    return composition,recipes,selections,sources


class NativeReferenceGuardTests(unittest.TestCase):
    def test_safe_json_object_does_not_promote_primitives_or_arrays(self):
        for raw in ('{bad','null','[]','0','true','"text"',None):
            with self.subTest(raw=raw):self.assertIsNone(safe_json_object(raw))
        self.assertEqual(safe_json_object('{"a":1}'),{'a':1})

    def test_invalid_reference_shapes_and_duration_types_are_unknown(self):
        for value in ('{bad','[]','{}','{"revision":"r1"}',
                      '{"revision":"r1","duration":true}',
                      '{"revision":"r1","duration":"3"}',
                      '{"revision":"r1","duration":-1}',
                      '{"revision":"r1","duration":0}',
                      '{"revision":"r1","duration":NaN}',
                      '{"revision":"r1","duration":1e999}',
                      '{"revision":"r1","duration":3,"media_type":"other"}',
                      '{"revision":4,"duration":3}'):
            with self.subTest(value=value):self.assertIsNone(current_native_reference(value))
        self.assertEqual(current_native_reference('{"revision":"r1","duration":3.1}')['duration'],3.1)

    def test_malformed_extra_reference_cannot_crash_valid_preflight(self):
        inputs=plan_inputs()
        refs=inputs[3]['a']['references']
        refs.insert(0,{'revision':'r1','duration':'not a number'})
        refs.insert(0,[])
        refs.insert(0,{'media_type':'video'})
        baseline=copy.deepcopy(inputs)
        result=build_render_plan(*inputs)
        self.assertEqual(result['state'],'metadata_preflight_passed')
        self.assertEqual(inputs,baseline)
        self.assertIs(result['render_authorized'],False)

    def test_bad_reference_only_fails_closed(self):
        for invalid in ([],{}, {'revision':'r1','duration':True},
                        {'revision':'r1','duration':-1},
                        {'revision':'r1','duration':'3'},
                        {'revision':'r1','duration':float('nan')}):
            inputs=plan_inputs()
            inputs[3]['a']['references']=[invalid]
            with self.subTest(invalid=invalid),self.assertRaisesRegex(ValueError,'Authorized current video'):
                build_render_plan(*inputs)

    def test_image_reference_not_authorized_as_video(self):
        inputs=plan_inputs()
        inputs[3]['a']['references']=[{'revision':'r1','duration':12,'media_type':'image'}]
        with self.assertRaises(ValueError):build_render_plan(*inputs)


if __name__=='__main__':unittest.main()
