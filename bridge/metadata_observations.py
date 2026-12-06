"""Explicit one-asset Photos metadata observation leases, never media or mutation jobs."""
import hashlib
import json
import time
import uuid
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

FIELDS = frozenset(('original_filename', 'creation_date', 'modification_date', 'favorite', 'hidden', 'caption', 'keywords'))
STATES = frozenset(('observed', 'empty', 'unsupported', 'denied', 'unavailable'))
ACTIVE = ('queued', 'claimed')
SCHEMA = '''CREATE TABLE IF NOT EXISTS native_metadata_observations(
 id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, revision TEXT NOT NULL,
 agent TEXT NOT NULL, local_id TEXT NOT NULL, scope TEXT NOT NULL,
 state TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
 observed REAL, result TEXT);
CREATE INDEX IF NOT EXISTS native_metadata_observations_asset ON native_metadata_observations(asset_id,revision,created);'''


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def scope_fields(fields):
    if (not isinstance(fields, list) or not 1 <= len(fields) <= len(FIELDS)
            or any(not isinstance(f, str) or f not in FIELDS for f in fields)
            or len(set(fields)) != len(fields)):
        raise ValueError('Explicit supported field scope required')
    return sorted(fields)


def text_value(value, limit, multiline=False):
    if not isinstance(value, str): return False
    try: size = len(value.encode('utf-8'))
    except UnicodeEncodeError: return False
    return (bool(value.strip()) and size <= limit
            and not any((ord(c) < 32 and not (multiline and c in '\n\r\t')) or ord(c) == 127 for c in value))


def valid_value(field, value):
    if field in ('favorite', 'hidden'):
        return type(value) is bool
    if field in ('creation_date', 'modification_date'):
        # Unix milliseconds, UTC; the native reader must not infer a time zone.
        return type(value) is int and -62135596800000 <= value <= 253402300799999
    if field == 'original_filename':
        return text_value(value, 512) and '/' not in value and '\\' not in value and value not in ('.', '..')
    if field == 'caption':
        return text_value(value, 4096, multiline=True)
    if field == 'keywords':
        return (isinstance(value, list) and 1 <= len(value) <= 64
                and all(text_value(v, 128) for v in value) and len(set(value)) == len(value))
    return False


def validate_result(body, revision, fields):
    if (not isinstance(body, dict) or set(body) != {'revision_before', 'revision_after', 'network_allowed', 'fields'}
            or body['revision_before'] != revision or body['revision_after'] != revision
            or body['network_allowed'] is not False or not isinstance(body['fields'], dict)
            or set(body['fields']) != set(fields)):
        raise ValueError('Result scope or revision mismatch')
    result = {}
    for field in fields:
        item = body['fields'][field]
        if not isinstance(item, dict) or set(item) != {'state', 'value'} or not isinstance(item['state'], str) or item['state'] not in STATES:
            raise ValueError('Invalid metadata field observation')
        state, value = item['state'], item['value']
        if state == 'observed':
            if not valid_value(field, value): raise ValueError('Invalid typed metadata value')
        elif value is not None or (state == 'empty' and field in ('favorite', 'hidden')):
            raise ValueError('Invalid non-observed metadata value')
        result[field] = {'state': state, 'value': sorted(value) if field == 'keywords' and state == 'observed' else value}
    return result


def invalidate_reference(db, agent, local_id, revision=None):
    """Call within discovery transaction before replacing/removing a reference."""
    sql = "UPDATE native_metadata_observations SET state='source_changed',result=NULL WHERE agent=? AND local_id=? AND state IN ('queued','claimed','completed')"
    args = (agent, local_id)
    if revision is not None:
        sql += ' AND revision!=?'; args += (revision,)
    db.execute(sql, args)


def invalidate_asset(db, asset, revision):
    db.execute("UPDATE native_metadata_observations SET state='source_changed',result=NULL WHERE asset_id=? AND revision!=? AND state IN ('queued','claimed','completed')", (asset, revision))


def invalidate_agent(db, agent):
    db.execute("UPDATE native_metadata_observations SET state='source_changed',result=NULL WHERE agent=? AND state IN ('queued','claimed','completed')", (agent,))


