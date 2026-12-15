"""One explicitly requested, local-only capability inspection; never a render job."""
import json
import re
import time
import uuid
from decimal import Decimal


def ticks(value):
    return int((Decimal(str(value))*1_000_000).to_integral_value())

SCHEMA = '''CREATE TABLE IF NOT EXISTS capability_inspections(
 id TEXT PRIMARY KEY, revision TEXT NOT NULL, request_id TEXT NOT NULL,
 asset_id TEXT NOT NULL, source_revision TEXT NOT NULL, agent TEXT NOT NULL,
 local_id TEXT NOT NULL, state TEXT NOT NULL, expires REAL NOT NULL,
 result TEXT, observed REAL);'''


def validate_result(body, revision):
    fields = {'revision', 'network_allowed', 'original_access', 'duration_us',
              'width', 'height', 'nominal_fps_milli', 'audio_tracks',
              'h264_encoder_advertised', 'temporary_free_bytes'}
    if not isinstance(body, dict) or set(body) != fields or body['revision'] != revision or body['network_allowed'] is not False:
        raise ValueError('Invalid local-only inspection result')
    if body['original_access'] not in ('original_item_resolved', 'network_required', 'unavailable', 'timeout', 'unsupported'):
        raise ValueError('Invalid original access observation')
    for field, lower, upper in (('duration_us', 1, 86_400_000_000), ('width', 1, 32768),
                                ('height', 1, 32768), ('nominal_fps_milli', 1, 1_000_000),
                                ('audio_tracks', 0, 64), ('temporary_free_bytes', 0, 2**63-1)):
        value = body[field]
        if value is not None and (type(value) is not int or not lower <= value <= upper):
            raise ValueError('Invalid bounded capability measurement')
    if body['h264_encoder_advertised'] is not None and type(body['h264_encoder_advertised']) is not bool:
        raise ValueError('Invalid encoder observation')
    if body['original_access'] != 'original_item_resolved' and any(body[k] is not None for k in ('duration_us', 'width', 'height', 'nominal_fps_milli', 'audio_tracks')):
        raise ValueError('Original stream metadata requires a resolved original item')
    return dict(body)


