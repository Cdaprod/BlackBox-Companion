"""P08e: read-only admission assessment; deliberately no execution authority.

This is a review contract, not a grant, lease, render queue or renderer.
"""
import hashlib
import json


def assess_admission(preflight, request):
    """Reconcile two existing operator-authenticated snapshots, fail closed.

    Inputs must come from the current render_request and media_preflight paths.
    A response is informational and cannot authorize rendering, regardless of
    apparent resource or source readiness.
    """
    if not isinstance(preflight, dict) or not isinstance(request, dict):
        raise ValueError('Current render assessment snapshots required')
    spec = request.get('spec')
    if not isinstance(spec, dict) or request.get('state') != 'awaiting_media_preflight':
        raise ValueError('Active preparation request required')
    request_id = request.get('request_id')
    plan_id = spec.get('plan_id')
    if not isinstance(request_id, str) or not request_id or not isinstance(plan_id, str) or not plan_id:
        raise ValueError('Incomplete preparation identity')
    if (preflight.get('request_id') != request_id or preflight.get('plan_id') != plan_id
            or preflight.get('state') != 'blocked'):
        raise ValueError('Changed preparation or media preflight; recheck source revisions')
    source_reports = preflight.get('sources')
    resources = preflight.get('resources')
    if not isinstance(source_reports, list) or not source_reports or not isinstance(resources, dict):
        raise ValueError('Incomplete source or resource evidence')
    if (not isinstance(request.get('blockers'), list)
            or not isinstance(preflight.get('blockers'), list)):
        raise ValueError('Incomplete preparation blockers')
    blockers = request['blockers'] + preflight['blockers'] + [
        'operator_render_approval_required',
        'render_executor_not_implemented',
        'render_resource_admission_not_implemented',
    ]
    if any(not isinstance(blocker, str) or not blocker for blocker in blockers):
        raise ValueError('Malformed blocker')
    blockers = sorted(set(blockers))
    agent_count = preflight.get('common_connected_agent_count')
    source_count = len(source_reports)
    if type(agent_count) is not int or agent_count < 0:
        raise ValueError('Invalid common agent evidence')
    for report in source_reports:
        if (not isinstance(report, dict) or not isinstance(report.get('revision'), str)
                or not report['revision'] or not isinstance(report.get('asset_id'), str)
                or not report['asset_id']):
            raise ValueError('Invalid source evidence')
    conditions = {
        'common_source_agent': 'observed' if agent_count > 0 else 'unverified',
        'original_quality_access': 'unverified',
        'source_stream_properties': 'unverified',
        'native_encoder_capability': 'unverified',
        'native_temporary_storage': 'unverified',
        'resource_reservation': 'not_implemented',
        'operator_render_approval': 'not_granted',
        'render_executor': 'not_implemented',
    }
    source_identity = sorted((report['asset_id'], report['revision']) for report in source_reports)
    if len({asset for asset,revision in source_identity}) != source_count:
        raise ValueError('Duplicate or ambiguous source evidence')
    binding = {'schema_version': 1, 'request_id': request_id, 'plan_id': plan_id,
               'sources': source_identity, 'blockers': blockers, 'conditions': conditions}
    assessment_id = hashlib.sha256(json.dumps(binding, sort_keys=True,
                                            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    return {'schema_version': 1, 'assessment_id': assessment_id, 'request_id': request_id,
            'plan_id': plan_id, 'state': 'blocked', 'source_count': source_count,
            'conditions': conditions, 'blockers': blockers, 'render_authorized': False,
            'media_written': False, 'publishing_allowed': False,
            'admission_token': None, 'execution_grant': None}
