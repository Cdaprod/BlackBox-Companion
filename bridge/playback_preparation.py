"""Persistent explicit playback intent; acquisition authority stays with existing workers."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field


class PreparationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    asset_id: str = Field(pattern=r'^(?:[0-9a-f]{32}|[0-9a-f]{64})$')
    revision: str = Field(min_length=1, max_length=200)
    check_local: bool = False


class PlaybackPreparation:
    def __init__(self, native, broker):
        self.n, self.r, self.broker = native, native.r, broker
        self.readiness_slots = BoundedSemaphore(2)
        with self.r.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS playback_preparation_intents(
                asset TEXT NOT NULL, revision TEXT NOT NULL, requested REAL NOT NULL,
                local_check REAL, PRIMARY KEY(asset,revision))''')

    def validate(self, asset, revision):
        try:
            item = self.r.get(asset)
        except (ValueError, KeyError):
            raise HTTPException(404, 'Video unavailable')
        if item['revision'] != revision or not self.n.retrieval.can_access(asset, 'personal_mcp'):
            raise HTTPException(409, 'Video revision or access changed')
        if item.get('media_type') == 'image':
            raise HTTPException(422, 'Video required')
        return item

    def status(self, asset, revision):
        item = self.validate(asset, revision)
        durable = getattr(self.n, 'durable', None)
        if durable and durable.lookup(asset, revision):
            return {'state': 'ready', 'complete': True}
        source = self.broker.source(asset, revision, online=False) if item['source'] == 'apple_photos' else None
        if source and isinstance(source[2], (int, float)) and source[2] > 0:
            hit = self.broker.cached_window(item, revision, 0, source[2], 'standard', source[0])
            if hit:
                key, _ = hit
                try:
                    if key[3] >= source[2]:
                        return {'state': 'ready', 'complete': True}
                finally:
                    self.broker.cache.release(key)
        if item['source'] != 'apple_photos':
            return {'state': 'failed', 'complete': False, 'can_check_local': False,
                    'reason': 'Restore access to the registered source storage, then retry playback.'}
        # A bounded cached window is not a complete video. The normal preview
        # resolver can still use it for its exact interval.
        with self.r.db() as db:
            intent = db.execute('SELECT requested,local_check FROM playback_preparation_intents WHERE asset=? AND revision=?', (asset, revision)).fetchone()
            pilot = db.execute('SELECT state,kind,expires FROM durable_pilot WHERE asset=? AND revision=?', (asset, revision)).fetchone() if durable else None
            cloud = db.execute('SELECT state FROM cloud_materialization_jobs WHERE asset=? AND revision=?', (asset, revision)).fetchone() if durable else None
            lease = db.execute('''SELECT state FROM acquisition_leases WHERE asset=? AND revision=?
                AND state IN ('active','retained') ORDER BY created DESC LIMIT 1''', (asset, revision)).fetchone()
            enabled = bool(durable and os.getenv('BLACKBOX_LOCAL_MATERIALIZATION') == '1' and
                           db.execute('SELECT enabled FROM durable_local_control WHERE id=1').fetchone()[0])
            eligible = False
            if durable:
                control = durable.cloud.control(db)
                policy = durable.cloud.broker.read(db)
                if control[0] and control[1] == policy['epoch'] and policy['policy']['enabled']:
                    eligible = bool(db.execute('''SELECT 1 FROM acquisition_leases l
                        JOIN native_assets n ON n.agent_id=l.owner AND n.asset_id=l.asset
                        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                        WHERE l.asset=? AND l.revision=? AND json_extract(n.payload,'$.revision')=l.revision
                        AND l.state='completed' AND l.actual>0 AND l.actual<=?
                        AND l.purpose IN ('visual','native_render','render_source','interactive_preview','preview')
                        AND EXISTS(SELECT 1 FROM durable_local_outcomes o WHERE o.asset=l.asset
                            AND o.revision=l.revision AND o.agent=l.owner AND o.reason='cloud_only') LIMIT 1''',
                        (asset, revision, policy['policy']['max_source_bytes'])).fetchone())
                    if not eligible:
                        eligible = bool(db.execute('''SELECT 1 FROM unknown_size_pilot_control
                            WHERE id=1 AND enabled=1 AND epoch=? AND target_asset=? AND target_revision=?''',
                            (policy['epoch'], asset, revision)).fetchone())
        state, reason = 'awaiting_authorization', 'No authorized preparation path is currently available.'
        if pilot and pilot[0] == 'claimed' and pilot[2] and pilot[2] <= time.time():
            state, reason = 'awaiting_capacity', 'Waiting for the existing worker to recover its expired lease.'
        elif pilot and pilot[0] == 'claimed':
            state = 'acquiring' if lease and lease[0] == 'active' else 'preparing'
            reason = 'The existing preparation worker is processing this video.'
        elif pilot and pilot[0] == 'pending':
            state, reason = 'queued', 'Waiting for the preparation worker.'
        elif cloud and cloud[0] in ('claimed', 'staged', 'preempting'):
            state, reason = 'preparing', 'An existing acquisition is being processed.'
        elif cloud and cloud[0] == 'failed':
            state, reason = 'failed', ('The previous cloud acquisition failed. Make the original available on this Mac in Photos '
                                      'and check for a local copy, or obtain separate authorization for a cloud retry.')
        elif pilot and pilot[0] in ('failed', 'expired', 'interrupted', 'source_unavailable'):
            state, reason = 'failed', 'The previous local preparation did not complete. You can check for a local copy.'
        elif lease:
            state, reason = 'preparing', 'An existing authorized source operation is in progress.'
        elif intent and eligible:
            state, reason = 'awaiting_capacity', 'Waiting for the authorized acquisition scheduler and its resource limits.'
        cooldown = bool(intent and intent[1] and time.time()-intent[1] < 300)
        if cooldown and state == 'failed':
            reason += ' A new local check is available five minutes after the last check.'
        return {'state': state, 'reason': reason, 'requested': bool(intent), 'complete': False,
                'can_check_local': bool(item['source'] == 'apple_photos' and enabled and
                                        not cooldown and not (pilot and pilot[0] in ('claimed', 'pending'))),
                'local_check_at': intent[1] if intent else None}

    def readiness(self, asset):
        """Read current full playback readiness without requesting an original."""
        try:
            item = self.r.get(asset)
            self.validate(asset, item['revision'])
            store = getattr(self.n, 'durable', None)
            found = store.lookup(asset, item['revision']) if store else None
            if found:
                try:
                    from .desktop_representations import DesktopRepresentation
                except ImportError:
                    from desktop_representations import DesktopRepresentation
                if isinstance(found[0], DesktopRepresentation):
                    try:
                        with found[0].store.playback_range(found[1]['digest'], found[1]['size'], 0, 1) as response:
                            if len(response.read(1)) != 1: raise OSError('Incomplete range')
                    except (HTTPException, OSError):
                        return {'asset_id': asset, 'revision': item['revision'], 'state': 'delivery_unavailable'}
                return {'asset_id': asset, 'revision': item['revision'], 'state': 'full_ready'}
            state = self.status(asset, item['revision'])['state']
            return {'asset_id': asset, 'revision': item['revision'],
                    'state': 'preview_ready' if state == 'ready' else state}
        except (HTTPException, ValueError, KeyError):
            return {'asset_id': asset, 'state': 'unavailable'}

    def readiness_batch(self, assets):
        if not self.readiness_slots.acquire(blocking=False):
            raise HTTPException(429, 'Playback readiness checks are busy')
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                return list(pool.map(self.readiness, assets))
        finally:
            self.readiness_slots.release()

    def request(self, body):
        item = self.validate(body.asset_id, body.revision)
        if self.status(body.asset_id, body.revision)['state'] == 'ready':
            return {'state': 'ready', 'complete': True}
        now = time.time()
        durable = getattr(self.n, 'durable', None)
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # Recheck access and revision in the same transaction as the intent.
            current = db.execute('''SELECT a.revision,a.source,s.visibility FROM media_assets a
                LEFT JOIN asset_scopes s ON s.asset_id=a.id WHERE a.id=?''', (body.asset_id,)).fetchone()
            if not current or current[0] != body.revision or current[2] not in (None, 'personal', 'commercial_candidate'):
                raise HTTPException(409, 'Video revision or access changed')
            db.execute('''INSERT OR IGNORE INTO playback_preparation_intents(asset,revision,requested)
                          VALUES(?,?,?)''', (body.asset_id, body.revision, now))
            if durable and current[1] == 'apple_photos' and os.getenv('BLACKBOX_LOCAL_MATERIALIZATION') == '1':
                enabled = db.execute('SELECT enabled FROM durable_local_control WHERE id=1').fetchone()[0]
                pilot = db.execute('SELECT state FROM durable_pilot WHERE asset=? AND revision=?', (body.asset_id, body.revision)).fetchone()
                active = db.execute('''SELECT 1 FROM acquisition_leases WHERE asset=? AND revision=?
                    AND state IN ('active','retained')''', (body.asset_id, body.revision)).fetchone()
                previous = db.execute('SELECT local_check FROM playback_preparation_intents WHERE asset=? AND revision=?', (body.asset_id, body.revision)).fetchone()[0]
                # An explicit local check can replace a failed worker ticket, but
                # never its cloud job or lease history. It cannot enable networking.
                retry = bool(body.check_local and pilot and pilot[0] in ('failed','expired','interrupted','source_unavailable')
                             and (previous is None or now-previous >= 300))
                if enabled and not active and (not pilot or retry):
                    db.execute('''INSERT INTO durable_pilot(asset,revision,state,kind) VALUES(?,?,'pending','local_queue')
                        ON CONFLICT(asset,revision) DO UPDATE SET state='pending',kind='local_queue',
                        agent=NULL,token=NULL,expires=NULL,source_job=NULL''', (body.asset_id, body.revision))
                    db.execute('UPDATE playback_preparation_intents SET local_check=? WHERE asset=? AND revision=?',
                               (now, body.asset_id, body.revision))
        return self.status(body.asset_id, body.revision)


def install(app, native, broker, require_auth):
    service = PlaybackPreparation(native, broker)
    try:
        from .materialization_intents import install as install_materialization
    except ImportError:
        from materialization_intents import install as install_materialization
    native.materialization_intents = install_materialization(app, native, require_auth)
    native.playback_preparation = service
    @app.get('/api/media/playback-readiness')
    def readiness(req: Request, asset_ids: str):
        require_auth(req)
        ids = list(dict.fromkeys(asset_ids.split(',')))
        import re
        if len(ids) > 16 or any(not re.fullmatch(r'(?:[0-9a-f]{32}|[0-9a-f]{64})', x) for x in ids):
            raise HTTPException(422, 'Invalid bounded asset list')
        return {'assets': service.readiness_batch(ids), 'source_acquisition': False}

    @app.post('/api/media/playback-preparation')
    def request_preparation(req: Request, body: PreparationRequest):
        require_auth(req)
        return service.request(body)

    @app.get('/api/media/playback-preparation')
    def preparation_status(req: Request, asset_id: str, revision: str):
        require_auth(req)
        return service.status(asset_id, revision)
    return service
