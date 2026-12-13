"""Pure deterministic preflight tests; no media, services or model calls."""
import copy
import unittest
from bridge.render_plan import build_render_plan, digest


def fixture():
    output = {'container': 'mp4', 'width': 1920, 'height': 1080, 'fit': 'contain', 'crop_confirmed': False}
    timeline = []
    recipes, selections, sources = {}, {}, {}
    for i in range(2):
        asset, selection_id, revision_id = f'asset{i}', f'clip{i}', f'recipe{i}'
        source = {'asset_id': asset, 'revision': 'r1'}
        interval = {'start': 1_000_000, 'end': 4_000_000, 'rate': 1_000_000}
        component = {'schema_version': 1, 'source': source, 'interval': interval, 'selection_id': selection_id, 'output': output, 'operations': []}
        recipes[revision_id] = {'content': component, 'content_hash': digest(component)}
        selections[selection_id] = {'asset_id': asset, 'revision': 'r1', 'start': 1, 'end': 4}
        sources[asset] = {'provider': 'apple_photos', 'revision': 'r1', 'references': [{'revision': 'r1', 'duration': 10, 'media_type': 'video', 'local_identifier': 'private'}]}
        timeline.append({'source': source, 'selection_id': selection_id, 'recipe_revision': revision_id, 'source_interval': interval, 'timeline_start': i * 3_000_000, 'duration': 3_000_000})
    content = {'schema_version': 1, 'rate': 1_000_000, 'duration': 6_000_000, 'destination': 'personal', 'output': output, 'audio': 'preserve', 'timeline': timeline, 'captions': [{'start_us': 3_000_000, 'end_us': 4_000_000, 'text': 'Second recording', 'provenance': 'operator_authored'}]}
    return {'composition_id': 'composition', 'revision_id': 'saved', 'content': content, 'content_hash': digest(content)}, recipes, selections, sources


class RenderPlanTests(unittest.TestCase):
    def test_deterministic_private_metadata_only(self):
        inputs = fixture()
        before = copy.deepcopy(inputs)
        plan = build_render_plan(*inputs)
        self.assertEqual(plan, build_render_plan(*inputs))
        self.assertEqual(inputs, before)
        self.assertEqual(plan['plan']['segments'][1]['timeline_start'], 3_000_000)
        self.assertEqual(plan['plan']['duration'], 6_000_000)
        self.assertEqual(plan['plan']['captions'][0]['text'], 'Second recording')
        self.assertNotIn('private', str(plan))
        for flag in ('render_authorized', 'media_written', 'publishing_allowed'):
            self.assertFalse(plan[flag])
        self.assertIn('original_access_unverified', plan['blockers'])
        self.assertIn('caption_delivery_unselected', plan['blockers'])

    def test_stale_revoked_and_short_source(self):
        for field in ('stale', 'revoked', 'short', 'image'):
            with self.subTest(field=field):
                c, r, s, a = fixture()
                if field == 'stale': a['asset0']['revision'] = 'r2'
                elif field == 'revoked': a['asset0']['references'] = []
                elif field == 'short': a['asset0']['references'][0]['duration'] = 2
                else: a['asset0']['references'][0]['media_type'] = 'image'
                with self.assertRaises(ValueError):
                    build_render_plan(c, r, s, a)

    def test_invalid_selection_clocks_fail_closed(self):
        for clock in (None,True,float('inf'),float('nan'),'1',-1,10**100):
            with self.subTest(clock=clock):
                c,r,s,a=fixture()
                s['clip0']['start']=clock
                with self.assertRaises(ValueError):
                    build_render_plan(c,r,s,a)

    def test_hash_recipe_selection_and_clock_mismatch(self):
        for fault in ('hash', 'recipe_hash', 'recipe_audio', 'selection', 'gap', 'caption', 'duration'):
            with self.subTest(fault=fault):
                c, r, s, a = fixture()
                if fault == 'hash': c['content_hash'] = 'wrong'
                elif fault == 'recipe_hash': r['recipe0']['content_hash'] = 'wrong'
                elif fault == 'recipe_audio':
                    r['recipe0']['content']['operations'] = [{'operation': 'remove_audio'}]
                    r['recipe0']['content_hash'] = digest(r['recipe0']['content'])
                elif fault == 'selection': s['clip0']['end'] = 3
                elif fault == 'gap': c['content']['timeline'][1]['timeline_start'] += 1
                elif fault == 'caption': c['content']['captions'][0]['end_us'] = 7_000_000
                elif fault == 'duration': c['content']['duration'] += 1
                if fault != 'hash': c['content_hash'] = digest(c['content'])
                with self.assertRaises(ValueError):
                    build_render_plan(c, r, s, a)


if __name__ == '__main__':
    unittest.main()
