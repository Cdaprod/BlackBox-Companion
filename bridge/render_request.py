"""Deterministic preparation contract; never grants execution authority."""
try:
    from .render_plan import digest, require
except ImportError:
    from render_plan import digest, require


PROFILE = 'personal-h264-30-v1'


def build_render_request(preflight, plan_id, profile, caption_delivery, confirmed):
    require(type(preflight) is dict and preflight.get('state') == 'metadata_preflight_passed', 'Metadata preflight required')
    plan = preflight.get('plan')
    require(type(plan) is dict and type(plan_id) is str and bool(plan_id), 'Valid saved plan required')
    require(plan_id == preflight.get('plan_id') == digest(plan), 'Render plan changed; check the saved plan again')
    require(preflight.get('render_authorized') is False and preflight.get('media_written') is False
            and preflight.get('publishing_allowed') is False, 'Preparation cannot inherit execution authority')
    blockers = preflight.get('blockers')
    require(type(blockers) is list and all(type(b) is str and b for b in blockers), 'Valid preflight blockers required')
    require('operator_render_approval_required' in blockers and 'original_access_unverified' in blockers
            and 'render_executor_not_implemented' in blockers, 'Preflight authorization boundaries missing')
    require(confirmed is True, 'Explicit preparation confirmation required')
    require(profile == PROFILE, 'Unsupported output profile')
    output = plan['output']
    width, height = output['width'], output['height']
    require(output['container'] == 'mp4' and output['fit'] == 'contain', 'Initial profile requires MP4 and contained framing')
    require(type(width) is int and type(height) is int and min(width, height) >= 2 and width % 2 == height % 2 == 0 and max(width, height) <= 1920 and min(width, height) <= 1080, 'Initial profile supports at most 1920 by 1080 pixels (either orientation)')
    require(type(plan.get('duration')) is int and 0 < plan['duration'] <= 120_000_000, 'Initial profile supports at most 120 seconds')
    require(caption_delivery == ('sidecar_vtt' if plan['captions'] else 'none'), 'Caption delivery must preserve saved cues as a WebVTT sidecar')
    spec = {
        'schema_version': 1,
        'plan_id': plan_id,
        'composition_id': plan['composition_id'],
        'composition_revision': plan['composition_revision'],
        'profile': profile,
        'destination': 'personal',
        'output': dict(output),
        'video': {'codec': 'h264', 'fps': 30, 'pixel_format': 'yuv420p'},
        'audio': {'mode': plan['audio'], 'codec': 'aac' if plan['audio'] == 'preserve' else None, 'sample_rate': 48000 if plan['audio'] == 'preserve' else None},
        'caption_delivery': caption_delivery,
        'duration_us': plan['duration'],
    }
    return {
        'request_id': digest(spec),
        'spec': spec,
        'state': 'awaiting_media_preflight',
        'preparation_confirmed': True,
        'render_authorized': False,
        'media_written': False,
        'publishing_allowed': False,
        'blockers': [b for b in blockers if b not in ('encoding_profile_unselected', 'caption_delivery_unselected')],
    }