def validate_technical(body,interval):
    keys={'codec_fourcc','natural_width','natural_height','transform_ppm','primaries','transfer','matrix','frames'}
    if not isinstance(body,dict) or set(body)!=keys:raise ValueError('Invalid technical evidence fields')
    for key in ('codec_fourcc','natural_width','natural_height'):
        value=body[key]
        if type(value) is not int or not 1<=value<=(2**32-1 if key=='codec_fourcc' else 32768):raise ValueError('Invalid technical dimensions or codec')
    t=body['transform_ppm']
    if not isinstance(t,list) or len(t)!=6 or any(type(x) is not int or abs(x)>32768000000 for x in t):raise ValueError('Invalid transform')
    for k in ('primaries','transfer','matrix'):
        x=body[k]
        if x is not None and (not isinstance(x,str) or not re.fullmatch(r'[A-Za-z0-9_ .-]{1,80}',x)):raise ValueError('Invalid color metadata')
    frames=body['frames']
    start,end=interval['start'],interval['end']
    expected=[start+(end-start)*i//4 for i in (1,2,3)]
    if not isinstance(frames,list) or len(frames)!=3:raise ValueError('Invalid decoded frame count')
    for f,at in zip(frames,expected):
        if not isinstance(f,dict) or set(f)!={'requested_us','actual_us','width','height','color_space'} or f['requested_us']!=at:raise ValueError('Invalid frame identity')
        if type(f['actual_us']) is not int or not start<=f['actual_us']<end or abs(f['actual_us']-at)>50000:raise ValueError('Decoded frame outside inspection interval')
        if any(type(f[k]) is not int or not 1<=f[k]<=192 for k in ('width','height')):raise ValueError('Invalid frame geometry')
        x=f['color_space']
        if x is not None and (not isinstance(x,str) or not re.fullmatch(r'[A-Za-z0-9_ .-]{1,80}',x)):raise ValueError('Invalid frame color space')
    return body


class CapabilityInspections:
    def __init__(self, runtime, plan, clock=time.time, track_plan=None):
        self.r, self.plan, self.clock = runtime, plan, clock
        self.track_plan=track_plan
        with self.r.db() as db:
            db.executescript(SCHEMA)

    def _current(self, db, revision, request_id):
        if request_id.startswith('technical:'):
            _,draft_id,plan_id=request_id.split(':')
            if not self.track_plan:raise ValueError('Track inspection unavailable')
            plan=self.track_plan(db,draft_id,revision)
            if plan['plan_id']!=plan_id:raise ValueError('Track inspection plan changed')
            return plan
        row = db.execute('SELECT payload,cancelled FROM render_requests WHERE revision_id=? AND request_id=?', (revision, request_id)).fetchone()
        if not row or row[1]:
            raise ValueError('Active preparation request required')
        request = json.loads(row[0])
        plan = self.plan(db, revision)
        current = db.execute('SELECT current_revision FROM compositions WHERE id=?', (plan['plan']['composition_id'],)).fetchone()
        if not current or current[0] != revision or request['spec']['plan_id'] != plan['plan_id']:
            raise ValueError('Preparation or source changed')
        return plan

    def _row(self, db, key):
        row = db.execute('SELECT * FROM capability_inspections WHERE id=?', (key,)).fetchone()
        if not row:
            raise ValueError('Inspection unavailable')
        return row

    @staticmethod
    def _source_intervals(plan, request_id, asset_id):
        picture = [s for s in plan['plan']['segments'] if s['source']['asset_id'] == asset_id]
        if not request_id.startswith('technical:'):
            return picture, None
        dialogue = [s for s in plan['plan'].get('dialogue_segments', []) if s['source']['asset_id'] == asset_id]
        matches = picture + dialogue
        if len(picture) > 1:
            raise ValueError('Technical inspection requires at most one picture interval')
        if len({s['source']['revision'] for s in matches}) > 1:
            raise ValueError('Inspection source revision is ambiguous')
        # A dialogue-only source needs locality and stream metadata, not picture sampling.
        return matches, picture[0]['source_interval'] if picture else None

    def _valid(self, db, row, plan=None):
        if plan is None:
            plan = self._current(db, row['revision'], row['request_id'])
        matches, interval = self._source_intervals(plan, row['request_id'], row['asset_id'])
        if not matches or any(s['source']['revision'] != row['source_revision'] for s in matches):
            raise ValueError('Inspection source changed')
        ref = db.execute("SELECT n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND n.agent_id=? AND n.local_id=? AND a.revoked=0 AND json_extract(n.payload,'$.revision')=? AND coalesce(json_extract(n.payload,'$.media_type'),'video')='video'", (row['asset_id'], row['agent'], row['local_id'], row['source_revision'])).fetchone()
        if not ref or ticks(json.loads(ref[0])['duration']) < max(s['source_interval']['end'] for s in matches):
            raise ValueError('Inspection source authorization changed')

    def _view(self, db, row, plan=None, now=None):
        now = self.clock() if now is None else now
        state = row['state']
        if state in ('queued', 'claimed') and now >= row['expires']:
            state = 'expired'
        if state in ('queued', 'claimed', 'completed'):
            try:
                self._valid(db, row, plan)
            except ValueError:
                state = 'source_or_request_changed'
        if state == 'completed' and not (row['observed'] is not None and 0 <= now - row['observed'] < 300):
            state = 'evidence_expired'
        picture_sampling = False
        if row['request_id'].startswith('technical:') and state in ('queued', 'claimed', 'completed'):
            current = plan if plan is not None else self._current(db, row['revision'], row['request_id'])
            _, interval = self._source_intervals(current, row['request_id'], row['asset_id'])
            picture_sampling = interval is not None
        return {'inspection_id': row['id'], 'request_id': row['request_id'], 'asset_id': row['asset_id'],
                'source_revision': row['source_revision'], 'state': state,
                'evidence': json.loads(row['result']) if state == 'completed' else None,
                'failure':json.loads(row['result']) if state=='failed' and row['result'] else None,
                'observed_at': row['observed'], 'expires_at': row['expires'],
                'evidence_valid_for_seconds': max(0, int(300 - (now - row['observed']))) if state == 'completed' else 0,
                'render_authorized': False, 'media_written': False,
                'publishing_allowed': False, 'limitations': ['No network access, original copy, or encode test; at most three local decoded frame metadata observations' if picture_sampling else 'No network access, full-original read, decode or encode test; metadata only', 'Temporary space is a snapshot, not a reservation or admission']}

    def latest_for_plan(self, db, revision, request_id, plan, now):
        """Latest attempt per pinned source; caller holds a validated read snapshot.
        Do not fall back to older evidence when a newer attempt is pending/cancelled.
        Only owner-safe views leave this method.
        """
        latest = {}
        items = plan['plan']['segments']
        if request_id.startswith('technical:'):
            items = items + plan['plan'].get('dialogue_segments', [])
        for item in items:
            source = item['source']
            asset = source['asset_id']
            if asset in latest:
                continue
            row = db.execute("""SELECT * FROM capability_inspections
                WHERE revision=? AND request_id=? AND asset_id=? AND source_revision=?
                ORDER BY rowid DESC LIMIT 1""", (revision, request_id, asset, source['revision'])).fetchone()
            latest[asset] = self._view(db, row, plan, now) if row else None
        return latest

    def create_technical(self,draft_id,revision,plan_id,asset_id,confirmed):
        if not all(isinstance(x,str) and re.fullmatch('[a-f0-9]{64}',x) for x in (draft_id,revision,plan_id,asset_id)):
            raise ValueError('Invalid technical inspection identity')
        return self.create(revision,'technical:'+draft_id+':'+plan_id,asset_id,confirmed)

    def create(self, revision, request_id, asset_id, confirmed):
        if confirmed is not True:
            raise ValueError('Explicit local-only inspection confirmation required')
        now = self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            plan = self._current(db, revision, request_id)
            matches, interval = self._source_intervals(plan, request_id, asset_id)
            if not matches:
                raise ValueError('Source not in prepared composition')
            source_revision = matches[0]['source']['revision']
            # One active inspection installation-wide; no automatic retry or background scan.
            for row in db.execute("SELECT * FROM capability_inspections WHERE state IN ('queued','claimed') AND expires>?", (now,)).fetchall():
                view = self._view(db, row)
                if view['state'] in ('queued', 'claimed'):
                    if (row['revision'], row['request_id'], row['asset_id']) == (revision, request_id, asset_id):
                        return view
                    raise ValueError('Another capability inspection is active')
            end = max(s['source_interval']['end'] for s in matches)
            refs = db.execute("SELECT n.agent_id,n.local_id,n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0 AND a.last_seen<=? AND a.last_seen>? ORDER BY a.last_seen DESC,n.agent_id", (asset_id, now, now-45)).fetchall()
            for ref in refs:
                payload = json.loads(ref[2])
                if payload['revision'] == source_revision and payload.get('media_type','video') == 'video' and ticks(payload['duration']) >= end:
                    break
            else:
                raise ValueError('No connected agent with current video reference')
            key = uuid.uuid4().hex
            db.execute('INSERT INTO capability_inspections VALUES(?,?,?,?,?,?,?,?,?,?,?)', (key, revision, request_id, asset_id, source_revision, ref[0], ref[1], 'queued', now+120, None, None))
            return self._view(db, self._row(db, key))

    def claim(self, agent):
        now = self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # A claim response may be lost after the transaction commits. The
            # same owner can recover that exact live read-only inspection.
            for row in db.execute("SELECT * FROM capability_inspections WHERE agent=? AND state IN ('claimed','queued') AND expires>? ORDER BY CASE state WHEN 'claimed' THEN 0 ELSE 1 END,expires", (agent, now)).fetchall():
                if self._view(db, row)['state'] not in ('queued','claimed'):
                    continue
                db.execute("UPDATE capability_inspections SET state='claimed' WHERE id=?", (row['id'],))
                job={'inspection_id': row['id'], 'local_identifier': row['local_id'], 'revision': row['source_revision'], 'network_allowed': False, 'deadline_seconds': int(row['expires']-now)}
                if row['request_id'].startswith('technical:'):
                    plan=self._current(db,row['revision'],row['request_id'])
                    _, interval=self._source_intervals(plan,row['request_id'],row['asset_id'])
                    if interval is not None:job['technical_interval']=interval
                return {'job':job}
            return {'job': None}

    def fail(self, agent, key, stage, reason, elapsed_ms):
        if (stage not in ('parse','authority','source','inspection','serialization','submission','cancelled')
                or reason not in ('timeout','cancelled','transport','invalid','unavailable')
                or type(elapsed_ms) is not int or not 0<=elapsed_ms<=180000):
            raise ValueError('Invalid inspection failure receipt')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._row(db,key)
            if row['agent']!=agent or row['state']!='claimed':
                raise ValueError('Inspection not assigned')
            receipt={'stage':stage,'reason':reason,'elapsed_ms':elapsed_ms}
            db.execute("UPDATE capability_inspections SET state='failed',result=?,observed=? WHERE id=?",
                       (json.dumps(receipt),self.clock(),key))
            return {'state':'failed'}

    def active(self, agent, key):
        # Cancellation check discloses neither the request nor another agent's source.
        with self.r.db() as db:
            db.execute('BEGIN')
            row = db.execute('SELECT * FROM capability_inspections WHERE id=? AND agent=?', (key, agent)).fetchone()
            return {'active': bool(row and self._view(db, row)['state'] == 'claimed')}

    def finish(self, agent, key, body):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._row(db, key)
            if row['agent'] != agent or self._view(db, row)['state'] != 'claimed':
                raise ValueError('Inspection not actively assigned')
            interval=None
            if row['request_id'].startswith('technical:'):
                plan=self._current(db,row['revision'],row['request_id'])
                _, interval=self._source_intervals(plan,row['request_id'],row['asset_id'])
            technical=interval is not None
            detail=body.get('technical') if isinstance(body,dict) else None
            evidence=validate_result({k:v for k,v in body.items() if k!='technical'} if technical and isinstance(body,dict) else body,row['source_revision'])
            if technical:
                if evidence['original_access']=='original_item_resolved':
                    evidence['technical']=validate_technical(detail,interval)
                elif detail is not None:raise ValueError('Technical evidence requires resolved original')
            db.execute("UPDATE capability_inspections SET state='completed',result=?,observed=? WHERE id=?", (json.dumps(evidence), self.clock(), key))
            return {'state': 'completed', 'render_authorized': False}

    def status(self, revision, key, cancel=False):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE' if cancel else 'BEGIN')
            row = self._row(db, key)
            if row['revision'] != revision:
                raise ValueError('Inspection unavailable')
            if cancel and row['state'] in ('queued', 'claimed', 'completed'):
                db.execute("UPDATE capability_inspections SET state='cancelled',result=NULL WHERE id=?", (key,))
                row = self._row(db, key)
            return self._view(db, row)
