"""Read-only execution readiness from existing registry evidence, never admission."""
from math import isfinite

try:
    from .render_plan import ticks
except ImportError:
    from render_plan import ticks


def assess_execution(request, plan, sources, governor, now, bridge_free_bytes=None, inspections=None):
    if request['state'] != 'awaiting_media_preflight' or request['spec']['plan_id'] != plan['plan_id']:
        raise ValueError('Current preparation request required')
    spec = request['spec']
    requirements = {}
    for segment in plan['plan']['segments']:
        source = segment['source']
        key = (source['asset_id'], source['revision'])
        requirements[key] = max(requirements.get(key, 0), segment['source_interval']['end'])
    reports = []
    common = None
    for (asset, revision), end in sorted(requirements.items()):
        entry = sources.get(asset, {})
        agents = {ref['agent_id'] for ref in entry.get('references', [])
                  if ref['revision'] == revision and ref.get('media_type', 'video') == 'video'
                  and ticks(ref['duration']) >= end
                  and 0 <= now - ref['last_seen'] < 45}
        common = agents if common is None else common & agents
        fast = next((r for r in entry.get('representations', []) if r.get('kind') == 'fast'
                     and r.get('revision') == revision and r.get('status') == 'verified'), {})
        network = fast.get('evidence', {}).get('original_network_required_after')
        prefix = 'network_required_at_observation' if network is True else 'readable_prefix_at_observation' if network is False else 'unknown'
        observed = fast.get('observed_at')
        age = int(now - observed) if isinstance(observed, (int, float)) and isfinite(observed) and 0 <= observed <= now else None
        inspection = (inspections or {}).get(asset)
        if inspection and (inspection['request_id'] != request['request_id'] or inspection['asset_id'] != asset or inspection['source_revision'] != revision):
            inspection = None
        if inspection:
            # Never reuse a stale measurement or conflate metadata with verified streams.
            inspection = dict(inspection)
            observed_at = inspection.get('observed_at')
            fresh = (inspection['state'] == 'completed' and isinstance(observed_at, (int, float))
                     and isfinite(observed_at) and 0 <= now - observed_at < 300)
            if inspection['state'] == 'completed' and not fresh:
                inspection.update(state='evidence_expired', evidence=None, evidence_valid_for_seconds=0)
            if inspection['state'] != 'completed':
                inspection['evidence'] = None
            evidence = inspection.get('evidence')
            inspection['measured_duration_covers_interval'] = (evidence['duration_us'] >= end
                if evidence and evidence.get('duration_us') is not None else None)
        reports.append({'asset_id': asset, 'revision': revision, 'required_end_us': end,
                        'connected_agent_count': len(agents), 'resource_prefix_evidence': prefix,
                        'evidence_age_seconds': age, 'original_access': 'unverified',
                        'stream_properties': 'unverified', 'capability_inspection': inspection})
    # Scenario only, not an encoder setting, upper bound, or native disk measurement.
    duration = spec['duration_us']
    video_bps = 12_000_000
    audio_bps = 192_000 if spec['audio']['mode'] == 'preserve' else 0
    scenario_bytes = (duration * (video_bps + audio_bps) + 7_999_999) // 8_000_000
    blockers = list(request['blockers'])
    if not common:
        blockers.append('no_common_connected_source_agent')
    blockers.extend(['native_encoder_capability_unverified', 'native_temporary_storage_unverified',
                     'render_resource_admission_not_implemented'])
    return {'request_id': request['request_id'], 'plan_id': plan['plan_id'], 'state': 'blocked',
            'observed_at': now, 'sources': reports, 'common_connected_agent_count': len(common or ()),
            'estimate': {'nominal_output_frames': (duration * spec['video']['fps'] + 999_999) // 1_000_000,
                         'scenario_video_bps': video_bps, 'scenario_audio_bps': audio_bps,
                         'scenario_encoded_payload_bytes': scenario_bytes,
                         'native_temporary_bytes': None, 'basis': 'illustrative bitrate scenario excluding overhead; not a limit or reservation'},
            'resources': {'bridge_free_bytes': bridge_free_bytes, 'native_free_bytes': None,
                          'native_encoder': 'unverified', 'active_queries': governor.get('active_queries'),
                          'analysis_concurrency': governor.get('analysis_concurrency'),
                          'native_sampling_concurrency': governor.get('native_sampling_concurrency'),
                          'background_yielding': governor.get('background_yielding'),
                          'render_admission': 'not_implemented'},
            'blockers': blockers, 'render_authorized': False, 'media_written': False,
            'publishing_allowed': False}
