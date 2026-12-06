"""Offline reference for the disconnected native mutation plan; no grant issuance."""
import json

try:
    from .metadata_observations import text_value, valid_value
    from .metadata_comparison import keyword_key
    from .metadata_authorizations import hex_id
except ImportError:
    from metadata_observations import text_value, valid_value
    from metadata_comparison import keyword_key
    from metadata_authorizations import hex_id

PINS = ('intent_id','comparison_id','proposal_id','evidence_snapshot_id',
        'native_observation_id','native_metadata_fingerprint','asset_id')
KEYS = set(PINS) | {'grant_id','approval_record_id','local_identifier','source_revision',
                    'baseline','additions','deadline_seconds','network_allowed','confirmed'}


def canonical_plan_binding(plan):
    """Restricted v1 bytes, not an approval, signature or general JSON canonicalizer."""
    if (not isinstance(plan, dict) or set(plan) != KEYS
        or not all(hex_id(plan[k]) for k in PINS)
        or not all(hex_id(plan[k],32) for k in ('grant_id','approval_record_id'))
        or not text_value(plan['local_identifier'],2000) or len(plan['local_identifier']) > 500
        or not text_value(plan['source_revision'],800) or len(plan['source_revision']) > 200
        or plan['network_allowed'] is not False or plan['confirmed'] is not True
        or type(plan['deadline_seconds']) is not int or not 1 <= plan['deadline_seconds'] <= 60):
        raise ValueError('Invalid plan identity or scope')
    baseline, additions = plan['baseline'], plan['additions']
    for obj in (baseline, additions):
        if (not isinstance(obj,dict) or set(obj) != {'caption','keywords'}
            or (obj['caption'] is not None and not valid_value('caption',obj['caption']))
            or not isinstance(obj['keywords'],list)
            or (obj['keywords'] and not valid_value('keywords',obj['keywords']))):
            raise ValueError('Invalid known values')
    before, after = baseline['keywords'], additions['keywords']
    if (len(after)>12 or len(before)+len(after)>64
        or (additions['caption'] is not None and baseline['caption'] is not None)
        or (additions['caption'] is None and not after)):
        raise ValueError('Invalid additive plan')
    seen = {keyword_key(v) for v in before}
    for word in after:
        key = keyword_key(word)
        if not key or key in seen: raise ValueError('Duplicate addition')
        seen.add(key)
    data = json.dumps(plan,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')
    if len(data)>32768: raise ValueError('Plan exceeds limit')
    return data


def parse_canonical_plan(data):
    if not isinstance(data,bytes) or len(data)>32768: raise ValueError('Invalid plan bytes')
    try:
        plan = json.loads(data.decode('ascii'))
        if canonical_plan_binding(plan) != data: raise ValueError('Noncanonical plan bytes')
        return plan
    except (TypeError, RecursionError) as error:
        raise ValueError('Invalid plan bytes') from error
