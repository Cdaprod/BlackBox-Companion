import copy
import unittest
from bridge.media_preflight import assess_execution


def fixture():
    segments = [{'source': {'asset_id': a, 'revision': 'r1'}, 'source_interval': {'end': 4_000_000}} for a in ('a', 'b')]
    plan = {'plan_id': 'p', 'plan': {'segments': segments}}
    request = {'request_id': 'q', 'state': 'awaiting_media_preflight', 'spec': {'plan_id': 'p', 'duration_us': 6_000_000, 'video': {'fps': 30}, 'audio': {'mode': 'preserve'}}, 'blockers': ['original_access_unverified', 'operator_render_approval_required']}
    sources = {a: {'references': [{'agent_id': 'secret-agent', 'revision': 'r1', 'duration': 10, 'last_seen': 99}], 'representations': [{'kind': 'fast', 'revision': 'r1', 'status': 'verified', 'observed_at': 90, 'evidence': {'original_network_required_after': False, 'url': 'private-url'}}]} for a in ('a', 'b')}
    return request, plan, sources, {'active_queries': 1, 'analysis_concurrency': 1}, 100


class MediaPreflightTests(unittest.TestCase):
    def test_prefix_is_not_original_and_no_private_identifiers(self):
        args = fixture()
        before = copy.deepcopy(args)
        report = assess_execution(*args, bridge_free_bytes=123)
        self.assertEqual(args, before)
        self.assertEqual(report, assess_execution(*args, bridge_free_bytes=123))
        self.assertEqual(report['common_connected_agent_count'], 1)
        self.assertEqual(report['sources'][0]['resource_prefix_evidence'], 'readable_prefix_at_observation')
        self.assertEqual(report['sources'][0]['evidence_age_seconds'], 10)
        self.assertEqual(report['sources'][0]['original_access'], 'unverified')
        self.assertNotIn('secret-agent', str(report))
        self.assertNotIn('private-url', str(report))
        self.assertEqual(report['state'], 'blocked')
        self.assertFalse(report['render_authorized'])
        self.assertFalse(report['media_written'])
        self.assertFalse(report['publishing_allowed'])
        self.assertIsNone(report['resources']['native_free_bytes'])
        self.assertEqual(report['resources']['bridge_free_bytes'], 123)
        self.assertEqual(report['estimate']['nominal_output_frames'], 180)
        self.assertEqual(report['estimate']['scenario_encoded_payload_bytes'], 9_144_000)

    def test_no_common_agent_and_old_evidence(self):
        for fault in ('offline', 'split', 'revision', 'short'):
            with self.subTest(fault=fault):
                request, plan, sources, governor, now = fixture()
                ref = sources['b']['references'][0]
                if fault == 'offline': ref['last_seen'] = 55
                elif fault == 'split': ref['agent_id'] = 'different'
                elif fault == 'revision': ref['revision'] = 'r0'
                else: ref['duration'] = 2
                sources['b']['representations'][0]['revision'] = 'r0'
                report = assess_execution(request, plan, sources, governor, now)
                self.assertEqual(report['common_connected_agent_count'], 0)
                self.assertIn('no_common_connected_source_agent', report['blockers'])
                self.assertEqual(report['sources'][1]['resource_prefix_evidence'], 'unknown')

    def test_network_required_and_removed_audio(self):
        request, plan, sources, governor, now = fixture()
        request['spec']['audio']['mode'] = 'remove'
        sources['a']['representations'][0]['evidence']['original_network_required_after'] = True
        result = assess_execution(request, plan, sources, governor, now)
        self.assertEqual(result['sources'][0]['resource_prefix_evidence'], 'network_required_at_observation')
        self.assertEqual(result['estimate']['scenario_encoded_payload_bytes'], 9_000_000)
        self.assertIsNone(result['estimate']['native_temporary_bytes'])

    def test_noncurrent_request_rejected(self):
        for state in ('cancelled', 'superseded', 'source_or_plan_changed'):
            request, plan, sources, governor, now = fixture()
            request['state'] = state
            with self.assertRaises(ValueError): assess_execution(request, plan, sources, governor, now)
        request, plan, sources, governor, now = fixture()
        plan['plan_id'] = 'different'
        with self.assertRaises(ValueError): assess_execution(request, plan, sources, governor, now)

    def test_duration_uses_plan_rounding_and_longest_interval(self):
        request, plan, sources, governor, now = fixture()
        plan['plan']['segments'].append({'source': {'asset_id': 'b', 'revision': 'r1'}, 'source_interval': {'end': 5_000_001}})
        sources['b']['references'][0]['duration'] = 5.0000005
        # The half-microsecond tie rounds to 5_000_000 in the plan.
        # A different, offline reference could pass metadata validation.
        sources['b']['references'].append({'agent_id': 'offline', 'revision': 'r1', 'duration': 10, 'last_seen': 55})
        report = assess_execution(request, plan, sources, governor, now)
        self.assertEqual(report['sources'][1]['required_end_us'], 5_000_001)
        self.assertEqual(report['common_connected_agent_count'], 0)
        self.assertIn('no_common_connected_source_agent', report['blockers'])
        sources['b']['references'][0]['duration'] = 5.000001
        self.assertEqual(assess_execution(request, plan, sources, governor, now)['common_connected_agent_count'], 1)

    def test_image_and_future_heartbeat_are_not_connected_video_evidence(self):
        request, plan, sources, governor, now = fixture()
        sources['b']['references'][0]['media_type'] = 'image'
        sources['b']['references'].append({'agent_id': 'secret-agent', 'revision': 'r1', 'duration': 10, 'last_seen': 101})
        result = assess_execution(request, plan, sources, governor, now)
        self.assertEqual(result['common_connected_agent_count'], 0)
        self.assertFalse(result['render_authorized'])
