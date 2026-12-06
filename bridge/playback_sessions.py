"""Explicit local-only playback leases; no playback, rendering, or media transfer."""
import json
import time
import uuid

try:
    from .render_plan import ticks
except ImportError:
    from render_plan import ticks

ACTIVE = ('queued', 'claimed', 'playing')
SCHEMA = '''CREATE TABLE IF NOT EXISTS playback_sessions(
 id TEXT PRIMARY KEY, revision TEXT NOT NULL, manifest_id TEXT NOT NULL,
 agent TEXT NOT NULL, locators TEXT NOT NULL, state TEXT NOT NULL,
 created REAL NOT NULL, expires REAL NOT NULL, started REAL);
CREATE INDEX IF NOT EXISTS playback_sessions_revision ON playback_sessions(revision,created);'''


class PlaybackSessions:
    def __init__(self, runtime, snapshot, clock=time.time):
        self.r, self.snapshot, self.clock = runtime, snapshot, clock
        with self.r.db() as db:
            db.executescript(SCHEMA)

    @staticmethod
    def _candidates(report, refs, now, connected):
        common = None
        locations = {}
        for source in report['sources']:
            asset = source['asset_id']
            eligible = set()
            for ref in refs.get(asset, []):
                if (ref['revision'] != source['revision'] or ref.get('media_type', 'video') != 'video'
                        or ticks(ref['duration']) < source['required_end_us']
                        or not isinstance(ref.get('local_identifier'), str) or not ref['local_identifier']
                        or (connected and not 0 <= now - ref['last_seen'] < 45)):
                    continue
                agent = ref['agent_id']
                eligible.add(agent)
                locations.setdefault(agent, {})[asset] = {'asset_id': asset, 'revision': source['revision'],
                                                          'local_identifier': ref['local_identifier']}
            common = eligible if common is None else common & eligible
        return {agent: locations[agent] for agent in sorted(common or ())}

    @staticmethod
    def _view(row):
        return {'session_id': row['id'], 'composition_revision': row['revision'],
                'manifest_id': row['manifest_id'], 'state': row['state'],
                'expires_at': row['expires'], 'started_at': row['started'],
                'playback_started': row['started'] is not None, 'playback_verified': False,
                'render_authorized': False, 'media_written': False, 'publishing_allowed': False}

    @staticmethod
    def _row(db, key):
        row = db.execute('SELECT * FROM playback_sessions WHERE id=?', (key,)).fetchone()
        if not row:
            raise ValueError('Playback session unavailable')
        return row

    def _refresh(self, db, row, now):
        if row['state'] not in ACTIVE:
            return row, None
        state = None
        report = None
        if now >= row['expires'] or now < row['created']:
            state = 'expired'
        else:
            try:
                report, refs = self.snapshot(db, row['revision'], now)
                candidates = self._candidates(report, refs, now, connected=False)
                if report['manifest_id'] != row['manifest_id'] or candidates.get(row['agent']) != json.loads(row['locators']):
                    raise ValueError('Assigned source changed')
            except ValueError:
                state = 'source_or_manifest_changed'
        if state:
            db.execute('UPDATE playback_sessions SET state=? WHERE id=?', (state, row['id']))
            return self._row(db, row['id']), None
        return row, report

    def create(self, revision, manifest_id, confirmed):
        if confirmed is not True:
            raise ValueError('Explicit local playback confirmation required')
        now = self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            report, refs = self.snapshot(db, revision, now)
            if report['manifest_id'] != manifest_id:
                raise ValueError('Playback manifest changed; review again')
            for row in db.execute("SELECT * FROM playback_sessions WHERE state IN ('queued','claimed','playing')").fetchall():
                row, _ = self._refresh(db, row, now)
                if row['state'] in ACTIVE:
                    if row['revision'] == revision and row['manifest_id'] == manifest_id:
                        return self._view(row)
                    raise ValueError('Another playback session is active')
            candidates = self._candidates(report, refs, now, connected=True)
            if not candidates:
                raise ValueError('No common connected source agent')
            agent = next(iter(candidates))
            key = uuid.uuid4().hex
            db.execute('INSERT INTO playback_sessions VALUES(?,?,?,?,?,?,?,?,NULL)',
                       (key, revision, manifest_id, agent, json.dumps(candidates[agent]), 'queued', now, now+60))
            # Bound terminal history without deleting active sessions.
            db.execute("DELETE FROM playback_sessions WHERE id IN (SELECT id FROM playback_sessions WHERE state NOT IN ('queued','claimed','playing') ORDER BY created DESC,rowid DESC LIMIT -1 OFFSET 200)")
            return self._view(self._row(db, key))

    def claim(self, agent):
        now = self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for row in db.execute("SELECT * FROM playback_sessions WHERE agent=? AND state='queued' ORDER BY created", (agent,)).fetchall():
                row, report = self._refresh(db, row, now)
                if row['state'] != 'queued':
                    continue
                db.execute("UPDATE playback_sessions SET state='claimed',expires=? WHERE id=?", (now+180, row['id']))
                return {'job': {'session_id': row['id'], 'manifest_id': row['manifest_id'],
                                'manifest': report['manifest'], 'sources': list(json.loads(row['locators']).values()),
                                'deadline_seconds': 180}}
            return {'job': None}

    def active(self, agent, key):
        now = self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM playback_sessions WHERE id=? AND agent=?', (key, agent)).fetchone()
            if not row:
                return {'active': False}
            row, _ = self._refresh(db, row, now)
            return {'active': row['state'] in ('claimed', 'playing')}

    def event(self, agent, key, manifest_id, event):
        now = self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._row(db, key)
            if row['agent'] != agent or row['manifest_id'] != manifest_id:
                raise ValueError('Playback session unavailable')
            row, _ = self._refresh(db, row, now)
            allowed = {('claimed','started'): 'playing', ('playing','completed'): 'completed',
                       ('claimed','failed'): 'failed', ('playing','failed'): 'failed'}
            state = allowed.get((row['state'], event))
            if state:
                db.execute('UPDATE playback_sessions SET state=?,started=? WHERE id=?',
                           (state, now if event == 'started' else row['started'], key))
                return self._view(self._row(db, key))
        raise ValueError('Playback event not allowed for current state')

    def status(self, revision, key=None, cancel=False):
        now = self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if key is None:
                row = db.execute('SELECT * FROM playback_sessions WHERE revision=? ORDER BY created DESC,rowid DESC LIMIT 1', (revision,)).fetchone()
                if not row:
                    return {'state': 'not_requested', 'playback_started': False, 'playback_verified': False,
                            'render_authorized': False, 'media_written': False, 'publishing_allowed': False}
            else:
                row = self._row(db, key)
            if row['revision'] != revision:
                raise ValueError('Playback session unavailable')
            row, _ = self._refresh(db, row, now)
            if cancel and row['state'] in ACTIVE:
                db.execute("UPDATE playback_sessions SET state='cancelled' WHERE id=?", (row['id'],))
                row = self._row(db, row['id'])
            return self._view(row)
