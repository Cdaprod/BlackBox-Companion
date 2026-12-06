"""Owner-only projection of existing Photos discovery metadata; no mutation or indexing."""
import hashlib
import json
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse


SCHEMA_VERSION = 1
MAX_REFERENCES = 64
# These fields are not present in the current discovery contract. Unknown is not empty.
UNCOLLECTED = ('original_filename', 'creation_date', 'modification_date', 'time_zone',
               'caption', 'keywords', 'location', 'favorite', 'hidden', 'albums',
               'camera_make', 'camera_model', 'lens', 'focal_length', 'aperture',
               'codec', 'frame_rate', 'hdr', 'size_bytes')
AUTHORITY = {
    'native': {'authority': 'apple_photos', 'basis': 'provider_reported_discovery',
               'access': 'owner_read_only', 'writeback': 'not_implemented'},
    'semantic': {'authority': 'companion', 'basis': 'observations_and_operator_context',
                 'merged_into_native': False},
    'commercial': {'authority': 'companion_destination_workflow', 'basis': 'destination_metadata_and_rights_review',
                   'merged_into_native': False},
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def values(payload):
    def dimension(key):
        v = payload.get(key)
        return v if type(v) is int and 0 < v <= 32768 else None
    media = payload.get('media_type', 'video')
    if media not in ('image', 'video'):
        media = None
    duration = payload.get('duration')
    if (type(duration) not in (int, float) or not 0 <= duration <= 86400
            or media is None or (media == 'image' and duration != 0) or (media == 'video' and duration <= 0)):
        duration = None
    name = payload.get('filename')
    if not isinstance(name, str) or not 0 < len(name) <= 300 or any(ord(c) < 32 or ord(c) == 127 for c in name):
        name = None
    capture = payload.get('capture_kind', 'unknown')
    if capture not in ('camera', 'screenshot', 'screen_recording'):
        capture = None
    return {'display_filename': name, 'media_type': media, 'duration_seconds': float(duration) if duration is not None else None,
            'pixel_width': dimension('width'), 'pixel_height': dimension('height'), 'capture_kind': capture}


def project(db, asset_id, expected_revision):
    asset = db.execute('SELECT source,revision FROM media_assets WHERE id=?', (asset_id,)).fetchone()
    if not asset or asset[0] != 'apple_photos':
        raise LookupError('Photos asset unavailable')
    revision = asset[1]
    if revision != expected_revision:
        raise ValueError('Source revision changed; refresh the asset')
    # One read snapshot; only extant non-revoked references, never semantic or stock tables.
    rows = db.execute('''SELECT n.local_id,n.payload FROM native_assets n
        JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0
        AND NOT EXISTS (SELECT 1 FROM native_assets alias WHERE alias.agent_id=n.agent_id
            AND alias.local_id=n.local_id AND alias.asset_id!=n.asset_id)
        LIMIT ?''', (asset_id, MAX_REFERENCES + 1)).fetchall()
    if len(rows) > MAX_REFERENCES:
        raise ValueError('Reference coverage exceeds projection limit')
    current = []
    for local, encoded in rows:
        try:
            payload = json.loads(encoded)
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict) or payload.get('revision') != revision or payload.get('local_identifier') != local:
            continue
        current.append(values(payload))
    fields = {}
    for key in values({}):
        observed = [row[key] for row in current if row[key] is not None]
        distinct = set(observed)
        state = ('conflicting' if len(distinct) > 1 else 'unknown' if not observed else
                 'observed' if len(observed) == len(current) else 'partial')
        fields[key] = {'state': state, 'value': observed[0] if len(distinct) == 1 else None,
                       'basis': 'registered_photos_discovery', 'reference_count': len(observed)}
    for key in UNCOLLECTED:
        fields[key] = {'state': 'not_collected', 'value': None, 'basis': 'not_in_projection_contract', 'reference_count': 0}
    fingerprint_fields = {key: {k: v for k, v in field.items() if k != 'reference_count'} for key, field in fields.items()}
    return {'schema_version': SCHEMA_VERSION, 'asset_id': asset_id, 'source_revision': revision,
            'source_revision_basis': 'existing_photos_observation_revision_not_content_hash',
            'state': 'registered_observation' if current else 'no_current_authorized_reference',
            'current_reference_count': len(current), 'metadata_observed_at': None,
            'metadata_fingerprint': digest({'schema_version': SCHEMA_VERSION, 'fields': fingerprint_fields}) if current else None,
            'metadata_fingerprint_basis': 'projected_field_values_and_states_not_provider_revision',
            'authority': {key: dict(value) for key, value in AUTHORITY.items()}, 'native_fields': fields,
            'live_provider_verified': False, 'writeback_allowed': False, 'media_written': False,
            'render_authorized': False, 'publishing_allowed': False}


def install(app, runtime, require_auth):
    @app.get('/api/media/assets/{asset_id}/native-metadata')
    def native_metadata(req: Request, asset_id: str, revision: str):
        require_auth(req)
        try:
            with runtime.db() as db:
                db.execute('BEGIN')
                report = project(db, asset_id, revision)
            return JSONResponse(report, headers={'Cache-Control': 'private, no-store'})
        except LookupError as error:
            raise HTTPException(404, str(error), headers={'Cache-Control': 'private, no-store'})
        except ValueError as error:
            raise HTTPException(409, str(error), headers={'Cache-Control': 'private, no-store'})
