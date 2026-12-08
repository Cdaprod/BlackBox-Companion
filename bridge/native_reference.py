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


def acquisition_retry_at(db,key,error,now):
    """Distinguish source availability from inference retry exhaustion."""
    shared=error=='Source acquisition deferred by shared cooldown'
    reasons=('source_network_required','source_unavailable','source_locality_unverified')
    reason=next((r for r in reasons if error=='Photos sampling: '+r+'; previous observations preserved'),None)
    if not shared and not reason:return None
    row=db.execute("""SELECT f.reason,f.next_attempt FROM native_jobs j
        JOIN media_analysis m ON m.key=j.key
        JOIN source_acquisition_failures f ON f.agent_id=j.agent_id AND f.asset_id=m.asset_id AND f.revision=m.revision
        WHERE j.key=? AND coalesce(json_extract(j.payload,'$.sampling.network_access'),0)=0""",(key,)).fetchone()
    if shared:return max(now+60,row[1] if row else 0)
    if row and row[0]==reason:return max(now+60,row[1])
    return None
