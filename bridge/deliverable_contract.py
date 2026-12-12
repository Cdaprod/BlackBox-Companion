"""P10: pure, non-exportable deliverable and destination review contract.

No publishing, signing, file generation, upload, path resolution or download.
Only the currently supported personal composition can have a draft manifest.
"""
import hashlib
import json
import re
import unicodedata

try:
    from .derivative_lineage import validate_draft
except ImportError:
    from derivative_lineage import validate_draft


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _hash(value):
    return hashlib.sha256(_canonical(value).encode('utf-8')).hexdigest()


def _shape(value, keys, label):
    _require(type(value) is dict and set(value) == set(keys), 'Unsupported '+label+' fields')


def _text(value, max_bytes, label):
    _require(type(value) is str, 'Invalid '+label)
    try:
        encoded = value.encode('utf-8', 'strict')
    except UnicodeError as exc:
        raise ValueError('Invalid '+label+' UTF-8') from exc
    _require(value == unicodedata.normalize('NFC', value) and 0 < len(encoded) <= max_bytes and
             all(ord(c) >= 32 and ord(c) != 127 for c in value), 'Invalid '+label)
    return value


def _digest(value, label):
    _require(type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None,
             'Invalid '+label+' fingerprint')
    return value


def build_deliverable_draft(derivative, preflight, request, current_revisions, destination, metadata, caption):
    """Return immutable input-bound, permanently blocked *intent* only."""
    _require(validate_draft(derivative, preflight, request, current_revisions), 'Invalid derivative')
    _require(destination == 'personal_studio_review', 'Destination unsupported or not commissioned')
    _shape(metadata, ('title', 'description', 'keywords'), 'metadata')
    title = _text(metadata['title'], 160, 'title')
    description = _text(metadata['description'], 4096, 'description')
    keywords = metadata['keywords']
    _require(type(keywords) is list and len(keywords) <= 30, 'Invalid keywords')
    keywords = [_text(keyword, 80, 'keyword') for keyword in keywords]
    _require(len({keyword.casefold() for keyword in keywords}) == len(keywords), 'Duplicate keywords')
    spec = request['spec']
    policy = spec.get('caption_delivery')
    _require(policy in ('none', 'sidecar_vtt'), 'Unsupported caption policy')
    if policy == 'sidecar_vtt':
        _shape(caption, ('sha256', 'bytes'), 'caption')
        _digest(caption['sha256'], 'caption')
        _require(type(caption['bytes']) is int and caption['bytes'] > 0, 'Invalid caption size')
        captions = {'role': 'caption_vtt', 'sha256': caption['sha256'], 'bytes': caption['bytes'],
                    'verified': False}
    else:
        _require(caption is None, 'Unexpected caption candidate')
        captions = None
    artifact = derivative['lineage']['artifact']
    video = {'role': 'video', 'sha256': _digest(artifact['sha256'], 'video'),
             'bytes': artifact['bytes'], 'container': 'mp4', 'verified': False}
    binding = {'schema_version': 1, 'derivative_draft_id': derivative['draft_id'],
               'plan_id': derivative['lineage']['plan_id'],
               'request_id': derivative['lineage']['request_id'],
               'composition_revision': derivative['lineage']['composition_revision'],
               'destination': 'personal_studio_review',
               'metadata': {'title': title, 'description': description, 'keywords': keywords},
               'video': video, 'captions': captions}
    return {'schema_version': 1, 'manifest_id': _hash(binding), 'binding': binding,
            'state': 'review_only', 'files_created': False, 'download_ready': False,
            'destination_authorized': False, 'rights_cleared': False,
            'publication_allowed': False, 'originals_unchanged': True,
            'blockers': ['output_not_rendered_or_verified', 'owner_download_not_implemented',
                         'destination_policy_unreviewed', 'rights_review_required',
                         'publishing_not_authorized']}


def validate_deliverable_draft(manifest, derivative, preflight, request, current_revisions):
    _shape(manifest, ('schema_version', 'manifest_id', 'binding', 'state', 'files_created',
                      'download_ready', 'destination_authorized', 'rights_cleared',
                      'publication_allowed', 'originals_unchanged', 'blockers'), 'manifest')
    _shape(manifest.get('binding'), ('schema_version', 'derivative_draft_id', 'plan_id',
           'request_id', 'composition_revision', 'destination', 'metadata', 'video', 'captions'),
           'manifest binding')
    b = manifest['binding']
    _require(type(manifest['schema_version']) is int and manifest['schema_version'] == 1 and
             type(b['schema_version']) is int and b['schema_version'] == 1 and
             manifest['originals_unchanged'] is True and
             all(manifest[name] is False for name in ('files_created', 'download_ready',
             'destination_authorized', 'rights_cleared', 'publication_allowed')),
             'Invalid delivery authority flags or schema version')
    caption = b['captions']
    if caption is not None:
        _shape(caption, ('role', 'sha256', 'bytes', 'verified'), 'caption record')
        _require(caption['role'] == 'caption_vtt' and caption['verified'] is False,
                 'Invalid caption evidence')
        caption = {'sha256': caption['sha256'], 'bytes': caption['bytes']}
    expected = build_deliverable_draft(derivative, preflight, request, current_revisions,
                                       b['destination'], b['metadata'], caption)
    _require(_canonical(manifest) == _canonical(expected), 'Manifest changed or authorization was forged')
    return True
