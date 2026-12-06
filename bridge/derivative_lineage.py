"""P09: deterministic derivative registration *drafts*, never output registration.

No production route, source-file access, render invocation or grant is installed.
Database helpers operate only on caller-supplied synthetic SQLite fixtures.
"""
import hashlib
import json
import re


DRAFT_SCHEMA = '''CREATE TABLE IF NOT EXISTS derivative_registration_drafts(
    draft_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state='unregistered')
);
CREATE TRIGGER IF NOT EXISTS derivative_registration_drafts_immutable_update
BEFORE UPDATE ON derivative_registration_drafts
BEGIN SELECT RAISE(ABORT, 'Derivative draft is immutable'); END;
CREATE TRIGGER IF NOT EXISTS derivative_registration_drafts_immutable_delete
BEFORE DELETE ON derivative_registration_drafts
BEGIN SELECT RAISE(ABORT, 'Derivative draft is immutable'); END;'''


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False, ensure_ascii=False)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode('utf-8')).hexdigest()


def _producer_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _fields(value, fields, label):
    _require(type(value) is dict and set(value) == set(fields), 'Invalid '+label+' fields')


def _identity(value, label):
    _require(type(value) is str and 0 < len(value.encode('utf-8')) <= 256 and '\x00' not in value,
             'Invalid '+label)
    return value


def prepare_draft(preflight, request, artifact, current_revisions):
    """Construct a non-authoritative draft from an immutable prepared plan.

    artifact is synthetic measured metadata; its existence/validity is NOT
    asserted. No filesystem locator, URL or private identifier is accepted.
    """
    _fields(artifact, ('sha256', 'bytes', 'container', 'width', 'height', 'duration_us'), 'artifact')
    _require(type(artifact['sha256']) is str and re.fullmatch('[0-9a-f]{64}', artifact['sha256']) is not None,
             'Invalid artifact digest')
    for key in ('bytes', 'width', 'height', 'duration_us'):
        _require(type(artifact[key]) is int and artifact[key] > 0, 'Invalid artifact '+key)
    _require(artifact['container'] == 'mp4' and artifact['width'] % 2 == artifact['height'] % 2 == 0,
             'Unsupported output container or dimensions')
    _require(type(preflight) is dict and type(request) is dict, 'Missing prepared plan')
    plan = preflight.get('plan')
    spec = request.get('spec')
    _require(type(plan) is dict and type(spec) is dict, 'Missing plan or request')
    _require(preflight.get('plan_id') == _producer_digest(plan) and spec.get('plan_id') == preflight['plan_id'],
             'Plan identity mismatch')
    _require(request.get('request_id') == _producer_digest(spec), 'Request identity mismatch')
    _require(request.get('state') == 'awaiting_media_preflight' and
             request.get('render_authorized') is False and request.get('media_written') is False,
             'Execution state is not eligible for offline draft')
    _require(type(plan.get('schema_version')) is int and plan['schema_version'] == 1 and
             type(spec.get('schema_version')) is int and spec['schema_version'] == 1 and
             preflight.get('state') == 'metadata_preflight_passed' and
             request.get('preparation_confirmed') is True and
             request.get('publishing_allowed') is False and plan.get('destination') == 'personal',
             'Unsupported plan schema or destination')
    _require(spec.get('composition_id') == plan.get('composition_id') and
             spec.get('composition_revision') == plan.get('composition_revision') and
             spec.get('destination') == plan['destination'] and
             spec.get('duration_us') == plan.get('duration'), 'Composition plan binding mismatch')
    output = spec.get('output')
    _require(type(output) is dict and output.get('container') == artifact['container'] and
             output.get('width') == artifact['width'] and output.get('height') == artifact['height'] and
             spec['duration_us'] == artifact['duration_us'], 'Artifact output mismatch')
    _require(type(current_revisions) is dict, 'Current revision snapshot required')
    segments = plan.get('segments')
    _require(type(segments) is list and 2 <= len(segments) <= 12, 'Invalid source segments')
    provenance = []
    offset = 0
    for segment in segments:
        _require(type(segment) is dict and type(segment.get('source')) is dict,
                 'Invalid source evidence')
        source = segment['source']
        asset = _identity(source.get('asset_id'), 'asset identity')
        revision = _identity(source.get('revision'), 'revision identity')
        _require(current_revisions.get(asset) == revision, 'Stale or unavailable source revision')
        for key in ('selection_id', 'recipe_revision', 'recipe_content_hash'):
            _identity(segment.get(key), key)
        interval = segment.get('source_interval')
        _require(type(interval) is dict and type(interval.get('start')) is int and
                 type(interval.get('end')) is int and type(interval.get('rate')) is int and
                 interval['rate'] == 1000000 and 0 <= interval['start'] < interval['end'],
                 'Invalid source interval')
        _require(type(segment.get('duration')) is int and
                 segment['duration'] == interval['end'] - interval['start'], 'Invalid segment duration')
        _require(type(segment.get('timeline_start')) is int and
                 segment['timeline_start'] == offset, 'Noncontiguous derivative timeline')
        offset += segment['duration']
        provenance.append({'source': {'asset_id': asset, 'revision': revision},
                           'selection_id': segment['selection_id'],
                           'recipe_revision': segment['recipe_revision'],
                           'recipe_content_hash': segment['recipe_content_hash'],
                           'source_interval': {'start': interval['start'], 'end': interval['end'], 'rate': 1000000}})
    _require(type(plan.get('duration')) is int and offset == plan['duration'], 'Plan duration mismatch')
    _require(len({s['source']['asset_id'] for s in provenance}) >= 2, 'At least two assets required')
    lineage = {'schema_version': 1, 'composition_id': _identity(plan['composition_id'], 'composition'),
               'composition_revision': _identity(plan['composition_revision'], 'composition revision'),
               'composition_content_hash': _identity(plan['composition_content_hash'], 'content hash'),
               'plan_id': preflight['plan_id'], 'request_id': request['request_id'],
               'destination': 'personal', 'segments': provenance,
               'artifact': dict(artifact)}
    record = {'schema_version': 1, 'draft_id': _digest(lineage), 'lineage': lineage,
              'state': 'unregistered', 'registration_authorized': False, 'media_written': False,
              'published': False, 'artifact_verified': False}
    return record


