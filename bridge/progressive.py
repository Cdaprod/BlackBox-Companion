"""Durable, opt-in global video indexing. Discovery never implicitly starts vision."""
import asyncio
import json
import os
import time
from typing import Literal
from fastapi import HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field

class IndexingPolicy(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:bool=False
    include_screen_media:bool=False
    mode:Literal['perception','understanding']='perception'
    # Optional explicit selection; an empty list means all authorized discovered videos.
    asset_ids:list[str]=Field(default_factory=list,max_length=1000)

class ProgressiveIndexing:
    def __init__(self,native):
        self.n=native;self.r=native.r;self.checked_at=0.;self.configuration_error=None
        with self.r.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS indexing_policy(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT);
CREATE TABLE IF NOT EXISTS indexing_progress(asset_id TEXT,revision TEXT,state TEXT,attempts INTEGER,next_attempt REAL,job_key TEXT,error TEXT,updated REAL,PRIMARY KEY(asset_id,revision));
CREATE INDEX IF NOT EXISTS indexing_pending ON indexing_progress(state,next_attempt);''')
            db.execute('CREATE TABLE IF NOT EXISTS indexing_configuration(id INTEGER PRIMARY KEY CHECK(id=1),signature TEXT)')
            db.execute('INSERT OR IGNORE INTO indexing_policy VALUES(1,?)',(IndexingPolicy().model_dump_json(),))

    def configure(self,body):
        # Every scope remains private unless separately shared. This setting confers no rights.
        for asset in body.asset_ids:self.r.get(asset)
        with self.r.db() as db:db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(body.model_dump_json(),))
        self.checked_at=0 # Policy changes must validate the new space before admitting work.
        return self.status()

    def status(self):
        with self.r.db() as db:
            policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            states=dict(db.execute('SELECT state,count(*) FROM indexing_progress p JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision GROUP BY state'))
        return {'policy':policy,'states':states,'configuration_error':self.configuration_error,'stage':'direct_visual_indexing' if policy.get('mode','perception')=='perception' else 'sampled_global_video_understanding','max_queued_jobs':2,'max_attempts':3,'pause_behavior':'stops new jobs; current jobs may finish','image_visual_indexing':'local_representation_requires_native_v4'}

    async def refresh_configuration(self):
        if time.monotonic()-self.checked_at<60:return not self.configuration_error
        self.checked_at=time.monotonic()
        try:
            profile=os.getenv('PHOTOS_VISION_PROFILE','container')
            model=os.getenv('NATIVE_OLLAMA_MODEL','qwen3.5:9b') if profile=='host' else os.getenv('OLLAMA_MODEL','qwen3-vl:2b-instruct')
            with self.r.db() as db:policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            if policy.mode=='perception':
                space=await asyncio.to_thread(self.n.perception.call,'/space')
                signature=json.dumps({'mode':policy.mode,'space':space,'version':'direct-frames-v1'},sort_keys=True)
            else:
                tags=await asyncio.to_thread(self.n.vision,profile,'/api/tags')
                digest=next(m['digest'] for m in tags['models'] if m['name']==model)
                signature=json.dumps({'mode':policy.mode,'profile':profile,'model':model,'digest':digest,'version':self.n.analysis_version},sort_keys=True)
            with self.r.db() as db:
                previous=db.execute('SELECT signature FROM indexing_configuration WHERE id=1').fetchone()
                if previous and previous[0]!=signature:
                    db.execute('UPDATE indexing_progress SET state="retry_pending",attempts=0,next_attempt=0,job_key=NULL WHERE state NOT IN ("stale","stopped")')
                db.execute('INSERT OR REPLACE INTO indexing_configuration VALUES(1,?)',(signature,))
            self.configuration_error=None
            return True
        except Exception:
            self.configuration_error='Configured local encoder unavailable; indexing will retry'
            return False

    async def step(self):
        # Progress records are independent from discovery checkpoints and immutable observations.
        with self.r.db() as db:enabled=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])['enabled']
        if enabled and not await self.refresh_configuration():return
        with self.r.db() as db:
            rows=db.execute('SELECT p.asset_id,p.revision,m.state,m.error FROM indexing_progress p JOIN media_analysis m ON m.key=p.job_key WHERE p.state="queued"').fetchall()
            for asset,revision,state,error in rows:
                if state=='completed':db.execute('UPDATE indexing_progress SET state="indexed",error=NULL,updated=? WHERE asset_id=? AND revision=?',(time.time(),asset,revision))
                elif state in ('error','cancelled'):
                    db.execute('UPDATE indexing_progress SET state=CASE WHEN ?="cancelled" THEN "stopped" WHEN attempts>=3 THEN "failed" ELSE "retry_pending" END,error=?,updated=? WHERE asset_id=? AND revision=?',(state,error,time.time(),asset,revision))
            db.execute('UPDATE indexing_progress SET state="stale" WHERE NOT EXISTS(SELECT 1 FROM media_assets a WHERE a.id=indexing_progress.asset_id AND a.revision=indexing_progress.revision)')
            policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            if not policy.enabled:return
            if db.execute('SELECT count(*) FROM media_analysis WHERE state IN ("queued","sampling","running") AND updated>?',(time.time()-900,)).fetchone()[0]>=2:return
            if not self.n.retrieval.governor.background_allowed():return
            # Page durable references. A disconnected source does not delete indexed knowledge.
            query='''SELECT DISTINCT a.id,a.revision FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
JOIN media_agents agent ON agent.id=n.agent_id AND agent.revoked=0 AND agent.last_seen>?
LEFT JOIN indexing_progress p ON p.asset_id=a.id AND p.revision=a.revision
WHERE json_type(n.payload,'$.capture_kind') IS NOT NULL
AND (p.asset_id IS NULL OR (p.state='retry_pending' AND p.attempts<3 AND p.next_attempt<=?))'''
            args=[time.time()-45,time.time()]
            if not policy.include_screen_media:query+=" AND coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording')"
            if policy.mode=='understanding':query+=" AND COALESCE(json_extract(n.payload,'$.media_type'),'video')='video'"
            if policy.asset_ids:
                query+=' AND a.id IN ('+','.join('?' for _ in policy.asset_ids)+')';args.extend(policy.asset_ids)
            row=db.execute(query+" ORDER BY CASE json_extract(n.payload,'$.capture_kind') WHEN 'camera' THEN 0 WHEN 'unknown' THEN 1 ELSE 2 END,COALESCE(p.updated,0),a.filename LIMIT 1",args).fetchone()
            if not row:return
            asset,revision=row
            db.execute('INSERT INTO indexing_progress VALUES(?,?,"starting",1,?,NULL,NULL,?) ON CONFLICT(asset_id,revision) DO UPDATE SET state="starting",attempts=attempts+1,updated=excluded.updated',(asset,revision,time.time()+60,time.time()))
        self.n.retrieval.governor.background_started()
        try:
            job=await self.n.analyze(asset,purpose='perception' if policy.mode=='perception' else 'understanding')
            state='indexed' if job['state']=='completed' else 'queued'
            with self.r.db() as db:db.execute('UPDATE indexing_progress SET state=?,job_key=?,error=NULL,updated=? WHERE asset_id=? AND revision=?',(state,job['key'],time.time(),asset,revision))
        except Exception:
            with self.r.db() as db:db.execute('UPDATE indexing_progress SET state=CASE WHEN attempts>=3 THEN "failed" ELSE "retry_pending" END,error="Source or local model unavailable",next_attempt=?,updated=? WHERE asset_id=? AND revision=?',(time.time()+60,time.time(),asset,revision))

    async def run(self):
        with self.r.db() as db:db.execute('UPDATE indexing_progress SET state="retry_pending" WHERE state="starting"')
        while True:
            try:await self.step()
            except asyncio.CancelledError:raise
            except Exception:pass # durable state is retained; status exposes pending/retry records
            await asyncio.sleep(2)

def install(app,indexer,require_auth):
    @app.post('/api/media/index/policy')
    def configure(req:Request,body:IndexingPolicy):
        require_auth(req)
        try:return indexer.configure(body)
        except ValueError as error:raise HTTPException(422,str(error))
