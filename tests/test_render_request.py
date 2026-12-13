"""No services or media needed: preparation is not execution."""
import copy
import unittest
from bridge.render_plan import build_render_plan, digest
from bridge.render_request import build_render_request, PROFILE
from test_render_plan import fixture


class RenderRequestTests(unittest.TestCase):
    def test_reject_forged_preflight_authority_and_missing_boundaries(self):
        original = build_render_plan(*fixture())
        for field, value in (
            ('render_authorized', True),
            ('media_written', True),
            ('publishing_allowed', True),
            ('blockers', []),
            ('blockers', ['original_access_unverified', 'render_executor_not_implemented']),
            ('blockers', ['operator_render_approval_required', 'render_executor_not_implemented']),
            ('blockers', ['operator_render_approval_required', 'original_access_unverified']),
            ('blockers', ['operator_render_approval_required', None, 'original_access_unverified', 'render_executor_not_implemented']),
        ):
            with self.subTest(field=field, value=value):
                preflight = copy.deepcopy(original)
                preflight[field] = value
                with self.assertRaises(ValueError):
                    build_render_request(preflight, original['plan_id'], PROFILE, 'sidecar_vtt', True)

    def test_reject_noninteger_duration_without_execution(self):
        original = build_render_plan(*fixture())
        for duration in (True, 6_000_000.0, None, '6000000'):
            with self.subTest(duration=duration):
                preflight = copy.deepcopy(original)
                preflight['plan']['duration'] = duration
                preflight['plan_id'] = digest(preflight['plan'])
                with self.assertRaises(ValueError):
                    build_render_request(preflight, preflight['plan_id'], PROFILE, 'sidecar_vtt', True)

    def test_exact_identity_and_no_execution(self):
        args = fixture()
        plan = build_render_plan(*args)
        before = copy.deepcopy(plan)
        result = build_render_request(plan, plan['plan_id'], PROFILE, 'sidecar_vtt', True)
        self.assertEqual(result, build_render_request(plan, plan['plan_id'], PROFILE, 'sidecar_vtt', True))
        self.assertEqual(result['request_id'], digest(result['spec']))
        self.assertEqual(plan, before)
        self.assertEqual(result['state'], 'awaiting_media_preflight')
        self.assertEqual(result['spec']['video']['fps'], 30)
        self.assertIn('operator_render_approval_required', result['blockers'])
        self.assertIn('original_access_unverified', result['blockers'])
        self.assertNotIn('encoding_profile_unselected', result['blockers'])
        for key in ('render_authorized', 'media_written', 'publishing_allowed'):
            self.assertFalse(result[key])

    def test_reject_unconfirmed_changed_plan_and_caption_loss(self):
        plan = build_render_plan(*fixture())
        for plan_id, profile, delivery, confirm in (
            ('wrong', PROFILE, 'sidecar_vtt', True),
            (plan['plan_id'], PROFILE, 'sidecar_vtt', False),
            (plan['plan_id'], 'unknown', 'sidecar_vtt', True),
            (plan['plan_id'], PROFILE, 'none', True),
        ):
            with self.subTest(plan_id=plan_id, profile=profile, delivery=delivery, confirm=confirm):
                with self.assertRaises(ValueError):
                    build_render_request(plan, plan_id, profile, delivery, confirm)

    def test_profile_bounds_and_orientation(self):
        baseline = build_render_plan(*fixture())
        for output, duration in (
            ({'width': 1080, 'height': 1920}, 120_000_000),
            ({'width': 1080, 'height': 1080}, 6_000_000),
            ({'width': 3840, 'height': 2160}, 6_000_000),
            ({'width': 1081}, 6_000_000),
            ({'container': 'mov'}, 6_000_000),
            ({'fit': 'crop'}, 6_000_000),
            ({}, 120_000_001),
        ):
            with self.subTest(output=output, duration=duration):
                plan = copy.deepcopy(baseline)
                plan['plan']['output'].update(output)
                plan['plan']['duration'] = duration
                plan['plan_id'] = digest(plan['plan'])
                if output in ({'width': 1080, 'height': 1920}, {'width': 1080, 'height': 1080}):
                    self.assertFalse(build_render_request(plan, plan['plan_id'], PROFILE, 'sidecar_vtt', True)['render_authorized'])
                else:
                    with self.assertRaises(ValueError):
                        build_render_request(plan, plan['plan_id'], PROFILE, 'sidecar_vtt', True)

    def test_no_cues_requires_no_caption_delivery(self):
        c, r, s, a = fixture()
        c['content']['captions'] = []
        c['content']['audio'] = 'remove'
        for recipe in r.values():
            recipe['content']['operations'] = [{'operation': 'remove_audio'}]
            recipe['content_hash'] = digest(recipe['content'])
        c['content_hash'] = digest(c['content'])
        plan = build_render_plan(c, r, s, a)
        result = build_render_request(plan, plan['plan_id'], PROFILE, 'none', True)
        self.assertIsNone(result['spec']['audio']['codec'])
        self.assertEqual(result['spec']['caption_delivery'], 'none')
        with self.assertRaises(ValueError):
            build_render_request(plan, plan['plan_id'], PROFILE, 'sidecar_vtt', True)


if __name__ == '__main__':
    unittest.main()
