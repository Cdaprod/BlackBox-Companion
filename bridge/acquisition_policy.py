"""Revocable acquisition admission shared by existing native workers, never a queue.

Limits account for Companion-owned temporary files and admitted source bytes.
PhotoKit's private cache and physical wire traffic are not observable budgets.
"""
import json,secrets,time
from pydantic import BaseModel,ConfigDict,Field
from fastapi import HTTPException,Request
from fastapi.responses import JSONResponse

class Policy(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    enabled:bool=False
    paused:bool=False
    unmetered_only:bool=True
    max_concurrent:int=Field(default=1,ge=1,le=4)
    temporary_budget_bytes:int=Field(default=5*1024**3,ge=256*1024**2,le=20*1024**3)
    daily_source_bytes:int=Field(default=20*1024**3,ge=256*1024**2,le=100*1024**3)
    max_source_bytes:int=Field(default=256*1024**2,ge=8*1024**2,le=1024**3)
    max_source_seconds:int=Field(default=120,ge=1,le=86400)
    max_per_hour:int=Field(default=60,ge=1,le=240)

class Update(Policy):
    expected_epoch:int=Field(ge=0)
    confirmed:bool
    provenance:str=Field(min_length=1,max_length=500)

SCHEMA='''CREATE TABLE IF NOT EXISTS acquisition_policy(id INTEGER PRIMARY KEY CHECK(id=1),epoch INTEGER NOT NULL,payload TEXT NOT NULL,provenance TEXT NOT NULL,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS acquisition_authorizations(epoch INTEGER PRIMARY KEY,payload TEXT NOT NULL,provenance TEXT NOT NULL,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS acquisition_leases(id TEXT PRIMARY KEY,owner TEXT NOT NULL,asset TEXT NOT NULL,revision TEXT NOT NULL,purpose TEXT NOT NULL,epoch INTEGER NOT NULL,state TEXT NOT NULL,reserved INTEGER NOT NULL,actual INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audio_acquisitions(audio_lease TEXT PRIMARY KEY,acquisition TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS acquisition_lease_window ON acquisition_leases(created,state);
CREATE UNIQUE INDEX IF NOT EXISTS acquisition_source_active ON acquisition_leases(owner,asset,revision) WHERE state='active';'''

class AcquisitionPolicy:
    def __init__(self,native):
        self.n=native;self.r=native.r
        with self.r.db() as db:db.executescript(SCHEMA)
    def read(self,db):
        row=db.execute('SELECT epoch,payload,provenance,updated FROM acquisition_policy WHERE id=1').fetchone()
        return {'epoch':row[0],'policy':json.loads(row[1]),'provenance':row[2],'updated':row[3]} if row else {'epoch':0,'policy':Policy().model_dump(),'provenance':'not_authorized','updated':None}
    def enabled(self,db):
        p=self.read(db)['policy'];return p['enabled'] and not p['paused']
    def configure(self,b):
        if b.confirmed is not True:raise ValueError('Explicit capability authorization required')
        p=Policy.model_validate(b.model_dump(include=set(Policy.model_fields)))
        if p.max_source_bytes>p.temporary_budget_bytes or p.max_source_bytes>p.daily_source_bytes:raise ValueError('Source reservation exceeds budget')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE');old=self.read(db)
            if b.expected_epoch!=old['epoch']:raise ValueError('Policy changed; reload before editing')
            epoch=old['epoch']+1;stamp=time.time();raw=p.model_dump_json()
            db.execute('INSERT OR REPLACE INTO acquisition_policy VALUES(1,?,?,?,?)',(epoch,raw,b.provenance,stamp))
            db.execute('INSERT INTO acquisition_authorizations VALUES(?,?,?,?)',(epoch,raw,b.provenance,stamp))
            db.execute("UPDATE acquisition_leases SET state='revoked' WHERE state='active'")
            db.execute("""UPDATE audio_chunks SET state='retry_pending',lease=NULL,lease_until=0,next_attempt=?,attempts=max(0,attempts-1)
                WHERE state='claimed' AND lease IN (SELECT a.audio_lease FROM audio_acquisitions a JOIN acquisition_leases l ON l.id=a.acquisition WHERE l.state='revoked')""",(stamp+60,))
            db.execute("""UPDATE media_analysis SET state='cancelled',updated=?,error='Acquisition policy changed'
                WHERE state IN ('queued','sampling') AND key IN (SELECT j.key FROM native_jobs j JOIN acquisition_leases l ON l.id=json_extract(j.payload,'$.acquisition.id') WHERE l.state='revoked')""",(stamp,))

            # A new network capability changes only previous local-only network failures.
            # Never reset corrupt/unsupported/no-track/recognition failures.
            if p.enabled and not p.paused:
                db.execute("UPDATE audio_chunks SET state='retry_pending',attempts=0,next_attempt=0 WHERE state IN ('blocked','retry_pending') AND json_extract(payload,'$.state')='network_required'")
        previews=getattr(self.n,'browser_previews',None)
        if previews:
            with previews.lock:
                for key,session in list(previews.sessions.items()):
                    if session.acquisition:previews.remove(key)
        return self.status()
    def has_capacity(self,db,now=None):
        """Read-only shared admission check; reserve repeats it in the writer transaction."""
        now=time.time() if now is None else now
        p=self.read(db)['policy']
        if not p['enabled'] or p['paused'] or self.n.maintenance:return False
        active=db.execute("SELECT count(*),coalesce(sum(reserved),0) FROM acquisition_leases WHERE state='active' AND expires>?",(now,)).fetchone()
        if active[0]>=p['max_concurrent'] or active[1]+p['max_source_bytes']>p['temporary_budget_bytes']:return False
        # Failed or expired transfers may have consumed bytes; never treat them as free.
        used=db.execute("SELECT coalesce(sum(CASE WHEN state='unused' THEN 0 WHEN actual>0 THEN actual ELSE reserved END),0) FROM acquisition_leases WHERE created>?",(now-86400,)).fetchone()[0]
        hourly=db.execute("SELECT count(*) FROM acquisition_leases WHERE created>? AND state!='unused'",(now-3600,)).fetchone()[0]
        return used+p['max_source_bytes']<=p['daily_source_bytes'] and hourly<p['max_per_hour']
    def reserve(self,db,owner,asset,revision,purpose):
        row=self.read(db);p=row['policy'];now=time.time()
        db.execute("UPDATE acquisition_leases SET state='expired' WHERE state='active' AND expires<=?",(now,))
        if not p['enabled'] or p['paused'] or self.n.maintenance:return None
        source=db.execute("""SELECT json_extract(n.payload,'$.duration') FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 JOIN media_assets a ON a.id=n.asset_id AND a.revision=? WHERE n.agent_id=? AND n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision AND json_extract(n.payload,'$.media_type')='video'""",(revision,owner,asset)).fetchone()
        if not source or not 0<source[0]<=p['max_source_seconds']:return None
        if db.execute("SELECT 1 FROM acquisition_leases WHERE owner=? AND asset=? AND revision=? AND state='active'",(owner,asset,revision)).fetchone():return None
        if not self.has_capacity(db,now):return None
        key=secrets.token_hex(24)
        db.execute("INSERT INTO acquisition_leases(id,owner,asset,revision,purpose,epoch,state,reserved,created,expires) VALUES(?,?,?,?,?,?,'active',?,?,?)",(key,owner,asset,revision,purpose,row['epoch'],p['max_source_bytes'],now,now+180))
        return {'id':key,'epoch':row['epoch'],'max_source_bytes':p['max_source_bytes'],'unmetered_only':p['unmetered_only'],'expires_in':180,'network_allowed':True}
    def active_in(self,db,owner,key):
        p=self.read(db)
        row=db.execute("SELECT asset,revision FROM acquisition_leases WHERE id=? AND owner=? AND epoch=? AND state='active' AND expires>?",(key,owner,p['epoch'],time.time())).fetchone()
        if not row or not p['policy']['enabled'] or p['policy']['paused'] or self.n.maintenance:return False
        return bool(db.execute("SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 JOIN media_assets a ON a.id=n.asset_id AND a.revision=? WHERE n.agent_id=? AND n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision",(row[1],owner,row[0])).fetchone())
    def active(self,owner,key):
        with self.r.db() as db:return self.active_in(db,owner,key)
    def finish(self,owner,key,actual,state='completed'):
        if type(actual) is not int or actual<0 or state not in ('completed','failed','cancelled','unused','active'):raise ValueError('Invalid acquisition receipt')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT reserved,state,actual FROM acquisition_leases WHERE id=? AND owner=?',(key,owner)).fetchone()
            if not row or actual>row[0]:raise ValueError('Acquisition receipt exceeds reservation')
            if row[1]=='active':db.execute('UPDATE acquisition_leases SET actual=?,state=? WHERE id=?',(max(actual,row[2]),state,key))
        return {'recorded':True}
    def status(self):
        with self.r.db() as db:
            row=self.read(db);now=time.time()
            active=[dict(lease_id=k,purpose=p,reserved_bytes=b,expires_at=e) for k,p,b,e in db.execute("SELECT id,purpose,reserved,expires FROM acquisition_leases WHERE state='active' AND expires>? ORDER BY created LIMIT 4",(now,))]
            states=dict(db.execute('SELECT state,count(*) FROM acquisition_leases GROUP BY state'))
            used=db.execute("SELECT coalesce(sum(CASE WHEN state='unused' THEN 0 WHEN actual>0 THEN actual ELSE reserved END),0) FROM acquisition_leases WHERE created>?",(now-86400,)).fetchone()[0]
        return {**row,'active':active,'states':states,'daily_accounted_source_bytes':used,'measurement':'App-received source bytes; failed/expired attempts charged full reservation. PhotoKit private cache and wire bytes are not observable.','external_uploads_allowed':False,'original_modification_allowed':False,'publication_allowed':False}

class Receipt(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    actual_bytes:int=Field(ge=0)
    state:str='completed'

class Control(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    expected_epoch:int=Field(ge=0)
    action:str

def install(app,native,require_auth):
    broker=AcquisitionPolicy(native);native.acquisition=broker
    def response(fn):
        try:return JSONResponse(fn(),headers={'Cache-Control':'private, no-store'})
        except ValueError as e:raise HTTPException(409,str(e))
    @app.get('/api/media/acquisition/policy')
    def policy(req:Request):require_auth(req);return response(broker.status)
    @app.post('/api/media/acquisition/policy')
    def update(req:Request,b:Update):require_auth(req);return response(lambda:broker.configure(b))
    @app.get('/api/media/agent/acquisition/policy')
    @app.post('/api/media/agent/acquisition/policy')
    def agent_policy(req:Request):native.authenticate(req);return response(broker.status)
    @app.post('/api/media/agent/acquisition/control')
    def agent_control(req:Request,b:Control):
        native.authenticate(req)
        if b.action not in ('pause','resume','revoke'):raise HTTPException(422,'Invalid control')
        with native.r.db() as db:current=broker.read(db)
        p=current['policy'];p['paused']=b.action=='pause'
        if b.action=='revoke':p['enabled']=False
        if b.action=='resume' and not p['enabled']:raise HTTPException(409,'Revoked capability requires operator authorization')
        return response(lambda:broker.configure(Update(**p,expected_epoch=b.expected_epoch,confirmed=True,provenance='Native owner control: '+b.action)))
    @app.post('/api/media/agent/acquisition/{key}/active')
    def active(req:Request,key:str):return {'active':broker.active(native.authenticate(req),key)}
    @app.post('/api/media/agent/acquisition/{key}/receipt')
    def receipt(req:Request,key:str,b:Receipt):return response(lambda:broker.finish(native.authenticate(req),key,b.actual_bytes,b.state))
