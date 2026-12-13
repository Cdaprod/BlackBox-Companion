"""Read-only deterministic composition preflight. No media access or execution."""
import hashlib
import json
from decimal import Decimal


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def ticks(value):
    if type(value) not in (int, float):
        raise ValueError('Invalid numeric source clock')
    clock = Decimal(str(value))
    if not clock.is_finite() or not 0 <= clock < 1_000_000_000_000:
        raise ValueError('Invalid numeric source clock')
    return int((clock * 1_000_000).to_integral_value())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def eligible_video_reference(ref, revision, end):
    # Native observation caches are untrusted; a single bad row may not crash preflight.
    if type(ref) is not dict or ref.get('revision') != revision or ref.get('media_type', 'video') != 'video':
        return False
    duration=ref.get('duration')
    return type(duration) in (int,float) and 0 < duration < 1000000000000 and ticks(duration) >= end


def build_render_plan(composition, recipes, selections, sources):
    """Inputs are registry snapshots, not operator-supplied paths or command lines."""
    content = composition['content']
    require(digest(content) == composition['content_hash'], 'Composition content hash mismatch')
    require(content['schema_version'] == 1 and content['rate'] == 1_000_000, 'Unsupported composition timebase')
    require(content['destination'] == 'personal', 'Only personal composition plans are supported')
    require(content['audio'] in ('preserve', 'remove'), 'Unsupported audio policy')
    timeline = content['timeline']
    require(2 <= len(timeline) <= 12, 'Invalid composition source count')
    require(len({item['source']['asset_id'] for item in timeline}) >= 2, 'Composition requires distinct assets')
    output = content['output']
    operations = [{'operation': 'remove_audio'}] if content['audio'] == 'remove' else []
    offset = 0
    segments = []
    for item in timeline:
        source = item['source']
        interval = item['source_interval']
        start, end = interval['start'], interval['end']
        require(type(start) is int and type(end) is int and 0 <= start < end and interval['rate'] == 1_000_000, 'Invalid source interval')
        length = end - start
        require(item['timeline_start'] == offset and item['duration'] == length, 'Noncontiguous or inconsistent timeline')
        current = sources.get(source['asset_id'])
        require(current and current['revision'] == source['revision'], 'Composition source is stale or unavailable')
        require(current['provider'] == 'apple_photos', 'Unsupported source provider')
        require(any(eligible_video_reference(ref,source['revision'],end) for ref in current['references']), 'Authorized current video reference or duration unavailable')
        selection = selections.get(item['selection_id'])
        require(selection and selection['asset_id'] == source['asset_id'] and selection['revision'] == source['revision'], 'Saved selection source mismatch')
        require(ticks(selection['start']) == start and ticks(selection['end']) == end, 'Saved selection interval mismatch')
        recipe = recipes.get(item['recipe_revision'])
        require(recipe and digest(recipe['content']) == recipe['content_hash'], 'Component recipe missing or content hash mismatch')
        component = recipe['content']
        require(component['schema_version'] == 1 and component['source'] == source and component['interval'] == interval and component['selection_id'] == item['selection_id'], 'Component recipe source or interval mismatch')
        require(component['output'] == output and component['operations'] == operations, 'Component recipe output or audio mismatch')
        segments.append({'source': source, 'selection_id': item['selection_id'], 'recipe_revision': item['recipe_revision'], 'recipe_content_hash': recipe['content_hash'], 'source_interval': interval, 'timeline_start': offset, 'duration': length})
        offset += length
    require(content['duration'] == offset, 'Composition duration mismatch')
    cues = content.get('captions', [])
    previous_end = 0
    for cue in cues:
        start, end = cue['start_us'], cue['end_us']
        require(type(start) is int and type(end) is int and previous_end <= start < end <= offset and start % 1000 == end % 1000 == 0, 'Invalid caption timeline')
        require(cue['provenance'] == 'operator_authored' and bool(cue['text'].strip()), 'Unsupported caption provenance or empty text')
        previous_end = end
    plan = {'schema_version': 1, 'composition_id': composition['composition_id'], 'composition_revision': composition['revision_id'], 'composition_content_hash': composition['content_hash'], 'destination': 'personal', 'rate': 1_000_000, 'duration': offset, 'segments': segments, 'output': output, 'audio': content['audio'], 'captions': cues, 'caption_delivery': 'unselected' if cues else 'none'}
    blockers = ['original_access_unverified', 'stream_geometry_and_timing_unverified', 'encoding_profile_unselected', 'resource_budget_unverified', 'operator_render_approval_required', 'render_executor_not_implemented']
    if cues:
        blockers.append('caption_delivery_unselected')
    return {'plan_id': digest(plan), 'plan': plan, 'state': 'metadata_preflight_passed', 'blockers': blockers, 'render_authorized': False, 'media_written': False, 'publishing_allowed': False}
