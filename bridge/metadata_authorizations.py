"""Owner approval records only. No executable grant, native route or Photos mutation."""
import json
import math
import os
import re
import uuid
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

try:
    from .metadata_comparison import compare, latest_evidence, keyword_key
    from .metadata_proposals import propose, digest
    from .metadata_observations import valid_value, bounded_json
except ImportError:
    from metadata_comparison import compare, latest_evidence, keyword_key
    from metadata_proposals import propose, digest
    from metadata_observations import valid_value, bounded_json

PINS = ('comparison_id','proposal_id','evidence_snapshot_id','native_observation_id','native_metadata_fingerprint')
FLAG = 'COMPANION_METADATA_APPROVAL_RECORDING_ENABLED'
HEADERS = {'Cache-Control':'private, no-store'}
SCHEMA = '''CREATE TABLE IF NOT EXISTS metadata_approval_records(
 id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, revision TEXT NOT NULL,
 state TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
 ended REAL, reason TEXT, intent TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS metadata_approval_asset ON metadata_approval_records(asset_id,revision,created);'''


def hex_id(value, length=64):
    return isinstance(value,str) and re.fullmatch('[a-f0-9]{'+str(length)+'}',value) is not None


def request_intent(current, body):
    if not isinstance(body,dict) or set(body)!=set(PINS)|{'revision','selection','confirmed'} or body['confirmed'] is not True:
        raise ValueError('Explicit field approval required')
    if (body['revision']!=current['source_revision'] or any(not hex_id(body[k]) or body[k]!=current[k] for k in PINS)):
        raise ValueError('Comparison changed or native baseline missing')
    selection=body['selection']
    if not isinstance(selection,dict) or set(selection)!={'caption','keywords'} or type(selection['caption']) is not bool:
        raise ValueError('Invalid field selection')
    words=selection['keywords']
    if not isinstance(words,list) or len(words)>12 or any(not valid_value('keywords',[v]) for v in words) or len(set(words))!=len(words) or not (selection['caption'] or words):
        raise ValueError('Explicit nonempty additions required')
    fields={}
    if selection['caption']:
        c=current['caption']
        if c['action']!='review_addition' or c['native']!={'state':'empty','value':None} or c['proposal']['state']!='proposed' or not valid_value('caption',c['proposal']['value']):
            raise ValueError('Caption must be explicitly empty')
        fields['caption']={'baseline_hash':digest(c['native']),'addition_hash':digest(c['proposal']['value']),
                           'result_hash':digest(c['proposal']['value']),'candidate_hash':digest(c['proposal'])}
    if words:
        k=current['keywords']; native=k['native']; baseline=native['value'] if native['state']=='observed' else [] if native=={'state':'empty','value':None} else None
        if baseline is None or (baseline and not valid_value('keywords',baseline)):
            raise ValueError('Native keyword baseline unavailable')
        candidates=k['additions']; indices=[i for i,c in enumerate(candidates) if c['value'] in words]
        if len(indices)!=len(words) or len(words)>k['remaining_capacity'] or len(baseline)+len(words)>64:
            raise ValueError('Keyword selection conflicts with baseline or capacity')
        additions=[candidates[i]['value'] for i in indices]
        keys={keyword_key(v) for v in baseline}
        for value in additions:
            key=keyword_key(value)
            if not key or key in keys: raise ValueError('Duplicate keyword addition')
            keys.add(key)
        fields['keywords']={'baseline_hash':digest(native),'addition_hash':digest(additions),'result_hash':digest(baseline+additions),
                            'candidate_indices':indices,'candidate_hashes':[digest(candidates[i]) for i in indices]}
    return {'schema_version':1,'policy':'metadata-approval-record-v1','asset_id':current['asset_id'],
            'source_revision':current['source_revision'],**{k:current[k] for k in PINS},
            'native_observed_at':current['native_observed_at'],'native_expires_at':current['native_expires_at'],
            'fields':fields,'actor':'authenticated_owner','execution_policy':'disabled_no_executor'}