def validate_draft(record, preflight, request, current_revisions):
    """Reject tampering and stale evidence without granting registration authority."""
    _fields(record, ('schema_version', 'draft_id', 'lineage', 'state', 'registration_authorized',
                     'media_written', 'published', 'artifact_verified'), 'draft')
    _require(type(record['schema_version']) is int and record['schema_version'] == 1 and
             record['state'] == 'unregistered' and
             record['registration_authorized'] is False and record['media_written'] is False and
             record['published'] is False and record['artifact_verified'] is False, 'Draft state must remain denied')
    lineage = record['lineage']
    _fields(lineage, ('schema_version', 'composition_id', 'composition_revision',
                      'composition_content_hash', 'plan_id', 'request_id', 'destination',
                      'segments', 'artifact'), 'lineage')
    expected = prepare_draft(preflight, request, lineage['artifact'], current_revisions)
    _require(_canonical(record) == _canonical(expected), 'Derivative lineage mismatch')
    return True


def stage_synthetic(db, record, preflight, request, current_revisions):
    """Append-only *unregistered* drafts in a caller-controlled test SQLite DB.

    Deliberately absent from production route installers, constructors and registry.
    """
    validate_draft(record, preflight, request, current_revisions)
    payload = _canonical(record)
    db.execute('INSERT OR IGNORE INTO derivative_registration_drafts(draft_id,payload,state) VALUES(?,?,?)',
               (record['draft_id'], payload, 'unregistered'))
    created = db.execute('SELECT changes()').fetchone()[0] == 1
    row = db.execute('SELECT payload,state FROM derivative_registration_drafts WHERE draft_id=?',
                     (record['draft_id'],)).fetchone()
    _require(row == (payload, 'unregistered'), 'Draft identity collision or mutation')
    return {'draft_id': record['draft_id'], 'created': created, 'state': 'unregistered'}
