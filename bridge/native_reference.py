"""Read-only parsing of untrusted native registry cache records.

Malformed, stale, or ambiguous metadata cannot claim original-access readiness.
No Photos API, file, network, queue or production writes.
"""
import json


def safe_json_object(payload):
    """Return a JSON object from stored metadata, or None if unsupported."""
    try:
        value=json.loads(payload)
    except (TypeError,ValueError):
        return None
    return value if type(value) is dict else None


def current_native_reference(payload):
    """Return structurally valid native video/image metadata, or None.

    This does not establish that the original exists, is accessible or valid.
    """
    value=safe_json_object(payload)
    if value is None:return None
    duration=value.get('duration')
    if (type(value.get('revision')) is not str or not value['revision'] or
            type(duration) not in (int,float) or not 0<duration<1000000000000 or
            value.get('media_type','video') not in ('video','image')):
        return None
    return value
