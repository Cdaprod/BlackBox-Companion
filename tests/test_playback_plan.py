import copy
import unittest
from bridge.playback_plan import build_playback_manifest
from bridge.render_plan import digest


def fixture():
    segments = [
        {'source': {'asset_id': asset, 'revision': 'r1'},
         'source_interval': {'start': start, 'end': start + duration, 'rate': 1_000_000},
         'timeline_start': offset, 'duration': duration}
        for asset, start, duration, offset in [('a', 2_000_000, 3_000_000, 0),
                                             ('b', 1_000_000, 2_000_000, 3_000_000),
                                             ('a', 6_000_000, 1_000_000, 5_000_000)]
    ]
    plan = {'composition_revision': 'saved', 'duration': 6_000_000, 'segments': segments,
            'output': {'width': 1080, 'height': 1920, 'fit': 'contain'}, 'audio': 'preserve',
            'captions': [{'start_us': 3_000_000, 'end_us': 4_000_000, 'text': 'Second source', 'provenance': 'operator_authored'}]}
    preflight = {'state': 'metadata_preflight_passed', 'plan_id': digest(plan), 'plan': plan}
    refs = {asset: [{'agent_id': 'private-agent', 'local_identifier': 'private-local', 'revision': 'r1',
                     'duration': 10, 'last_seen': 99, 'media_type': 'video'}] for asset in ('a', 'b')}
    return preflight, refs, 100


class PlaybackManifestTests(unittest.TestCase):
    def test_exact_timing_and_owner_safe_manifest(self):
        args = fixture()
        original = copy.deepcopy(args)
        report = build_playback_manifest(*args)
        self.assertEqual(args, original)
        self.assertEqual(report, build_playback_manifest(*args))
        self.assertEqual(report['manifest_id'], digest(report['manifest']))
        self.assertEqual(report['manifest']['segments'][1]['timeline_start_us'], 3_000_000)
        self.assertEqual(report['manifest']['segments'][2]['source_end_us'], 7_000_000)
        self.assertEqual(report['sources'][0]['required_end_us'], 7_000_000)
        self.assertEqual(report['manifest']['captions'], args[0]['plan']['captions'])
        self.assertEqual(report['manifest']['canvas']['height'], 1920)
        self.assertEqual(report['manifest']['audio'], 'preserve')
        self.assertEqual(report['common_connected_agent_count'], 1)
        self.assertNotIn('private-agent', str(report))
        self.assertNotIn('private-local', str(report))
        for flag in ('playback_started', 'render_authorized', 'media_written', 'publishing_allowed'):
            self.assertFalse(report[flag])
        self.assertFalse(report['manifest']['network_allowed'])

    def test_no_common_agent_for_split_stale_short_or_image(self):
        for change in ({'agent_id': 'other'}, {'last_seen': 55}, {'last_seen': 101},
                       {'revision': 'r0'}, {'duration': 6.9}, {'media_type': 'image'}):
            with self.subTest(change=change):
                preflight, refs, now = fixture()
                refs['a'][0].update(change)
                report = build_playback_manifest(preflight, refs, now)
                self.assertEqual(report['common_connected_agent_count'], 0)
                self.assertIn('no_common_connected_source_agent', report['blockers'])
                self.assertFalse(report['playback_started'])

    def test_manifest_identity_stable_across_heartbeat_changes(self):
        preflight, refs, now = fixture()
        one = build_playback_manifest(preflight, refs, now)
        two = build_playback_manifest(preflight, refs, now + 45)
        self.assertEqual(one['manifest_id'], two['manifest_id'])
        self.assertNotEqual(one['common_connected_agent_count'], two['common_connected_agent_count'])
        preflight['plan']['audio'] = 'remove'
        preflight['plan_id'] = digest(preflight['plan'])
        self.assertNotEqual(one['manifest_id'], build_playback_manifest(preflight, refs, now)['manifest_id'])

    def test_reject_invalid_profile_and_unvalidated_plan(self):
        preflight, refs, now = fixture()
        preflight['plan']['audio'] = 'remove'
        with self.assertRaises(ValueError):
            build_playback_manifest(preflight, refs, now)
        for change in ({'fit': 'crop'}, {'width': 3840}, {'height': 0}):
            with self.subTest(change=change):
                preflight, refs, now = fixture()
                preflight['plan']['output'].update(change)
                preflight['plan_id'] = digest(preflight['plan'])
                with self.assertRaises(ValueError):
                    build_playback_manifest(preflight, refs, now)
        preflight, refs, now = fixture()
        preflight['plan']['duration'] = 120_000_001
        preflight['plan_id'] = digest(preflight['plan'])
        with self.assertRaises(ValueError):
            build_playback_manifest(preflight, refs, now)


if __name__ == '__main__':
    unittest.main()
