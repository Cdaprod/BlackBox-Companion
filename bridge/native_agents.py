"""Outbound, narrowly scoped source-side agents. No original media or frames persisted."""
import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import secrets
import time
import uuid
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator, AliasChoices
try:
    from .media_intelligence import Observation, analysis_identity
    from .retrieval import Retrieval
    from .curation import Curation
    from .progressive import ProgressiveIndexing
    from .production import Production
    from .native_metadata import install as install_native_metadata, project as project_native_metadata
    from .metadata_proposals import install as install_metadata_proposals
    from .metadata_comparison import install as install_metadata_comparison
    from .metadata_authorizations import install as install_metadata_authorizations
    from .metadata_observations import MetadataObservations, invalidate_reference, invalidate_asset, invalidate_agent, install as install_metadata_observations
    from .perception import Perception
    from .photo_thumbnails import PhotoThumbnailBroker
    from .semantic_tags import SemanticTags, VERSION as SEMANTIC_VOCABULARY_VERSION
except ImportError:
    from media_intelligence import Observation, analysis_identity
    from retrieval import Retrieval
    from curation import Curation
    from progressive import ProgressiveIndexing
    from production import Production
    from native_metadata import install as install_native_metadata, project as project_native_metadata
    from metadata_proposals import install as install_metadata_proposals
    from metadata_comparison import install as install_metadata_comparison
    from metadata_authorizations import install as install_metadata_authorizations
    from metadata_observations import MetadataObservations, invalidate_reference, invalidate_asset, invalidate_agent, install as install_metadata_observations
    from perception import Perception
    from photo_thumbnails import PhotoThumbnailBroker
    from semantic_tags import SemanticTags, VERSION as SEMANTIC_VOCABULARY_VERSION

VERSION='photos-chronological-v3'
SAMPLING={'fractions':[.14,.50,.84],'max_edge':768,'max_frames':3,'representation':'fast'}

class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False,hide_input_in_errors=True)

class Pair(Strict):
    name:str=Field(min_length=1,max_length=100)

class NativeAsset(Strict):
    local_identifier:str=Field(min_length=1,max_length=500)
    cloud_identifier:str|None=Field(default=None,max_length=1000)
    revision:str=Field(min_length=1,max_length=200)
    filename:str=Field(min_length=1,max_length=300)
    media_type:str=Field(default='video',pattern='^(video|image)$')
    capture_kind:str=Field(default='unknown',pattern='^(camera|screenshot|screen_recording|unknown)$')
    classification_evidence:dict=Field(default_factory=dict)
    duration:float=Field(ge=0,le=86400)
    width:int=Field(gt=0,le=32768)
    height:int=Field(gt=0,le=32768)

    @model_validator(mode='after')
    def valid_duration(self):
        if self.media_type=='video' and self.duration<=0:raise ValueError('Video duration must be positive')
        if self.media_type=='image' and self.duration!=0:raise ValueError('Image duration must be zero')
        return self

class Discovery(Strict):
    assets:list[NativeAsset]=Field(max_length=100)
    scan_id:str|None=Field(default=None,min_length=1,max_length=64)
    offset:int=Field(default=0,ge=0)
    scanned_count:int|None=Field(default=None,ge=0,le=100)
    total:int|None=Field(default=None,ge=0,le=10_000_000)
    complete:bool=False
    baseline_scan_id:str|None=Field(default=None,min_length=1,max_length=64)
    removed_local_identifiers:list[str]=Field(default_factory=list,max_length=100)

    @model_validator(mode='after')
    def valid_page(self):
        if self.baseline_scan_id is not None and self.scan_id is not None:raise ValueError('Delta cannot replace full scan progress')
        if self.removed_local_identifiers and (not self.baseline_scan_id or any(not x or len(x)>500 for x in self.removed_local_identifiers)):raise ValueError('Invalid delta removal')
        if self.scan_id is not None:
            if self.total is None or self.scanned_count is None:raise ValueError('Discovery progress requires total and scanned count')
            if len(self.assets)>self.scanned_count or self.offset+self.scanned_count>self.total:raise ValueError('Invalid discovery page')
            if self.complete and self.offset+self.scanned_count!=self.total:raise ValueError('Incomplete discovery snapshot')
        return self

class InspectReference(Strict):
    local_identifier:str=Field(min_length=1,max_length=500)
    revision:str=Field(min_length=1,max_length=200)

class InspectPage(Strict):
    assets:list[InspectReference]=Field(max_length=50)

class Frame(Strict):
    requested_seconds:float=Field(ge=0)
    actual_seconds:float=Field(ge=0)
    jpeg:str=Field(max_length=1_333_336)

class Frames(Strict):
    revision:str=Field(min_length=1,max_length=200)
    frames:list[Frame]=Field(min_length=1,max_length=3)
    # Only allow aggregate telemetry. Credentials/URLs cannot be persisted in reports.
    sampling_seconds:float=Field(ge=0)
    native_peak_memory_bytes:int=Field(ge=0)
    original_network_required_before:bool|None=None
    original_network_required_after:bool|None=None

class ThumbnailDelivery(Strict):
    key:str=Field(min_length=20,max_length=100)
    asset_id:str=Field(min_length=64,max_length=64,pattern=r'^[0-9a-f]{64}$')
    revision:str=Field(min_length=1,max_length=200)
    jpeg:str|None=Field(default=None,max_length=267_000)

class ThumbnailBatch(Strict):
    items:list[ThumbnailDelivery]=Field(max_length=8)

class VirtualClip(Strict):
    asset_id:str
    revision:str
    start:float=Field(ge=0)
    end:float=Field(gt=0)
    name:str=Field(min_length=1,max_length=100)

class PreviewResult(Strict):
    ready:bool

class VisionFrame(Strict):
    description:str=Field(min_length=1,max_length=800)

class VisionResult(Strict):
    description:str=Field(min_length=1,max_length=2000)
    keywords:list[str]=Field(max_length=20)
    uncertainty:str=Field(default='Not reported',max_length=600,validation_alias=AliasChoices('uncertainty','uncertainty_explanation'))
    frames:list[VisionFrame]=Field(default_factory=list,max_length=3)