class ApprovalRecords:
    def __init__(self,runtime,snapshot,clock,enabled=lambda:os.getenv(FLAG)=='true'):
        self.r,self.snapshot,self.clock,self.enabled=runtime,snapshot,clock,enabled
        with self.r.db() as db: db.executescript(SCHEMA)

    def _row(self,db,key):
        return db.execute('SELECT * FROM metadata_approval_records WHERE id=?',(key,)).fetchone()

    def _end(self,db,row,state,reason,now):
        db.execute('UPDATE metadata_approval_records SET state=?,reason=?,ended=? WHERE id=? AND state=\'recorded\'',(state,reason,now,row['id']))
        return self._row(db,row['id'])

    def _refresh(self,db,row,now):
        if row['state']!='recorded': return row
        if not self.enabled(): return self._end(db,row,'invalidated','recording_disabled',now)
        if not row['created']<=now<row['expires']: return self._end(db,row,'expired','deadline_or_clock',now)
        try:
            current=self.snapshot(db,row['asset_id'],row['revision'],now)
            intent=json.loads(row['intent'])
            if any(current[k]!=intent[k] for k in PINS): raise ValueError('Evidence changed')
        except (ValueError,LookupError,TypeError,KeyError): return self._end(db,row,'invalidated','evidence_changed',now)
        return row

    def _view(self,row):
        result={'state':'not_recorded'} if row is None else {'record_id':row['id'],'asset_id':row['asset_id'],'source_revision':row['revision'],
            'state':row['state'],'created_at':row['created'],'expires_at':row['expires'],'ended_at':row['ended'],
            'reason':row['reason'],'intent':json.loads(row['intent']),'intent_id':digest(json.loads(row['intent']))}
        return {**result,'recording_enabled':self.enabled(),'execution_available':False,'writeback_allowed':False,
                'render_authorized':False,'publishing_allowed':False,'media_written':False,'photos_mutated':False,'live_provider_verified':False}

    def create(self,asset,body):
        if not self.enabled(): raise PermissionError('Approval recording disabled')
        if not isinstance(body,dict) or not isinstance(body.get('revision'),str) or not 1<=len(body['revision'])<=200: raise ValueError('Invalid revision')
        now=self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=self.snapshot(db,asset,body['revision'],now)
            intent=request_intent(current,body)
            expires=min(now+60,current['native_expires_at'])
            if not math.isfinite(now) or expires<=now: raise ValueError('Evidence expired')
            for row in db.execute("SELECT * FROM metadata_approval_records WHERE state='recorded'").fetchall():
                row=self._refresh(db,row,now)
                if row['state']=='recorded':
                    if json.loads(row['intent'])==intent: return self._view(row)
                    # Return conflict after committing any terminal reconciliation.
                    break
            else:
                key=uuid.uuid4().hex
                db.execute('INSERT INTO metadata_approval_records VALUES(?,?,?,?,?,?,NULL,NULL,?)',(key,asset,body['revision'],'recorded',now,expires,json.dumps(intent)))
                db.execute("DELETE FROM metadata_approval_records WHERE id IN (SELECT id FROM metadata_approval_records WHERE state!='recorded' ORDER BY created DESC,rowid DESC LIMIT -1 OFFSET 200)")
                return self._view(self._row(db,key))
        raise ValueError('Another approval record is active')

    def status(self,asset,revision,key=None,cancel=False):
        now=self.clock()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._row(db,key) if key is not None else db.execute('SELECT * FROM metadata_approval_records WHERE asset_id=? AND revision=? ORDER BY created DESC,rowid DESC LIMIT 1',(asset,revision)).fetchone()
            if row is None:
                if key is not None: raise ValueError('Record unavailable')
                return self._view(None)
            if (row['asset_id'],row['revision'])!=(asset,revision): raise ValueError('Record unavailable')
            if cancel and row['state']=='recorded': row=self._end(db,row,'cancelled','owner_cancelled',now)
            else: row=self._refresh(db,row,now)
            return self._view(row)


def install(app,native,require_auth,project,vocabulary_version):
    def snapshot(db,asset,revision,now):
        return compare(propose(db,asset,revision,vocabulary_version,project),latest_evidence(db,native.metadata_observations,asset,revision,now),now)
    service=ApprovalRecords(native.r,snapshot,native.metadata_observations.clock)
    def response(fn):
        try:return JSONResponse(fn(),headers=HEADERS)
        except PermissionError:raise HTTPException(403,'Approval recording disabled',headers=HEADERS)
        except (ValueError,LookupError,TypeError,KeyError):raise HTTPException(409,'Invalid, changed or inactive approval record',headers=HEADERS)
    @app.post('/api/media/assets/{asset}/metadata-approval-records')
    async def create(req:Request,asset:str):
        require_auth(req)
        if not service.enabled():raise HTTPException(403,'Approval recording disabled',headers=HEADERS)
        body=await bounded_json(req)
        return response(lambda:service.create(asset,body))
    @app.get('/api/media/assets/{asset}/metadata-approval-records')
    def latest(req:Request,asset:str,revision:str):
        require_auth(req);return response(lambda:service.status(asset,revision))
    @app.get('/api/media/assets/{asset}/metadata-approval-records/{key}')
    def status(req:Request,asset:str,key:str,revision:str):
        require_auth(req);return response(lambda:service.status(asset,revision,key))
    @app.delete('/api/media/assets/{asset}/metadata-approval-records/{key}')
    def cancel(req:Request,asset:str,key:str,revision:str):
        require_auth(req);return response(lambda:service.status(asset,revision,key,cancel=True))