class MetadataObservations:
    def __init__(self, runtime, clock=time.time):
        self.r, self.clock = runtime, clock
        with self.r.db() as db: db.executescript(SCHEMA)

    def _reference(self, db, asset, revision, agent=None, local=None, connected=False):
        row = db.execute('SELECT source,revision FROM media_assets WHERE id=?', (asset,)).fetchone()
        if not row or tuple(row) != ('apple_photos', revision): return None
        rows = db.execute('''SELECT n.agent_id,n.local_id,n.payload,a.last_seen FROM native_assets n
            JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0
        AND NOT EXISTS (SELECT 1 FROM native_assets alias WHERE alias.agent_id=n.agent_id
            AND alias.local_id=n.local_id AND alias.asset_id!=n.asset_id)
            ORDER BY n.agent_id,n.local_id LIMIT 65''', (asset,)).fetchall()
        if len(rows) > 64: return None
        for aid, locator, payload, seen in rows:
            if agent is not None and (aid != agent or locator != local): continue
            if connected and not (isinstance(seen, (int, float)) and 0 <= self.clock()-seen < 45): continue
            try: p = json.loads(payload)
            except (ValueError, TypeError): continue
            if isinstance(p, dict) and p.get('revision') == revision and p.get('local_identifier') == locator:
                return aid, locator
        return None

    def _row(self, db, key):
        row = db.execute('SELECT * FROM native_metadata_observations WHERE id=?', (key,)).fetchone()
        if not row: raise ValueError('Observation unavailable')
        return row

    def _refresh(self, db, row, now):
        if row['state'] not in (*ACTIVE, 'completed'): return row
        state = None
        if not self._reference(db,row['asset_id'],row['revision'],row['agent'],row['local_id']): state = 'source_changed'
        elif now < row['created'] or (row['state'] in ACTIVE and now >= row['expires']): state = 'expired'
        elif row['state'] == 'completed' and not 0 <= now-row['observed'] < 300: state = 'evidence_expired'
        if state:
            db.execute('UPDATE native_metadata_observations SET state=?,result=NULL WHERE id=?',(state,row['id']))
            return self._row(db,row['id'])
        return row

    def _view(self, row):
        result = json.loads(row['result']) if row['state'] == 'completed' else None
        return {'request_id':row['id'],'asset_id':row['asset_id'],'source_revision':row['revision'],
                'scope':json.loads(row['scope']),'state':row['state'],'expires_at':row['expires'],
                'observation':result,'live_provider_verified':False,'writeback_allowed':False,
                'media_written':False,'render_authorized':False,'publishing_allowed':False}

    def create(self, asset, revision, fields, confirmed):
        if confirmed is not True: raise ValueError('Explicit metadata read confirmation required')
        fields = scope_fields(fields); now = self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for row in db.execute("SELECT * FROM native_metadata_observations WHERE state IN ('queued','claimed')").fetchall():
                row = self._refresh(db,row,now)
                if row['state'] in ACTIVE:
                    if (row['asset_id'],row['revision'],json.loads(row['scope'])) == (asset,revision,fields): return self._view(row)
                    raise ValueError('Another metadata observation is active')
            ref = self._reference(db,asset,revision,connected=True)
            if not ref:
                # Do not roll back terminal reconciliation from earlier active rows.
                db.commit()
                raise ValueError('No current connected Photos reference')
            key = uuid.uuid4().hex
            db.execute("UPDATE native_metadata_observations SET state='superseded',result=NULL WHERE asset_id=? AND state='completed'",(asset,))
            db.execute('INSERT INTO native_metadata_observations VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL)',(key,asset,revision,*ref,json.dumps(fields),'queued',now,now+120))
            db.execute("UPDATE native_metadata_observations SET state='evidence_expired',result=NULL WHERE state='completed' AND observed<=?",(now-300,))
            db.execute("DELETE FROM native_metadata_observations WHERE id IN (SELECT id FROM native_metadata_observations WHERE state NOT IN ('queued','claimed') ORDER BY created DESC,rowid DESC LIMIT -1 OFFSET 200)")
            return self._view(self._row(db,key))

    def claim(self, agent):
        now=self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for row in db.execute("SELECT * FROM native_metadata_observations WHERE agent=? AND state='queued'",(agent,)).fetchall():
                row=self._refresh(db,row,now)
                if row['state']!='queued': continue
                db.execute("UPDATE native_metadata_observations SET state='claimed' WHERE id=?",(row['id'],))
                return {'job':{'request_id':row['id'],'local_identifier':row['local_id'],'revision':row['revision'],'fields':json.loads(row['scope']),'network_allowed':False,'deadline_seconds':int(row['expires']-now)}}
            return {'job':None}

    def active(self, agent, key):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM native_metadata_observations WHERE id=? AND agent=?',(key,agent)).fetchone()
            return {'active':bool(row and self._refresh(db,row,self.clock())['state']=='claimed')}

    def finish(self, agent, key, body):
        now=self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._row(db,key)
            if row['agent']!=agent: raise ValueError('Observation inactive')
            row=self._refresh(db,row,now)
            if row['state']!='claimed':
                # Persist expiry/invalidation even though the late result is rejected.
                db.commit()
                raise ValueError('Observation inactive')
            fields=validate_result(body,row['revision'],json.loads(row['scope']))
            fingerprint=digest({'schema_version':1,'fields':fields})
            result={'observation_id':digest({'request_id':key,'fingerprint':fingerprint}),
                    'metadata_fingerprint':fingerprint,'observed_at':now,'basis':'assigned_agent_reported_photokit_read',
                    'schema_version':1,'fields':fields}
            db.execute("UPDATE native_metadata_observations SET state='completed',observed=?,result=? WHERE id=?",(now,json.dumps(result),key))
            return {'state':'completed','observation_id':result['observation_id'],'writeback_allowed':False}

    def status(self, asset, revision, key=None, cancel=False):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._row(db,key) if key else db.execute('SELECT * FROM native_metadata_observations WHERE asset_id=? AND revision=? ORDER BY created DESC,rowid DESC LIMIT 1',(asset,revision)).fetchone()
            if not row: return {'state':'not_requested','observation':None,'writeback_allowed':False,'render_authorized':False,'media_written':False,'publishing_allowed':False,'live_provider_verified':False}
            if (row['asset_id'],row['revision'])!=(asset,revision): raise ValueError('Observation unavailable')
            row=self._refresh(db,row,self.clock())
            if cancel and row['state'] in (*ACTIVE,'completed'):
                db.execute("UPDATE native_metadata_observations SET state='cancelled',result=NULL WHERE id=?",(row['id'],));row=self._row(db,row['id'])
            return self._view(row)


