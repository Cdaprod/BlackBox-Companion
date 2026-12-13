"""Portable P08e regression tests for the read-only admission projection."""
import copy
import unittest
from bridge.render_admission import assess_admission


def fixture():
    request = {'request_id': 'req1', 'state': 'awaiting_media_preflight',
               'spec': {'plan_id': 'plan1'}, 'blockers': ['original_access_unverified']}
    preflight = {'request_id': 'req1', 'plan_id': 'plan1', 'state': 'blocked',
                 'sources': [{'asset_id': 'a', 'revision': 'r1'}, {'asset_id': 'b', 'revision': 'r1'}],
                 'resources': {'render_admission': 'not_implemented'},
                 'common_connected_agent_count': 1,
                 'blockers': ['render_resource_admission_not_implemented']}
    return preflight, request


class AdmissionTests(unittest.TestCase):
    def test_read_only_blocked_contract_and_determinism(self):
        preflight, request = fixture()
        original = copy.deepcopy((preflight, request))
        first = assess_admission(preflight, request)
        self.assertEqual(first, assess_admission(preflight, request))
        self.assertEqual((preflight, request), original)
        self.assertEqual(first['state'], 'blocked')
        self.assertFalse(first['render_authorized'])
        self.assertFalse(first['publishing_allowed'])
        self.assertFalse(first['media_written'])
        self.assertIsNone(first['execution_grant'])
        self.assertIsNone(first['admission_token'])
        self.assertEqual(first['conditions']['common_source_agent'], 'observed')
        self.assertEqual(first['conditions']['operator_render_approval'], 'not_granted')
        self.assertEqual(first['source_count'], 2)

    def test_changed_plan_and_request_identifiers_rejected(self):
        for field in ('request_id', 'plan_id'):
            preflight, request = fixture()
            preflight[field] = 'changed'
            with self.subTest(field=field), self.assertRaises(ValueError):
                assess_admission(preflight, request)

    def test_cancelled_or_superseded_request_rejected(self):
        for state in ('cancelled', 'superseded', 'source_or_plan_changed', 'not_prepared'):
            preflight, request = fixture()
            request['state'] = state
            with self.subTest(state=state), self.assertRaises(ValueError):
                assess_admission(preflight, request)

    def test_missing_or_malformed_source_rejected(self):
        for sources in (None, [], ['bad'], [{'asset_id': 'a', 'revision': ''}]):
            preflight, request = fixture()
            preflight['sources'] = sources
            with self.subTest(sources=sources), self.assertRaises(ValueError):
                assess_admission(preflight, request)

    def test_no_common_agent_never_claims_verified(self):
        preflight, request = fixture()
        preflight['common_connected_agent_count'] = 0
        result = assess_admission(preflight, request)
        self.assertEqual(result['conditions']['common_source_agent'], 'unverified')
        self.assertEqual(result['state'], 'blocked')

    def test_authorization_flags_cannot_override_denial(self):
        preflight, request = fixture()
        preflight.update(render_authorized=True, media_written=True, publishing_allowed=True)
        request.update(render_authorized=True, execution_grant={'granted': True})
        result = assess_admission(preflight, request)
        self.assertFalse(result['render_authorized'])
        self.assertIsNone(result['execution_grant'])
        self.assertIn('render_executor_not_implemented', result['blockers'])

    def test_binding_changes_when_source_revision_changes(self):
        preflight, request = fixture()
        baseline = assess_admission(preflight, request)['assessment_id']
        preflight['sources'][0]['revision'] = 'r2'
        self.assertNotEqual(assess_admission(preflight, request)['assessment_id'], baseline)

    def test_duplicate_source_identity_rejected(self):
        preflight, request = fixture()
        preflight['sources'][1] = {'asset_id': 'a', 'revision': 'r1'}
        with self.assertRaises(ValueError):
            assess_admission(preflight, request)

    def test_conflicting_revisions_for_one_asset_rejected(self):
        preflight, request = fixture()
        preflight['sources'][1] = {'asset_id': 'a', 'revision': 'r2'}
        with self.assertRaises(ValueError):
            assess_admission(preflight, request)

    def test_malformed_blockers_and_counts_rejected(self):
        for agent_count in (-1, True, None):
            preflight, request = fixture()
            preflight['common_connected_agent_count'] = agent_count
            with self.subTest(agent_count=agent_count), self.assertRaises(ValueError):
                assess_admission(preflight, request)
        preflight, request = fixture()
        request['blockers'] = ['valid', 42]
        with self.assertRaises(ValueError):
            assess_admission(preflight, request)


if __name__ == '__main__':
    unittest.main()