class NativeAgents:
    analysis_version=VERSION
    def __init__(self,runtime):
        self.r=runtime
        self.inflight=False
        with self.r.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS media_agents(id TEXT PRIMARY KEY,name TEXT,token_hash TEXT UNIQUE,last_seen REAL,revoked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS native_assets(asset_id TEXT,agent_id TEXT,local_id TEXT,payload TEXT,PRIMARY KEY(asset_id,agent_id));
CREATE TABLE IF NOT EXISTS native_jobs(key TEXT PRIMARY KEY,agent_id TEXT,payload TEXT,lease_until REAL);
CREATE TABLE IF NOT EXISTS media_nodes(id TEXT PRIMARY KEY,asset_id TEXT,analysis_key TEXT,parent_id TEXT,level TEXT,start REAL,end REAL,payload TEXT);
CREATE TABLE IF NOT EXISTS media_embeddings(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,space TEXT,dimensions INTEGER,vector TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS virtual_clips(id TEXT PRIMARY KEY,payload TEXT);''')
            db.execute('CREATE INDEX IF NOT EXISTS native_assets_agent_local ON native_assets(agent_id,local_id)')
            db.execute('CREATE TABLE IF NOT EXISTS native_discovery(agent_id TEXT PRIMARY KEY,scan_id TEXT,processed INTEGER,total INTEGER,complete INTEGER,updated REAL)')
        self.metadata_observations=MetadataObservations(runtime)
        self.retrieval=Retrieval(runtime)
        self.curation=Curation(runtime,self)
        self.indexer=ProgressiveIndexing(self)
        self.production=Production(runtime)
        self.perception=Perception(self)
        self.thumbnails=PhotoThumbnailBroker()
        self.tags=SemanticTags(self)

    def pair(self,name):
        token=secrets.token_urlsafe(48);agent=uuid.uuid4().hex
        with self.r.db() as db:
            db.execute('INSERT INTO media_agents VALUES(?,?,?,?,0)',(agent,name,hashlib.sha256(token.encode()).hexdigest(),0))
        return {'agent_id':agent,'token':token,'scope':['photos:discover','photos:claim','photos:frames','photos:inspect-own-analysis'],'token_shown_once':True}

    def authenticate(self,req):
        token=req.headers.get('authorization','').removeprefix('Bearer ')
        digest=hashlib.sha256(token.encode()).hexdigest()
        with self.r.db() as db:
            row=db.execute('SELECT id FROM media_agents WHERE token_hash=? AND revoked=0',(digest,)).fetchone()
            if not row:raise HTTPException(401,'Native agent authentication required')
            db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),row[0]))
        return row[0]

    def discover(self,agent,body):
        result=[]
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS native_metadata_pending(asset_id TEXT PRIMARY KEY)')
            if body.baseline_scan_id:
                baseline=db.execute('SELECT scan_id,complete FROM native_discovery WHERE agent_id=?',(agent,)).fetchone()
                if not baseline or baseline[0]!=body.baseline_scan_id or not baseline[1]:raise ValueError('Discovery baseline unavailable; recovery snapshot required')
                # Detach only this agent's removed source references. Keep catalog,
                # evidence, recipes and rights history; never delete Photos content.
                for local in body.removed_local_identifiers:
                    db.execute("""UPDATE media_analysis SET state='cancelled',error='Photos source no longer available',updated=?
                        WHERE state IN ('queued','sampling','running') AND key IN
                        (SELECT key FROM native_jobs WHERE agent_id=? AND json_extract(payload,'$.local_identifier')=?)""",(time.time(),agent,local))
                    invalidate_reference(db,agent,local)
                    db.execute('DELETE FROM native_assets WHERE agent_id=? AND local_id=?',(agent,local))
            if body.scan_id:
                prior=db.execute('SELECT scan_id,processed FROM native_discovery WHERE agent_id=?',(agent,)).fetchone()
                expected=prior[1] if prior and prior[0]==body.scan_id else 0
                if body.offset>expected or (body.offset!=0 and (not prior or prior[0]!=body.scan_id)):raise ValueError('Discovery page is out of sequence; restart snapshot')
            for a in body.assets:
                # Identity scoped to this Companion installation, not a globally exposed identifier.
                identity=('cloud:'+a.cloud_identifier) if a.cloud_identifier else ('node:'+agent+':'+a.local_identifier)
                asset_id=hashlib.sha256(('apple_photos:'+identity).encode()).hexdigest()
                source='apple_photos';locator=identity
                old=db.execute('SELECT revision,filename FROM media_assets WHERE id=?',(asset_id,)).fetchone()
                if old and old[0]!=a.revision:invalidate_asset(db,asset_id,a.revision)
                previous=db.execute('SELECT local_id FROM native_assets WHERE asset_id=? AND agent_id=?',(asset_id,agent)).fetchone()
                if previous and previous[0]!=a.local_identifier:invalidate_reference(db,agent,previous[0])
                invalidate_reference(db,agent,a.local_identifier,a.revision)
                # Cloud identity can become available or change for an existing local ID.
                # Keep historical catalog assets, but detach superseded local references.
                db.execute("UPDATE native_metadata_observations SET state='source_changed',result=NULL WHERE agent=? AND local_id=? AND asset_id!=? AND state IN ('queued','claimed','completed')",(agent,a.local_identifier,asset_id))
                db.execute("""UPDATE media_analysis SET state='cancelled',error='Photos local reference reassigned',updated=?
                    WHERE state IN ('queued','sampling','running') AND asset_id IN
                    (SELECT asset_id FROM native_assets WHERE agent_id=? AND local_id=? AND asset_id!=?)
                    AND key IN (SELECT key FROM native_jobs WHERE agent_id=? AND json_extract(payload,'$.local_identifier')=?)""",
                    (time.time(),agent,a.local_identifier,asset_id,agent,a.local_identifier))
                db.execute('DELETE FROM native_assets WHERE agent_id=? AND local_id=? AND asset_id!=?',(agent,a.local_identifier,asset_id))
                if not old or tuple(old)!=(a.revision,a.filename):db.execute('INSERT OR IGNORE INTO native_metadata_pending VALUES(?)',(asset_id,))
                db.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?) ON CONFLICT(source,locator) DO UPDATE SET revision=excluded.revision,filename=excluded.filename WHERE media_assets.revision!=excluded.revision OR media_assets.filename!=excluded.filename',
                    (asset_id,source,locator,a.filename,a.revision,None))
                db.execute('INSERT INTO native_assets VALUES(?,?,?,?) ON CONFLICT(asset_id,agent_id) DO UPDATE SET local_id=excluded.local_id,payload=excluded.payload WHERE native_assets.local_id!=excluded.local_id OR native_assets.payload!=excluded.payload',(asset_id,agent,a.local_identifier,a.model_dump_json()))
                result.append({'asset_id':asset_id,'local_identifier':a.local_identifier,'revision':a.revision})
            if body.scan_id:
                processed=max(expected,body.offset+body.scanned_count)
                db.execute('INSERT OR REPLACE INTO native_discovery VALUES(?,?,?,?,?,?)',(agent,body.scan_id,processed,body.total,int(body.complete or processed==body.total),time.time()))
        with self.r.db() as db:pending=[r[0] for r in db.execute('SELECT asset_id FROM native_metadata_pending LIMIT 100')]
        for asset_id in pending:
            self.retrieval.upsert_metadata(self.r.get(asset_id))
            with self.r.db() as db:db.execute('DELETE FROM native_metadata_pending WHERE asset_id=?',(asset_id,))
        return {'assets':result,'coverage':'authorized Photos changes' if body.baseline_scan_id else 'authorized Photos metadata snapshot' if body.scan_id else 'legacy recent-video discovery','next_offset':body.offset+(body.scanned_count or len(body.assets))}

    def inspect_page(self,agent,body):
        """Read only this agent's own current-revision sampling results; never operator context."""
        results=[]
        with self.r.db() as db:
            for ref in body.assets:
                item={'local_identifier':ref.local_identifier,'revision':ref.revision,
                      'perception_state':'not requested','understanding_state':'not requested'}
                source=db.execute("""SELECT n.asset_id FROM native_assets n
                    JOIN media_assets a ON a.id=n.asset_id AND a.source='apple_photos'
                    WHERE n.agent_id=? AND n.local_id=? AND a.revision=?
                    AND json_extract(n.payload,'$.revision')=? LIMIT 1""",
                    (agent,ref.local_identifier,ref.revision,ref.revision)).fetchone()
                if source:
                    item['asset_id']=source[0]
                    metadata=db.execute('SELECT payload FROM native_assets WHERE asset_id=? AND agent_id=?',(source[0],agent)).fetchone()
                    metadata=json.loads(metadata[0])
                    policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
                    deferred=metadata.get('capture_kind') in ('screenshot','screen_recording') and not policy.get('include_screen_media',False)
                    explicit=policy.get('asset_ids',[])
                    image=metadata.get('media_type')=='image'
                    outside=bool(explicit and source[0] not in explicit)
                    image_deferred=image and (policy.get('mode')=='understanding' or not (policy.get('include_images',False) or source[0] in explicit))
                    item['perception_state']='deferred screen media' if deferred else 'paused' if not policy.get('enabled') else 'outside selected scope' if outside else 'still image deferred' if image_deferred else 'eligible'
                    item['understanding_state']='deferred screen media' if deferred else 'paused' if not policy.get('enabled') else 'outside selected scope' if outside else 'deep reasoning off' if policy.get('mode','perception')=='perception' and not policy.get('semantic_enrichment',False) else 'awaiting production opportunity'
                    if image:item['understanding_state']='visual indexing only' if not image_deferred else 'still image deferred'
                    for purpose,field in [('perception','perception_state'),('understanding','understanding_state')]:
                        row=db.execute("""SELECT m.state,m.error FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                            WHERE j.agent_id=? AND m.asset_id=? AND m.revision=?
                            AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0 AND json_extract(j.payload,'$.local_identifier')=?
                            AND coalesce(json_extract(j.payload,'$.purpose'),'understanding')=?
                            ORDER BY m.updated DESC LIMIT 1""",
                            (agent,source[0],ref.revision,ref.local_identifier,purpose)).fetchone()
                        if row:item[field]='processing' if row[0] in ('sampling','running') else ('unavailable' if 'Photos sampling unavailable' in (row[1] or '') else 'failed') if row[0]=='error' else row[0]
                    completed=db.execute("""SELECT m.result FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                        WHERE j.agent_id=? AND m.asset_id=? AND m.revision=? AND m.state='completed'
                        AND json_extract(j.payload,'$.local_identifier')=?
                        AND coalesce(json_extract(j.payload,'$.purpose'),'understanding')='understanding'
                        ORDER BY m.updated DESC LIMIT 1""",
                        (agent,source[0],ref.revision,ref.local_identifier)).fetchone()
                    if completed and completed[0]:
                        report=json.loads(completed[0])
                        description=next((o.get('value') for o in report.get('observations',[])
                            if o.get('level')=='L0' and o.get('predicate')=='sampled_video_description'
                            and o.get('epistemic_state')=='inferred' and o.get('content_revision')==ref.revision),None)
                        if isinstance(description,str):
                            item['description']=description[:2000]
                            item['keywords']=[k[:100] for k in report.get('keywords',[])[:20] if isinstance(k,str)]
                    # Recover already-persisted current-revision L0 evidence if the
                    # original job result is unavailable. Do not invoke inference,
                    # broaden the agent's scope, or surface operator-authored context.
                    if not item.get('description'):
                        persisted=db.execute('''SELECT r.payload FROM retrieval_records r
                            JOIN native_jobs j ON j.key=json_extract(r.payload,'$.analysis_key')
                            WHERE r.asset_id=? AND r.revision=? AND r.level='L0'
                              AND json_extract(r.payload,'$.epistemic_state')='inferred'
                              AND json_extract(r.payload,'$.coverage') NOT IN ('metadata_only','source_metadata')
                              AND json_extract(r.payload,'$.content_revision')=?
                              AND j.agent_id=?
                              AND json_extract(j.payload,'$.local_identifier')=?
                            ORDER BY r.rowid DESC LIMIT 1''',
                            (source[0],ref.revision,ref.revision,agent,ref.local_identifier)).fetchone()
                        if persisted:
                            observation=json.loads(persisted[0])
                            description=observation.get('value')
                            if isinstance(description,str) and description.strip():
                                item['description']=description[:2000]
                                item['semantic_source']='persisted_current_revision_observation'
                    if not item.get('description'):
                        tags=db.execute("SELECT r.payload FROM retrieval_records r JOIN native_jobs j ON j.key=substr(r.id,10,64) WHERE r.asset_id=? AND r.revision=? AND r.id LIKE 'concepts:%' AND j.agent_id=? ORDER BY r.rowid DESC LIMIT 3",(source[0],ref.revision,agent)).fetchall()
                        candidates=[]
                        for tag in tags:
                            for entry in json.loads(tag[0]).get('candidates',[])[:3]:
                                if entry['label'] not in candidates:candidates.append(entry['label'])
                        if candidates:
                            item['description']='Candidate visual concepts (unverified): '+', '.join(candidates[:6])
                            item['keywords']=candidates[:6];item['semantic_source']='zero_shot_candidate_tags'
                        elif tags:
                            item['description']='Visual evidence indexed; concept classification inconclusive'
                            item['keywords']=[];item['semantic_source']='zero_shot_abstention'
                results.append(item)
        return {'assets':results,'coverage':'current revision; own-agent sampled analysis only'}

    def discovery_status(self,agent):
        with self.r.db() as db:
            row=db.execute('SELECT scan_id,processed,total,complete FROM native_discovery WHERE agent_id=?',(agent,)).fetchone()
        return {**(dict(row) if row else {}),'eligible_asset_count':self.indexer.status()['eligible_asset_count']}

    def vision(self,profile,endpoint,body=None):
        if profile=='container':return self.r.ollama(endpoint,body)
        if profile!='host':raise ValueError('Unsupported local inference profile')
        from urllib.request import Request, urlopen
        url=os.getenv('NATIVE_OLLAMA_URL','http://host.docker.internal:11434').rstrip('/')+endpoint
        request=Request(url,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        with urlopen(request,timeout=300) as response:raw=response.read(2_000_001)
        if len(raw)>2_000_000:raise ValueError('Inference response exceeded policy limit')
        return json.loads(raw)

    async def analyze(self,asset_id,profile='default',purpose='understanding',quality_start=0,quality_end=None,preview_refresh=False,browser_only=False):
        if profile=='default':profile=os.getenv('PHOTOS_VISION_PROFILE','container')
        if profile not in ('container','host'):raise ValueError('Unknown local inference profile')
        a=self.r.get(asset_id)
        with self.r.db() as db:
            node=db.execute("SELECT n.agent_id,n.local_id,n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=? AND a.revoked=0 ORDER BY a.last_seen DESC LIMIT 1",(asset_id,a['revision'])).fetchone()
        if not node:raise ValueError('No authorized Photos agent')
        if json.loads(node[2]).get('media_type','video')!='video' and purpose!='perception':raise ValueError('Image discovered; visual image analysis is not yet supported')
        model=os.getenv('NATIVE_OLLAMA_MODEL','qwen3.5:9b') if profile=='host' else os.getenv('OLLAMA_MODEL','qwen3-vl:2b-instruct')
        if 'cloud' in model.lower():raise ValueError('Local models only')
        if browser_only:
            model='transient-browser-frames';digest=hashlib.sha256(b'browser-frames-v1').hexdigest()
        elif purpose=='quality':
            from_version=self.perception.quality.version;model='deterministic-preview-signals';digest=hashlib.sha256(from_version.encode()).hexdigest()
        elif purpose=='perception':
            space=await asyncio.to_thread(self.perception.call,'/space')
            model=space['model'];digest=hashlib.sha256(json.dumps(space,sort_keys=True).encode()).hexdigest()
        else:
            tags=await asyncio.to_thread(self.vision,profile,'/api/tags')
            digest=next((m['digest'] for m in tags['models'] if m['name']==model),None)
            if not digest:raise ValueError('Configured local model unavailable')
        sampling={**SAMPLING,'fractions':[0],'max_frames':1,'network_access':False} if json.loads(node[2]).get('media_type')=='image' else SAMPLING
        if purpose=='quality':
            duration=json.loads(node[2])['duration']
            end=min(duration,quality_start+20) if quality_end is None else quality_end
            if not math.isfinite(quality_start) or not math.isfinite(end) or quality_start<0 or end<=quality_start or end>duration or end-quality_start>20:raise ValueError('Quality windows must be within source duration and at most 20 seconds')
            sampling={**SAMPLING,'fractions':[(quality_start+(end-quality_start)*f)/duration for f in SAMPLING['fractions']],'window_start':quality_start,'window_end':end}
        if browser_only:sampling={**sampling,'browser_only':True}
        if preview_refresh or browser_only:sampling={**sampling,'browser_preview_epoch':int(time.time()/120)}
        key=analysis_identity(asset_id,a['revision'],'fast',a['revision'],digest,self.perception.quality.version if purpose=='quality' else 'direct-frames-v1' if purpose=='perception' else VERSION,sampling)
        payload={'asset_id':asset_id,'revision':a['revision'],'local_identifier':node[1],'duration':json.loads(node[2])['duration'],'sampling':sampling,'model':model,'digest':digest,'profile':profile,'purpose':purpose}
        if purpose=='perception' and not browser_only:payload['space']=space
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT state,updated FROM media_analysis WHERE key=?',(key,)).fetchone()
            if browser_only and old and old[0]=='completed' and not self.perception.previews.get(asset_id,a['revision'],0,86400):old=None
            if old and (old[0]=='completed' or old[0] in ('queued','sampling','running') and time.time()-old[1]<900):
                self.r.metrics['cache_hits' if old[0]=='completed' else 'duplicates_prevented']+=1
                return self.r.job(key)
            if browser_only:
                active=db.execute('SELECT count(*) FROM media_analysis WHERE state IN ("queued","sampling","running") AND updated>?',(time.time()-900,)).fetchone()[0]
                recent=db.execute("SELECT count(*) FROM native_jobs j JOIN media_analysis m ON m.key=j.key WHERE json_extract(j.payload,'$.sampling.browser_only')=1 AND m.updated>?",(time.time()-60,)).fetchone()[0]
                if active>=3 or recent>=8:raise ValueError('Preview admission busy; retry later')
                expired=[r[0] for r in db.execute("SELECT j.key FROM native_jobs j JOIN media_analysis m ON m.key=j.key WHERE json_extract(j.payload,'$.sampling.browser_only')=1 AND m.state IN ('completed','error','cancelled') AND m.updated<? LIMIT 100",(time.time()-900,))]
                for expired_key in expired:
                    db.execute('DELETE FROM native_jobs WHERE key=?',(expired_key,));db.execute('DELETE FROM media_analysis WHERE key=?',(expired_key,))
            if db.execute('SELECT count(*) FROM media_analysis WHERE state IN ("queued","sampling","running") AND updated>?',(time.time()-900,)).fetchone()[0]>=100:raise ValueError('Analysis queue full')
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET state="queued",updated=excluded.updated,error=NULL',(key,asset_id,a['revision'],'queued',time.time(),None,None))
            db.execute('INSERT OR REPLACE INTO native_jobs VALUES(?,?,?,0)',(key,node[0],json.dumps(payload)))
        return self.r.job(key)

    def claim(self,agent):
        preview=self.perception.quality.claim_preview(agent)
        if preview:return {'job':preview}
        if self.inflight:return {"job":None}
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # One transient batch across all agents. An offline node cannot fill RAM with queued JPEGs.
            active=db.execute('SELECT count(*) FROM native_jobs j JOIN media_analysis a ON a.key=j.key WHERE (a.state="sampling" AND j.lease_until>?) OR (a.state="running" AND a.updated>?)',(time.time(),time.time()-900)).fetchone()[0]
            if active:return {'job':None}
            row=db.execute('SELECT j.key,j.payload FROM native_jobs j JOIN media_analysis a ON a.key=j.key WHERE j.agent_id=? AND (a.state="queued" OR a.state="sampling" AND j.lease_until<?) ORDER BY a.updated LIMIT 1',(agent,time.time())).fetchone()
            if not row:return {'job':None}
            db.execute('UPDATE media_analysis SET state="sampling",updated=? WHERE key=?',(time.time(),row[0]))
            db.execute('UPDATE native_jobs SET lease_until=? WHERE key=?',(time.time()+180,row[0]))
        return {'job':{'key':row[0],**json.loads(row[1]),'deadline_seconds':180}}

    def accept(self,agent,key,body):
        # Validate bounded JPEGs before claiming inference; no frame bytes reach SQLite/logs.
        with self.r.db() as db:
            row=db.execute('SELECT j.payload,a.state,j.lease_until FROM native_jobs j JOIN media_analysis a ON a.key=j.key WHERE j.key=? AND j.agent_id=?',(key,agent)).fetchone()
        if not row or row[1]!='sampling' or row[2]<time.time():raise ValueError('Job is not actively leased')
        p=json.loads(row[0]);a=self.r.get(p['asset_id'])
        if body.revision!=p['revision'] or a['revision']!=p['revision']:raise ValueError('Photos asset revision changed')
        if len(body.frames)!=len(p['sampling']['fractions']):raise ValueError('Complete chronological frame batch required')
        previous=-1
        for f,fraction in zip(body.frames,p['sampling']['fractions']):
            if f.actual_seconds<previous or f.actual_seconds>p['duration']+.2 or abs(f.requested_seconds-p['duration']*fraction)>.1 or abs(f.actual_seconds-f.requested_seconds)>1:
                raise ValueError('Invalid chronological coverage')
            previous=f.actual_seconds
            raw=base64.b64decode(f.jpeg,validate=True)
            if len(raw)>1_000_000 or not raw.startswith(b'\xff\xd8') or not raw.endswith(b'\xff\xd9'):raise ValueError('Invalid bounded JPEG')
            # Decode header without persisting pixels, reject decompression bombs.
            from PIL import Image
            import io
            with Image.open(io.BytesIO(raw)) as image:
                if image.format!='JPEG' or max(image.size)>768:raise ValueError('Frame exceeds resolution policy')
                image.verify()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            changed=db.execute('UPDATE media_analysis SET state="running",updated=? WHERE key=? AND state="sampling"',(time.time(),key)).rowcount
            if changed!=1:raise ValueError('Frame batch already accepted')
        self.inflight=True
        task=asyncio.create_task(self.infer(key,p,body))
        self.r.tasks.add(task);task.add_done_callback(self.r.tasks.discard)
        return {'key':key,'state':'running'}

    async def infer(self,key,p,body):
        started=time.monotonic()
        try:
            async with self.r.worker:
                if p['sampling'].get('browser_only'):
                    with self.r.db() as db:
                        valid=db.execute('SELECT 1 FROM media_analysis m JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision JOIN native_jobs j ON j.key=m.key JOIN media_agents agent ON agent.id=j.agent_id AND agent.revoked=0 WHERE m.key=? AND m.state="running"',(key,)).fetchone()
                        if not valid:raise ValueError('Preview authorization changed')
                        self.perception.previews.put(p['asset_id'],p['revision'],body.frames)
                        db.execute('UPDATE media_analysis SET state="completed",result=?,updated=? WHERE key=?',(json.dumps({'purpose':'browser_preview','persistent_media_bytes':0,'qwen_invoked':False}),time.time(),key))
                    return
                if p.get('purpose')=='quality':
                    await asyncio.to_thread(self.perception.quality.complete,key,p,body)
                    return
                if p.get('purpose')=='perception':
                    await self.perception.encode(key,p,body)
                    return
                stamps=[f.actual_seconds for f in body.frames]
                schema=VisionResult.model_json_schema()
                schema['properties']['frames']['minItems']=len(body.frames)
                schema['properties']['frames']['maxItems']=len(body.frames)
                template={'description':'Concise overall description','frames':[{'description':'Visible content at this timestamp'} for _ in body.frames],'keywords':['relevant term'],'uncertainty':'Unverified details'}
                prompt=f'These frames are chronological at seconds {stamps}. Describe visible subjects, setting and actions only. Do not claim identity, exact location, releases or unseen events. Keep the overall description under 45 words and each frame description under 18 words. Give at most 10 relevant keywords and a brief written uncertainty explanation, never a numeric confidence score. Return only a JSON object with exactly these keys and types: {json.dumps(template)}. The frames array must contain exactly {len(body.frames)} entries in chronological image order. Use uncertainty, not uncertainty_explanation.'
                for attempt in range(2):
                    try:
                        response=await asyncio.to_thread(self.vision,p.get('profile','container'),'/api/chat',{'model':p['model'],'think':False,'stream':False,'format':schema if attempt==0 else 'json','messages':[{'role':'user','images':[f.jpeg for f in body.frames],'content':prompt}],'options':{'temperature':0,'num_predict':700,'num_ctx':4096}})
                        value=VisionResult.model_validate_json(response['message']['content']).model_dump()
                        if value['frames'] and len(value['frames'])!=len(body.frames):raise ValueError('Ambiguous partial frame observations')
                        break
                    except (ValueError,KeyError,TypeError) as error:
                        if attempt:raise
                        with self.r.db() as db:db.execute('UPDATE media_analysis SET updated=?,error="Retrying structured response" WHERE key=?',(time.time(),key))
                evidence=['sha256:'+hashlib.sha256(base64.b64decode(f.jpeg)).hexdigest() for f in body.frames]
                semantic=[Observation(asset_id=p['asset_id'],content_revision=p['revision'],analysis_key=key,representation='fast',representation_revision=p['revision'],level='L0',start_seconds=stamps[0],end_seconds=stamps[-1],predicate='sampled_video_description',value=value['description'],epistemic_state='inferred',evidence_ids=evidence,coverage='sampled_frames',producer=p['model']+':'+p['digest'])]
                for i,(f,frame_value) in enumerate(zip(body.frames,value['frames'])):
                    semantic.append(Observation(asset_id=p['asset_id'],content_revision=p['revision'],analysis_key=key,representation='fast',representation_revision=p['revision'],level='L3',start_seconds=f.actual_seconds,end_seconds=f.actual_seconds,predicate='visible_frame_description',value=frame_value['description'],epistemic_state='inferred',evidence_ids=[evidence[i]],coverage='sampled_frames',producer=p['model']+':'+p['digest']))
                report={'asset_id':p['asset_id'],'revision':p['revision'],'representation':'fast','model':p['model'],'model_digest':p['digest'],'inference_profile':p.get('profile','container'),'sampling':SAMPLING,'observations':[o.model_dump() for o in semantic],'frame_observation_count':len(value['frames']),'keywords':value.get('keywords',[]),'uncertainty':value.get('uncertainty','Not reported'),'metrics':{'inference_seconds':time.monotonic()-started,'sampling_seconds':body.sampling_seconds,'native_peak_memory_bytes':body.native_peak_memory_bytes,'jpeg_bytes':sum(len(base64.b64decode(f.jpeg)) for f in body.frames),'persistent_media_bytes':0,'source_bytes_transferred':None,'provider_cache_writes':None},'original_network_required_before':body.original_network_required_before,'original_network_required_after':body.original_network_required_after,'limitations':['Sparse frame coverage; L1 scene and L2 action boundaries are not established.','Apple provider caching and original materialization are unverified.','Model output requires semantic accuracy review.']}
                with self.r.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    state=db.execute('SELECT state FROM media_analysis WHERE key=?',(key,)).fetchone()[0]
                    current=db.execute('SELECT revision FROM media_assets WHERE id=?',(p['asset_id'],)).fetchone()[0]
                    authorized=db.execute('SELECT 1 FROM native_jobs j JOIN media_agents a ON a.id=j.agent_id WHERE j.key=? AND a.revoked=0',(key,)).fetchone()
                    if state!='running' or current!=p['revision'] or not authorized:raise ValueError('Analysis cancelled, agent revoked or revision changed')
                    root=key+':L0'
                    for i,o in enumerate(semantic):
                        encoded=o.model_dump_json();oid=hashlib.sha256(encoded.encode()).hexdigest()
                        db.execute('INSERT OR IGNORE INTO semantic_observations VALUES(?,?,?,?,?,?)',(oid,o.asset_id,key,o.start_seconds,o.end_seconds,encoded))
                        node=root if i==0 else key+':L3:'+str(i)
                        db.execute('INSERT OR REPLACE INTO media_nodes VALUES(?,?,?,?,?,?,?,?)',(node,o.asset_id,key,None if i==0 else root,o.level,o.start_seconds,o.end_seconds,encoded))
                    db.execute('UPDATE media_analysis SET state="completed",result=?,error=NULL,updated=? WHERE key=?',(json.dumps(report),time.time(),key))
                try:
                    report['retrieval']=await asyncio.to_thread(self.index,report,key)
                except Exception:
                    report['retrieval']={'state':'unavailable','reason':'Text embedding model or index unavailable; observations preserved'}
                with self.r.db() as db:db.execute('UPDATE media_analysis SET result=? WHERE key=? AND state="completed"',(json.dumps(report),key))
                self.r.record_representation(p['asset_id'],'fast' ,p['revision'],'verified',['frame_sampling'],{'frame_count':3,'timestamps':stamps,'original_network_required_after':body.original_network_required_after})
        except asyncio.CancelledError:
            self.fail(key,'interrupted','Worker stopped; request analysis again');raise
        except Exception:
            logging.getLogger(__name__).exception('Native analysis failed: key=%s',key)
            self.fail(key,'error','Local inference failed validation or source revision changed; previous observations preserved')
        finally:
            # Drop transient frame payloads; never include them in results or diagnostics.
            body.frames.clear()
            self.inflight=False

    def fail(self,key,state,message):
        with self.r.db() as db:db.execute('UPDATE media_analysis SET state=?,error=?,updated=? WHERE key=? AND state IN ("queued","sampling","running")',(state,message,time.time(),key))

    def embed_service(self,endpoint,body=None,interactive=False):
        url=os.getenv('OLLAMA_QUERY_URL',os.getenv('OLLAMA_URL','http://ollama:11434'))
        from urllib.request import Request,urlopen
        request=Request(url.rstrip('/')+endpoint,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        with urlopen(request,timeout=(.05 if endpoint=='/api/tags' else .12) if interactive else 5) as response:raw=response.read(2_000_001)
        if len(raw)>2_000_000:raise ValueError('Embedding response exceeds limit')
        return json.loads(raw)

    def embedding_space(self,interactive=False):
        model=os.getenv('OLLAMA_EMBED_MODEL','all-minilm:22m')
        tags=self.embed_service('/api/tags',interactive=interactive)
        digest=next((m['digest'] for m in tags['models'] if m['name']==model),None)
        if not digest or 'cloud' in model.lower():raise ValueError('Local text embedding model unavailable')
        return model,digest

    @staticmethod
    def normalized(vector):
        if not vector or len(vector)>4096 or any(not isinstance(v,(int,float)) or not math.isfinite(v) for v in vector):raise ValueError('Invalid embedding')
        norm=math.sqrt(sum(v*v for v in vector))
        if norm<=0:raise ValueError('Zero embedding')
        return [v/norm for v in vector]

    def index(self,report,key):
        observations=report['observations']
        self.retrieval.upsert_observations(report,key)
        model,digest=self.embedding_space()
        response=self.r.ollama('/api/embed',{'model':model,'input':[o['value'] for o in observations],'truncate':False,'keep_alive':-1,'options':{'num_thread':self.retrieval.governor.policy.query_threads}})
        vectors=response['embeddings']
        if len(vectors)!=len(observations):raise ValueError('Incomplete embedding result')
        normalized=[self.normalized(v) for v in vectors]
        dimensions=len(normalized[0])
        if any(len(v)!=dimensions for v in normalized):raise ValueError('Incompatible embedding dimensions')
        space=json.dumps({'model':model,'digest':digest,'modality':'text','dimensions':dimensions,'normalization':'l2','version':1},sort_keys=True)
        provider=self.r.get(report['asset_id'])['source']
        self.retrieval.upsert_many(space,[{'id':key+':'+str(i),'asset_id':report['asset_id'],'revision':report['revision'],'level':o['level'],'provider':provider,'payload':o,'vector':v} for i,(o,v) in enumerate(zip(observations,normalized))])
        return {'state':'indexed','space':json.loads(space),'observations':len(observations)}

    def search(self,query,limit=20,level=None,provider=None,asset_id=None,audience="operator",_enqueued_at=None,orientation=None):
        with self.retrieval.governor.interactive():
            queue_ms=(time.perf_counter()-_enqueued_at)*1000 if _enqueued_at is not None else 0
            result=self._search(query,limit,level,provider,asset_id,audience,orientation)
            result['metrics']['application_queue_ms']=queue_ms
            return result

    def _search(self,query,limit=20,level=None,provider=None,asset_id=None,audience="operator",orientation=None):
        if orientation not in (None,"landscape","portrait","square"):raise ValueError("Invalid orientation")
        if not query.strip() or len(query)>1000:raise ValueError('Search requires 1–1000 characters')
        started=time.perf_counter();cache_hit=False;embedding_ms=None;encoding_ms=0.;lookup_ms=None;space='';vector=[]
        try:
            model,digest=self.embedding_space(interactive=True)
            lookup_ms=(time.perf_counter()-started)*1000
            def embed(text):
                nonlocal encoding_ms
                began=time.perf_counter()
                value=self.normalized(self.embed_service('/api/embed',{'model':model,'input':text,'truncate':False,'keep_alive':-1,'options':{'num_thread':self.retrieval.governor.policy.query_threads}},interactive=True)['embeddings'][0])
                encoding_ms=(time.perf_counter()-began)*1000
                return value
            vector,cache_hit=self.retrieval.query_vector(model+':'+digest,query,embed)
            embedding_ms=(time.perf_counter()-started)*1000
            space=json.dumps({'model':model,'digest':digest,'modality':'text','dimensions':len(vector),'normalization':'l2','version':1},sort_keys=True)
        except Exception:pass # Lexical retrieval remains available if the local embedding service is down.
        filters={k:v for k,v in {'level':level,'provider':provider,'asset_id':asset_id,'orientation':orientation}.items() if v}
        reply=self.retrieval.search(space,vector,query,max(1,min(limit,50)),filters,audience)
        return {'query':query,'space':json.loads(space) if space else None,**reply,'metrics':{'query_cache_hit':cache_hit,'embedding_ms':encoding_ms if space else None,'query_stage_ms':embedding_ms,'model_lookup_ms':lookup_ms,'total_ms':(time.perf_counter()-started)*1000}}

    def index_status(self):
        with self.r.db() as db:
            discovered=db.execute('SELECT count(*) FROM media_assets').fetchone()[0]
            analyzed=db.execute("SELECT count(DISTINCT m.asset_id) FROM media_analysis m JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision WHERE m.state='completed' AND coalesce(json_extract(m.result,'$.purpose'),'')NOT IN ('direct_perception','quality')").fetchone()[0]
            pending=db.execute('SELECT count(*) FROM retrieval_records WHERE vector IS NOT NULL AND synced=0').fetchone()[0]
            vectors=db.execute('SELECT count(*) FROM retrieval_records WHERE vector IS NOT NULL').fetchone()[0]
            states=dict(db.execute('SELECT state,count(*) FROM media_analysis GROUP BY state').fetchall())
            scans=[dict(row) for row in db.execute('SELECT agent_id,processed,total,complete,updated FROM native_discovery')]
            metadata_indexed=db.execute("SELECT count(*) FROM retrieval_records WHERE id LIKE 'asset:%'").fetchone()[0]
            perceived=db.execute("SELECT count(DISTINCT r.asset_id) FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision WHERE CASE WHEN json_valid(r.space) THEN json_extract(r.space,'$.modality') END='shared_text_visual'").fetchone()[0]
            concept_assets=db.execute("SELECT count(DISTINCT r.asset_id) FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision WHERE r.id LIKE 'concepts:%' AND json_array_length(r.payload,'$.candidates')>0").fetchone()[0]
            images=db.execute("SELECT count(DISTINCT asset_id) FROM native_assets WHERE json_extract(payload,'$.media_type')='image'").fetchone()[0]
        return {'discovered_assets':discovered,'analyzed_assets':analyzed,'vectors':vectors,'pending_vectors':pending,'jobs':states,'backend':type(self.retrieval.backend).__name__,'photos_discovery_scope':'authorized library snapshots in 100-reference pages' if scans else 'legacy 100 recent videos; native upgrade required','discovery':scans,'capabilities':{'metadata_indexed':metadata_indexed,'semantically_indexed':analyzed,'perceptually_indexed':perceived,'temporally_indexed':0,'production_analyzed':0},'concept_tagged_assets':concept_assets,'discovered_images':images,'progressive':self.indexer.status(),'image_analysis':'not_implemented','levels':{'L0':'sampled','L1':'not_implemented','L2':'not_implemented','L3':'sampled'},'visual_embeddings':'not_implemented','resource_budget':self.retrieval.governor.status()}

    async def reconcile_index(self):
        last_warm=0
        while True:
            try:
                await asyncio.to_thread(self.retrieval.reconcile)
                if time.monotonic()-last_warm>30:
                    model,_=await asyncio.to_thread(self.embedding_space)
                    await asyncio.to_thread(self.embed_service,'/api/embed',{'model':model,'input':'index warmup','keep_alive':-1,'options':{'num_thread':self.retrieval.governor.policy.query_threads}})
                    last_warm=time.monotonic()
            except Exception:logging.getLogger(__name__).warning('Vector index reconciliation pending')
            await asyncio.sleep(2)

    def clip(self,b):
        a=self.r.get(b.asset_id)
        with self.r.db() as db:row=db.execute('SELECT payload FROM native_assets WHERE asset_id=? LIMIT 1',(b.asset_id,)).fetchone()
        if a['revision']!=b.revision or not row or b.end<=b.start or b.end>json.loads(row[0])['duration']:raise ValueError('Invalid virtual clip interval or revision')
        payload=b.model_dump();key=hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()
        with self.r.db() as db:db.execute('INSERT OR IGNORE INTO virtual_clips VALUES(?,?)',(key,json.dumps(payload)))
        return {'clip_id':key,**payload,'media_written':False,'production_approved':False,'privacy':self.retrieval.scope(b.asset_id),'eligible_for_publication':False}


def install(app,native,require_auth):
    install_native_metadata(app,native.r,require_auth)
    install_metadata_observations(app,native,require_auth)
    install_metadata_proposals(app,native.r,require_auth,project_native_metadata,SEMANTIC_VOCABULARY_VERSION)
    install_metadata_comparison(app,native,require_auth,project_native_metadata,SEMANTIC_VOCABULARY_VERSION)
    install_metadata_authorizations(app,native,require_auth,project_native_metadata,SEMANTIC_VOCABULARY_VERSION)
    @app.get('/api/assets/{asset_id}/thumbnail')
    def photo_thumbnail(req:Request,asset_id:str,revision:str):
        require_auth(req)
        if len(asset_id)!=64 or any(c not in '0123456789abcdef' for c in asset_id) or not revision or len(revision)>200:
            raise HTTPException(422,'Invalid source identity')
        try: asset=native.r.get(asset_id)
        except (ValueError,KeyError): raise HTTPException(404,'Asset not available')
        if asset['revision']!=revision:raise HTTPException(409,'Source revision changed')
        with native.r.db() as db:
            source=db.execute('''SELECT n.agent_id,n.local_id FROM native_assets n
                JOIN media_agents a ON a.id=n.agent_id AND a.revoked=0
                WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=? AND a.last_seen>?
                ORDER BY a.last_seen DESC LIMIT 1''',(asset_id,revision,time.time()-120)).fetchone()
        if not source:
            return Response(json.dumps({'state':'agent_offline','retry_after':15}),
                            media_type='application/json',headers={'Cache-Control':'private, no-store'})
        result=native.thumbnails.request(agent=source[0],asset_id=asset_id,revision=revision,local_id=source[1])
        return Response(json.dumps(result,separators=(',',':')),media_type='application/json',
                        headers={'Cache-Control':'private, no-store'})

    @app.post('/api/media/agent/thumbnails/claim')
    def claim_thumbnails(req:Request):
        agent=native.authenticate(req)
        return Response(json.dumps(native.thumbnails.claim(agent),separators=(',',':')),
                        media_type='application/json',headers={'Cache-Control':'private, no-store'})

    @app.post('/api/media/agent/thumbnails/result')
    def receive_thumbnails(req:Request,b:ThumbnailBatch):
        agent=native.authenticate(req)
        def owns_current_source(agent_id,pending):
            with native.r.db() as db:
                return db.execute('''SELECT 1 FROM native_assets n
                    JOIN media_assets m ON m.id=n.asset_id AND m.revision=?
                    JOIN media_agents a ON a.id=n.agent_id AND a.revoked=0
                    WHERE n.agent_id=? AND n.asset_id=? AND n.local_id=?
                    AND json_extract(n.payload,'$.revision')=?''',
                    (pending.revision,agent_id,pending.asset_id,pending.local_id,pending.revision)).fetchone() is not None
        return native.thumbnails.complete(agent,[item.model_dump() for item in b.items],owns_current_source)

    @app.post('/api/media/agents/pair')
    def pair(req:Request,b:Pair):require_auth(req);return native.pair(b.name)
    @app.get('/api/media/agents')
    def agents(req:Request):
        require_auth(req)
        with native.r.db() as db:rows=db.execute('SELECT id,name,last_seen,revoked FROM media_agents').fetchall()
        return {'agents':[dict(zip(('agent_id','name','last_seen','revoked'),r)) for r in rows]}
    @app.delete('/api/media/agents/{agent}')
    def revoke(req:Request,agent:str):
        require_auth(req)
        with native.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
            invalidate_agent(db,agent)
        native.thumbnails.revoke(agent)
        return {'revoked':True}
    @app.post('/api/media/agent/discover')
    def discover(req:Request,b:Discovery):
        agent=native.authenticate(req)
        try:return native.discover(agent,b)
        except ValueError as error:raise HTTPException(422,str(error))
    @app.post('/api/media/agent/discovery/status')
    def discovery_status(req:Request):
        return native.discovery_status(native.authenticate(req))
    @app.post('/api/media/agent/inspect')
    def inspect(req:Request,b:InspectPage):
        agent=native.authenticate(req)
        body=json.dumps(native.inspect_page(agent,b),allow_nan=False,separators=(',',':'))
        return Response(body,media_type='application/json',headers={'Cache-Control':'private, no-store'})
    @app.post('/api/media/agent/previews/{key}')
    def preview_result(req:Request,key:str,body:PreviewResult):
        agent=native.authenticate(req)
        try:return native.perception.quality.finish_preview(agent,key,body.ready)
        except ValueError:raise HTTPException(409,'Preview expired or source changed')
    @app.post('/api/media/agent/capability-inspections/claim')
    def claim_capability(req:Request):
        agent=native.authenticate(req)
        return Response(json.dumps(native.production.capabilities.claim(agent)),media_type='application/json',headers={'Cache-Control':'private, no-store'})
    @app.post('/api/media/agent/capability-inspections/{key}/active')
    def active_capability(req:Request,key:str):
        agent=native.authenticate(req)
        return Response(json.dumps(native.production.capabilities.active(agent,key)),media_type='application/json',headers={'Cache-Control':'private, no-store'})
    @app.post('/api/media/agent/capability-inspections/{key}/result')
    async def finish_capability(req:Request,key:str):
        agent=native.authenticate(req)
        data=bytearray()
        async for chunk in req.stream():
            if len(data)+len(chunk)>4096:raise HTTPException(413,'Capability report exceeds policy limit')
            data.extend(chunk)
        try:return native.production.capabilities.finish(agent,key,json.loads(data))
        except (ValueError,TypeError,KeyError):raise HTTPException(409,'Invalid or inactive capability inspection')
    @app.post('/api/media/agent/playback-sessions/claim')
    def claim_playback(req:Request):
        agent=native.authenticate(req)
        return Response(json.dumps(native.production.playback.claim(agent)),media_type='application/json',headers={'Cache-Control':'private, no-store'})
    @app.post('/api/media/agent/playback-sessions/{key}/active')
    def active_playback(req:Request,key:str):
        agent=native.authenticate(req)
        return Response(json.dumps(native.production.playback.active(agent,key)),media_type='application/json',headers={'Cache-Control':'private, no-store'})
    @app.post('/api/media/agent/playback-sessions/{key}/event')
    async def playback_event(req:Request,key:str):
        agent=native.authenticate(req)
        data=bytearray()
        async for chunk in req.stream():
            if len(data)+len(chunk)>1024:raise HTTPException(413,'Playback event exceeds policy limit')
            data.extend(chunk)
        try:
            body=json.loads(data)
            if not isinstance(body,dict) or set(body)!={'manifest_id','event'} or not isinstance(body['manifest_id'],str) or body['event'] not in ('started','completed','failed'):raise ValueError('Invalid playback event')
            result=native.production.playback.event(agent,key,body['manifest_id'],body['event'])
            return Response(json.dumps(result),media_type='application/json',headers={'Cache-Control':'private, no-store'})
        except (ValueError,TypeError,KeyError):raise HTTPException(409,'Invalid or inactive playback session')
    @app.post('/api/media/agent/claim')
    def claim(req:Request):return native.claim(native.authenticate(req))
    @app.post('/api/media/agent/jobs/{key}/frames',status_code=202)
    async def frames(req:Request,key:str):
        agent=native.authenticate(req)
        # Bound the complete request even for chunked transfers; reject before JSON decoding.
        data=bytearray()
        async for chunk in req.stream():
            if len(data)+len(chunk)>4_100_000:raise HTTPException(413,'Frame batch exceeds policy limit')
            data.extend(chunk)
        try:return native.accept(agent,key,Frames.model_validate_json(data))
        except (ValueError,TypeError,KeyError,OSError):raise HTTPException(422,'Invalid, expired or already accepted frame batch')
    @app.post('/api/media/agent/jobs/{key}/fail')
    def fail(req:Request,key:str):
        agent=native.authenticate(req)
        with native.r.db() as db:row=db.execute('SELECT 1 FROM native_jobs WHERE key=? AND agent_id=?',(key,agent)).fetchone()
        if not row:raise HTTPException(404,'Job not found')
        native.fail(key,'error','Photos sampling unavailable or timed out; previous observations preserved')
        return {'state':'error'}
    @app.post('/api/assets/analysis/{key}/cancel')
    def cancel(req:Request,key:str):require_auth(req);native.fail(key,'cancelled','Operator cancelled');return native.r.job(key)
    @app.get('/api/media/index/status')
    def index_status(req:Request):require_auth(req);return native.index_status()
    @app.get('/api/media/search')
    async def search(req:Request,query:str,limit:int=20,level:str|None=None,provider:str|None=None,asset_id:str|None=None,orientation:str|None=None):
        require_auth(req)
        try:
            queued=time.perf_counter()
            result=await asyncio.to_thread(native.search,query,limit,level,provider,asset_id,_enqueued_at=queued,orientation=orientation)
            started=time.perf_counter();body=json.dumps(result,allow_nan=False,separators=(',',':')).encode()
            serialization_ms=(time.perf_counter()-started)*1000
            return Response(body,media_type='application/json',headers={'Cache-Control':'private, no-store','Server-Timing':f'serialization;dur={serialization_ms:.3f}'})
        except ValueError:raise HTTPException(422,'Semantic index unavailable or invalid query')
    @app.get('/api/media/clips')
    def clips(req:Request):
        require_auth(req)
        with native.r.db() as db:rows=db.execute('SELECT id,payload FROM virtual_clips LIMIT 200').fetchall()
        return {'clips':[{'clip_id':row[0],**json.loads(row[1])} for row in rows]}
    @app.post('/api/media/clips')
    def clip(req:Request,b:VirtualClip):
        require_auth(req)
        try:return native.clip(b)
        except ValueError:raise HTTPException(422,'Invalid virtual clip or source revision')