async def bounded_json(req):
    data=bytearray()
    async for chunk in req.stream():
        if len(data)+len(chunk)>32768: raise HTTPException(413,'Metadata body exceeds policy limit')
        data.extend(chunk)
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result: raise ValueError('Duplicate JSON key')
            result[key] = value
        return result
    def nonfinite(_): raise ValueError('Nonfinite JSON number')
    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=unique, parse_constant=nonfinite)
        # Reject lone surrogate escapes and overflowed floats as well as invalid UTF-8.
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
        pending = [(value, 0)]
        while pending:
            item, depth = pending.pop()
            if depth > 16: raise ValueError('JSON nesting exceeds metadata policy')
            if isinstance(item, dict): pending.extend((v, depth+1) for v in item.values())
            elif isinstance(item, list): pending.extend((v, depth+1) for v in item)
        return value
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422,'Invalid metadata request',headers={'Cache-Control':'private, no-store'})


def install(app, native, require_auth):
    service=native.metadata_observations
    def response(value): return JSONResponse(value,headers={'Cache-Control':'private, no-store'})
    def conflict(fn):
        try: return response(fn())
        except (ValueError,TypeError,KeyError): raise HTTPException(409,'Invalid or inactive metadata observation',headers={'Cache-Control':'private, no-store'})
    @app.post('/api/media/assets/{asset}/metadata-observations')
    async def create(req:Request,asset:str):
        require_auth(req);body=await bounded_json(req)
        if not isinstance(body,dict) or set(body)!={'revision','fields','confirmed'} or not isinstance(body['revision'],str) or not 1<=len(body['revision'])<=200: raise HTTPException(422,'Invalid metadata scope')
        return conflict(lambda:service.create(asset,body['revision'],body['fields'],body['confirmed']))
    @app.get('/api/media/assets/{asset}/metadata-observations')
    def latest(req:Request,asset:str,revision:str):
        require_auth(req);return conflict(lambda:service.status(asset,revision))
    @app.get('/api/media/assets/{asset}/metadata-observations/{key}')
    def status(req:Request,asset:str,key:str,revision:str):
        require_auth(req);return conflict(lambda:service.status(asset,revision,key))
    @app.delete('/api/media/assets/{asset}/metadata-observations/{key}')
    def cancel(req:Request,asset:str,key:str,revision:str):
        require_auth(req);return conflict(lambda:service.status(asset,revision,key,cancel=True))
    @app.post('/api/media/agent/metadata-observations/claim')
    def claim(req:Request): return conflict(lambda:service.claim(native.authenticate(req)))
    @app.post('/api/media/agent/metadata-observations/{key}/active')
    def active(req:Request,key:str): return conflict(lambda:service.active(native.authenticate(req),key))
    @app.post('/api/media/agent/metadata-observations/{key}/result')
    async def result(req:Request,key:str):
        agent=native.authenticate(req);body=await bounded_json(req)
        return conflict(lambda:service.finish(agent,key,body))
