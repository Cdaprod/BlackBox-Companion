"""Bounded saved-composition playback manifest; no playback or media access."""
from math import isfinite

try:
    from .render_plan import digest, require, ticks
except ImportError:
    from render_plan import digest, require, ticks


def build_playback_manifest(preflight, references, now):
    """Use a validated render plan and current registry references, not file paths.

    The result is owner-safe: agent identities and local Photos identifiers are
    intentionally excluded. Connectivity is an observation, not source residency.
    """
    plan = preflight['plan']
    require(preflight['state'] == 'metadata_preflight_passed' and
            preflight['plan_id'] == digest(plan), 'Validated saved plan required')
    output = plan['output']
    width, height = output['width'], output['height']
    require(output['fit'] == 'contain', 'Initial native playback supports contained framing only')
    require(type(width) is int and type(height) is int and
            2 <= min(width, height) <= 1080 and max(width, height) <= 1920,
            'Initial playback supports at most 1920 by 1080 in either orientation')
    require(0 < plan['duration'] <= 120_000_000, 'Initial playback supports at most 120 seconds')
    requirements = {}
    segments = []
    for item in plan['segments']:
        source = item['source']
        key = (source['asset_id'], source['revision'])
        interval = item['source_interval']
        requirements[key] = max(requirements.get(key, 0), interval['end'])
        segments.append({'source': dict(source), 'source_start_us': interval['start'],
                         'source_end_us': interval['end'], 'timeline_start_us': item['timeline_start'],
                         'duration_us': item['duration']})
    common = None
    coverage = []
    for (asset, revision), end in sorted(requirements.items()):
        agents = {ref['agent_id'] for ref in references.get(asset, [])
                  if ref['revision'] == revision and ref.get('media_type', 'video') == 'video'
                  and ticks(ref['duration']) >= end
                  and isinstance(ref['last_seen'], (int, float)) and isfinite(ref['last_seen'])
                  and 0 <= now - ref['last_seen'] < 45}
        common = agents if common is None else common & agents
        coverage.append({'asset_id': asset, 'revision': revision, 'required_end_us': end,
                         'connected_agent_count': len(agents)})
    manifest = {'schema_version': 1, 'composition_revision': plan['composition_revision'],
                'plan_id': preflight['plan_id'], 'duration_us': plan['duration'], 'rate': 1_000_000,
                'surface': 'native_apple_agent', 'network_allowed': False,
                'canvas': {'width': width, 'height': height, 'fit': 'contain'},
                'audio': plan['audio'], 'segments': segments,
                'captions': [dict(cue) for cue in plan['captions']]}
    blockers = ['native_playback_executor_not_commissioned', 'local_original_access_unverified',
                'continuous_video_audio_caption_review_unverified']
    if not common:
        blockers.append('no_common_connected_source_agent')
    return {'manifest_id': digest(manifest), 'manifest': manifest, 'sources': coverage,
            'common_connected_agent_count': len(common or ()), 'observed_at': now,
            'state': 'manifest_only', 'blockers': blockers, 'playback_started': False,
            'render_authorized': False, 'media_written': False, 'publishing_allowed': False}
