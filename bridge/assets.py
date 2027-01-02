"""Reference-only catalog. Original media is never ingested or staged here."""
from contextlib import contextmanager
import asyncio
import hashlib
import json
import logging
import math
import mimetypes
import os
import sqlite3
import stat
import subprocess
import time
import uuid
from pathlib import Path
from urllib.request import Request as URLRequest, urlopen
from fastapi import HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

try:
    from .media_intelligence import Observation, ObservationStore, analysis_identity
    from .retrieval import ResourcePolicy
except ImportError:
    from media_intelligence import Observation, ObservationStore, analysis_identity
    from retrieval import ResourcePolicy

PROMPT_VERSION = 'reference-observations-v2'
BUFFER = 65536

def stat_revision(s):
    return hashlib.sha256(f'{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}:{s.st_ctime_ns}'.encode()).hexdigest()


class RangeFileResponse(StreamingResponse):
    """One verified descriptor; use kernel-assisted transfer only if advertised."""
    def __init__(self, runtime, path, expected, start, count, **kwargs):
        self.runtime,self.path,self.expected=runtime,path,expected
        self.offset,self.count=start,count
        self.source=None
        super().__init__(self.chunks(),**kwargs)

    async def chunks(self):
        self.source.seek(self.offset)
        remaining=self.count
        while remaining:
            block=await asyncio.to_thread(self.source.read,min(BUFFER,remaining))
            if not block:raise OSError('Source truncated during stream')
            remaining-=len(block)
            self.runtime.metrics['source_bytes_streamed']+=len(block)
            yield block

    async def __call__(self,scope,receive,send):
        # Admission covers the descriptor lifetime, including disconnects.
        async with self.runtime.streams:
            try:
                fd=os.open(self.path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                try:self.source=os.fdopen(fd,'rb')
                except BaseException:
                    os.close(fd);raise
                opened=os.fstat(self.source.fileno())
                if not stat.S_ISREG(opened.st_mode) or stat_revision(opened)!=stat_revision(self.expected):
                    raise OSError('Source changed before stream read')
            except OSError:
                if self.source is not None:self.source.close()
                return await Response(status_code=409,headers={'Cache-Control':'private, no-store'})(scope,receive,send)
            try:
                if self.count and 'http.response.zerocopysend' in scope.get('extensions',{}):
                    await send({'type':'http.response.start','status':self.status_code,'headers':self.raw_headers})
                    await send({'type':'http.response.zerocopysend','file':self.source,
                                'offset':self.offset,'count':self.count,'more_body':False})
                    self.runtime.metrics['source_bytes_offloaded']+=self.count
                else:
                    await super().__call__(scope,receive,send)
            finally:
                self.source.close()


class Register(BaseModel):
    source: str = Field(min_length=1, max_length=100)
    locator: str = Field(min_length=1, max_length=2000)

class Selection(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    asset_ids: list[str] = Field(max_length=1000)

class Runtime:
    def __init__(self, inventory):
        self.inventory = inventory
        self.observations = ObservationStore(inventory)
        self.tasks = set()
        self.policy=ResourcePolicy.from_env()
        self.worker = asyncio.Semaphore(self.policy.analysis_concurrency)
        self.streams = asyncio.Semaphore(self.policy.stream_concurrency)
        self.metrics = {'source_bytes_streamed': 0, 'source_bytes_offloaded': 0, 'cache_hits': 0, 'duplicates_prevented': 0}
        with self.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS media_assets(id TEXT PRIMARY KEY, source TEXT, locator TEXT, filename TEXT, revision TEXT, size INTEGER, UNIQUE(source,locator));
CREATE TABLE IF NOT EXISTS media_analysis(key TEXT PRIMARY KEY, asset_id TEXT, revision TEXT, state TEXT, updated REAL, result TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS media_analysis_asset_revision_state ON media_analysis(asset_id,revision,state);
CREATE INDEX IF NOT EXISTS media_analysis_asset_state_revision ON media_analysis(asset_id,state,revision);
CREATE INDEX IF NOT EXISTS media_analysis_state_updated ON media_analysis(state,updated);
CREATE TABLE IF NOT EXISTS media_representations(asset_id TEXT, kind TEXT, payload TEXT, PRIMARY KEY(asset_id,kind));
CREATE TABLE IF NOT EXISTS media_selections(id TEXT PRIMARY KEY, payload TEXT);''')

    @contextmanager
    def db(self):
        db=self.inventory.connect()
        try:
            with db: yield db
        finally: db.close()

    def sources(self):
        # Source registration is operator configuration, never an arbitrary tool URL/path.
        roots = json.loads(os.getenv('MEDIA_SOURCE_ROOTS', '{}'))
        if hasattr(self, 'production_output_root'):
            roots['productions'] = self.production_output_root
        return roots

    def source_status(self):
        result=[]
        for name,root in self.sources().items():
            try:
                path=Path(root)
                available=path.is_dir() and os.access(path,os.R_OK|os.X_OK)
            except OSError: available=False
            result.append({'name':name,'provider':'filesystem','status':'available' if available else 'disconnected','capabilities':['read','seek','stream'],'originals_persisted':False})
        if hasattr(self,'native'):
            with self.db() as db:rows=db.execute('SELECT name,last_seen FROM media_agents WHERE revoked=0').fetchall()
            for name,last_seen in rows:
                result.append({'name':name,'provider':'apple_photos','status':'available' if time.time()-last_seen<45 else 'disconnected','capabilities':['discover','frame_sampling','native_playback'],'browser_streaming':'unverified','originals_persisted':False})
        return result

    def path(self, source, locator):
        if locator.endswith('.icloud') or 'Photos Library.photoslibrary' in locator:
            raise ValueError('Apple-managed media requires a source-side availability check')
        roots = self.sources()
        if source not in roots: raise ValueError('Source is not configured')
        root = Path(roots[source]).resolve(strict=True)
        path = (root / locator).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Asset is outside its permitted source')
        if path.suffix.lower() not in {'.mov','.mp4','.mkv','.webm','.m4v','.avi'}:
            raise ValueError('Source must reference a supported video file')
        return path

    def revision(self, path):
        s = path.stat()
        return stat_revision(s), s.st_size

    def register(self, source, locator):
        path = self.path(source, locator)
        revision, size = self.revision(path)
        with self.db() as db:
            db.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?) ON CONFLICT(source,locator) DO UPDATE SET revision=excluded.revision,size=excluded.size',
                       (uuid.uuid4().hex, source, locator, path.name, revision, size))
            asset_id = db.execute('SELECT id FROM media_assets WHERE source=? AND locator=?',(source,locator)).fetchone()[0]
        asset=self.get(asset_id)
        if hasattr(self,'native'):self.native.retrieval.upsert_metadata(asset)
        return asset

    def get(self, asset_id):
        with self.db() as db:
            r = db.execute('SELECT id,source,locator,filename,revision,size FROM media_assets WHERE id=?',(asset_id,)).fetchone()
        if not r: raise ValueError('Asset not found')
        asset=dict(zip(('asset_id','source','locator','filename','revision','size_bytes'),r))
        with self.db() as db:
            representations=db.execute('SELECT payload FROM media_representations WHERE asset_id=?',(asset_id,)).fetchall()
        asset['representations']=[json.loads(row[0]) for row in representations]
        if hasattr(self,'native'):
            asset['privacy']=self.native.retrieval.scope(asset_id)
            with self.db() as db:row=db.execute("SELECT n.payload FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=(SELECT revision FROM media_assets WHERE id=n.asset_id) ORDER BY g.last_seen DESC LIMIT 1",(asset_id,)).fetchone()
            if row:
                metadata=json.loads(row[0]);width=metadata['width'];height=metadata['height'];divisor=math.gcd(width,height)
                asset['media_type']=metadata.get('media_type','video')
                asset['geometry']={'width':width,'height':height,'aspect_numerator':width//divisor,'aspect_denominator':height//divisor,'orientation':'landscape' if width>height else 'portrait' if height>width else 'square','basis':'PhotoKit reported pixel dimensions; original stream geometry not verified'}
        return asset

    def record_representation(self, asset_id, kind, revision, status, capabilities, evidence):
        self.get(asset_id)
        if kind not in ('thumbnail','fast','medium','original'):
            raise ValueError('Unsupported representation')
        if status not in ('unknown','metadata_only','verified','disconnected','expired'):
            raise ValueError('Unsupported representation state')
        # No playback URLs, credentials or pixels in persisted representation records.
        entry={'kind':kind,'revision':revision,'status':status,'capabilities':capabilities,
               'evidence':evidence,'observed_at':time.time()}
        if any(key in evidence for key in ('url','cookies','authorization','frames')):
            raise ValueError('Representation evidence must not contain credentials or media')
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO media_representations VALUES(?,?,?)',(asset_id,kind,json.dumps(entry)))
        return entry

    def resolve_render_source(self, source, authorize):
        """Resolve a registered filesystem revision without changing catalog state.

        The caller must inject a separate source grant. This adapter neither
        acquires PhotoKit originals nor authorizes a render job.
        """
        if (not isinstance(source, dict) or set(source) != {'asset_id', 'revision'}
                or any(not isinstance(v, str) or not v for v in source.values())):
            raise ValueError('Exact source identity required')
        asset_id, expected = source['asset_id'], source['revision']
        if authorize(asset_id, expected) is not True:
            raise PermissionError('Separate source authorization required')
        asset = self.get(asset_id)
        if asset['revision'] != expected:
            raise ValueError('Registered source revision changed')
        if asset['source'] in ('apple_photos', 'productions'):
            raise ValueError('Source requires its own revision-bound resolver')
        path = self.path(asset['source'], asset['locator'])
        observed = path.stat()
        if not stat.S_ISREG(observed.st_mode) or stat_revision(observed) != expected:
            raise ValueError('Source representation changed')
        if authorize(asset_id, expected) is not True:
            raise PermissionError('Separate source authorization required')
        current = self.get(asset_id)
        if any(current[key] != asset[key] for key in ('source', 'locator', 'revision')):
            raise ValueError('Registered source changed during resolution')
        final_path = self.path(current['source'], current['locator'])
        final_stat = final_path.stat()
        if (final_path != path or not stat.S_ISREG(final_stat.st_mode)
                or stat_revision(final_stat) != expected):
            raise ValueError('Source representation changed during resolution')
        return path

    @contextmanager
    def open_render_source(self, source, authorize):
        """Hold one read-only, revision-checked descriptor for a consumer.

        Consumers must use this descriptor, not reopen its pathname. This
        detects mutation and revocation at handoff and successful exit; it
        does not lock the original or grant execution authority.
        """
        path = self.resolve_render_source(source, authorize)
        asset_id, expected = source['asset_id'], source['revision']
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            stream = os.fdopen(fd, 'rb')
        except BaseException:
            os.close(fd)
            raise
        with stream:
            def revalidate():
                if authorize(asset_id, expected) is not True:
                    raise PermissionError('Separate source authorization required')
                observed = os.fstat(stream.fileno())
                if not stat.S_ISREG(observed.st_mode) or stat_revision(observed) != expected:
                    raise ValueError('Opened source representation changed')
                if self.resolve_render_source(source, authorize) != path:
                    raise ValueError('Registered source path changed')
                if stat_revision(os.fstat(stream.fileno())) != expected:
                    raise ValueError('Opened source representation changed')
            revalidate()
            yield stream
            revalidate()

    def resolve(self, asset_id):
        asset = self.get(asset_id)
        path = self.path(asset['source'], asset['locator'])
        revision, size = self.revision(path)
        if asset['source'] == 'productions':
            with path.open('rb') as stream:
                revision = hashlib.file_digest(stream, 'sha256').hexdigest()
        if revision != asset['revision']:
            with self.db() as db: db.execute('UPDATE media_assets SET revision=?,size=? WHERE id=?',(revision,size,asset_id))
            asset.update(revision=revision,size_bytes=size)
            if hasattr(self,'native'):self.native.retrieval.upsert_metadata(asset)
        return asset, path

    def source_duration(self, asset_id, revision):
        """Validate an explicit selection without acquiring a Photos original."""
        asset = self.get(asset_id)
        if asset['revision'] != revision:
            raise ValueError('Source revision changed')
        if asset['source'] == 'apple_photos':
            with self.db() as db:
                row = db.execute("""SELECT n.payload FROM native_assets n
                    JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                    WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=?
                    AND coalesce(json_extract(n.payload,'$.media_type'),'video')='video'
                    ORDER BY g.last_seen DESC LIMIT 1""", (asset_id, revision)).fetchone()
            if not row:
                raise ValueError('Current Photos source unavailable')
            duration = float(json.loads(row[0])['duration'])
        else:
            current, path = self.resolve(asset_id)
            if current['revision'] != revision:
                raise ValueError('Source revision changed')
            before = stat_revision(path.stat())
            try:
                probe = subprocess.run(
                    ['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                     '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1',
                     '-i', str(path)], capture_output=True, timeout=15, check=True)
                if len(probe.stdout) > 128:
                    raise ValueError('Invalid source duration')
                duration = float(probe.stdout.strip())
                if (self.path(current['source'], current['locator']) != path
                        or stat_revision(path.stat()) != before
                        or self.get(asset_id)['revision'] != revision):
                    raise ValueError('Source changed during inspection')
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                raise ValueError('Source duration unavailable or changed') from exc
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('Invalid source duration')
        return duration

    def catalog(self, query='', offset=0, media_type='all'):
        if media_type not in ('all','video','image'):raise ValueError('Invalid media type')
        with self.db() as db:
            # Search only current reports; filter before pagination.
            where=["(a.filename LIKE ? OR EXISTS(SELECT 1 FROM media_analysis m WHERE m.asset_id=a.id AND m.revision=a.revision AND m.state='completed' AND m.result LIKE ?))"]
            args=['%'+query+'%','%'+query+'%']
            if hasattr(self,'native'):
                native="""EXISTS(SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                    WHERE n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision"""
                if media_type!='all':native+=" AND coalesce(json_extract(n.payload,'$.media_type'),'video')=?";args.append(media_type)
                native+=")"
                where.append(("a.source='apple_photos' AND "+native) if media_type=='image' else "(a.source!='apple_photos' OR "+native+")")
            elif media_type=='image':return []
            rows=db.execute('SELECT a.id FROM media_assets a WHERE '+' AND '.join(where)+' ORDER BY a.filename DESC,a.id LIMIT 50 OFFSET ?',args+[offset]).fetchall()
        return [self.get(r[0]) for r in rows]

    async def pipe(self, args, limit, timeout=45):
        proc = await asyncio.create_subprocess_exec(*args,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        async def read():
            data=bytearray()
            while True:
                chunk=await proc.stdout.read(min(BUFFER,limit+1-len(data)))
                if not chunk: break
                data.extend(chunk)
                if len(data)>limit: raise ValueError('Decoder output exceeded policy limit')
            await proc.wait()
            if proc.returncode: raise ValueError('Source cannot be decoded without staging')
            return bytes(data)
        try: return await asyncio.wait_for(read(),timeout)
        finally:
            if proc.returncode is None: proc.kill()
            await proc.wait()

    def ollama(self, endpoint, body=None):
        url=os.getenv('OLLAMA_URL','http://ollama:11434').rstrip('/')+endpoint
        request=URLRequest(url,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        with urlopen(request,timeout=300) as response:
            raw=response.read(2_000_001)
        if len(raw)>2_000_000: raise ValueError('Inference response exceeded policy limit')
        return json.loads(raw)

    async def analyze(self, asset_id, profile="default"):
        if self.get(asset_id)['source']=='apple_photos':
            return await self.native.analyze(asset_id,profile)
        if profile not in ("default","container"):raise ValueError("Host inference currently requires a native Photos source")
        asset,_=self.resolve(asset_id)
        model=os.getenv('OLLAMA_MODEL','qwen3-vl:2b-instruct')
        if 'cloud' in model.lower(): raise ValueError('Local models only')
        tags=await asyncio.to_thread(self.ollama,'/api/tags')
        digest=next((m['digest'] for m in tags['models'] if m['name']==model),None)
        if not digest: raise ValueError('Configured local model is not installed')
        config={'segments':4,'frames_per_segment':2,'max_edge':768,'policy':'no-staging-v1'}
        key=analysis_identity(asset_id,asset['revision'],'original',asset['revision'],digest,PROMPT_VERSION,config)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT state,updated FROM media_analysis WHERE key=?',(key,)).fetchone()
            if row and (row[0]=='completed' or (row[0] in ('queued','running') and time.time()-row[1]<1800)):
                self.metrics['cache_hits' if row[0]=='completed' else 'duplicates_prevented']+=1
                return self.job(key)
            if db.execute('SELECT count(*) FROM media_analysis WHERE state IN ("queued","running") AND updated>?',(time.time()-1800,)).fetchone()[0]>=100:
                raise ValueError('Analysis queue is full')
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET state="queued",updated=excluded.updated,error=NULL',
                       (key,asset_id,asset['revision'],'queued',time.time(),None,None))
        task=asyncio.create_task(self.run(key,asset,digest,model,config))
        self.tasks.add(task);task.add_done_callback(self.tasks.discard)
        return {'key':key,'state':'queued'}

    def job(self,key):
        with self.db() as db: r=db.execute('SELECT asset_id,state,result,error FROM media_analysis WHERE key=?',(key,)).fetchone()
        if not r: raise ValueError('Analysis not found')
        return {'key':key,'asset_id':r[0],'state':r[1],'result':json.loads(r[2]) if r[2] else None,'error':r[3]}

    async def run(self,key,asset,digest,model,config):
        import base64
        started=time.monotonic()
        try:
            async with self.worker:
                with self.db() as db:
                    db.execute('UPDATE media_analysis SET state="running",updated=? WHERE key=?',(time.time(),key))
                current,path=self.resolve(asset['asset_id'])
                if current['revision']!=asset['revision']: raise ValueError('Source changed before analysis')
                probe=json.loads(await self.pipe(['ffprobe','-v','error','-show_entries','format=duration','-of','json',str(path)],65536))
                duration=float(probe['format']['duration'])
                if not math.isfinite(duration) or duration<=0: raise ValueError('Invalid media duration')
                observations=[];frame_bytes=0;first_frame=None
                # Equal temporal windows are explicitly observations, not claimed scene/action boundaries.
                for i in range(config['segments']):
                    start=duration*i/config['segments'];end=duration*(i+1)/config['segments']
                    times=[start+(end-start)*f for f in (.25,.75)]
                    images=[];evidence=[]
                    for stamp in times:
                        frame=await self.pipe(['ffmpeg','-nostdin','-v','error','-threads','1','-ss',str(stamp),'-i',str(path),'-frames:v','1','-vf',"scale='min(768,iw)':'min(768,ih)':force_original_aspect_ratio=decrease",'-an','-c:v','mjpeg','-f','image2pipe','pipe:1'],1_000_000)
                        if not frame.startswith(b'\xff\xd8'): raise ValueError('No decodable video frame')
                        if first_frame is None: first_frame=time.monotonic()-started
                        evidence.append('sha256:'+hashlib.sha256(frame).hexdigest())
                        frame_bytes+=len(frame);images.append(base64.b64encode(frame).decode())
                    result=await asyncio.to_thread(self.ollama,'/api/chat',{'model':model,'stream':False,'format':'json','messages':[{'role':'user','images':images,'content':'Describe only visible subjects, setting and changes across these chronological frames. Do not infer unseen events, identities or locations. Return JSON with description (string), keywords (array of strings), uncertainty (string).'}],'options':{'temperature':0,'num_predict':400,'num_ctx':4096}})
                    observation=json.loads(result['message']['content'])
                    if not isinstance(observation.get('description'),str) or not isinstance(observation.get('keywords'),list): raise ValueError('Invalid observation response')
                    observations.append({'start':start,'end':end,'frame_times':times,'evidence_ids':evidence,'observation':observation})
                    del images
                current,_=self.resolve(asset['asset_id'])
                if current['revision']!=asset['revision']: raise ValueError('Source changed during analysis')
                report={'asset_id':asset['asset_id'],'revision':asset['revision'],'model_digest':digest,'prompt_version':PROMPT_VERSION,'sampling':config,'observations':observations,'metrics':{'duration_seconds':time.monotonic()-started,'time_to_first_frame_seconds':first_frame,'encoded_frame_bytes':frame_bytes,'persistent_media_bytes':0,'source_bytes_read':None,'peak_process_memory_bytes':None},'limitations':['Decoder source-byte and peak-memory instrumentation pending; frame bytes are not total decoder memory.','Temporal windows are not scene detection.']}
                semantic=[Observation(asset_id=asset['asset_id'],content_revision=asset['revision'],analysis_key=key,
                    representation='original',representation_revision=asset['revision'],level='L2',
                    start_seconds=o['start'],end_seconds=o['end'],predicate='sampled_interval_description',
                    value=o['observation']['description'],epistemic_state='inferred',evidence_ids=o['evidence_ids'],
                    coverage='sampled_frames',producer=model+':'+digest) for o in observations]
                with self.db() as db:
                    for observation in semantic:
                        encoded=json.dumps(observation.model_dump(),sort_keys=True,separators=(',',':'),allow_nan=False)
                        observation_id=hashlib.sha256(encoded.encode()).hexdigest()
                        db.execute('INSERT OR IGNORE INTO semantic_observations VALUES(?,?,?,?,?,?)',
                            (observation_id,observation.asset_id,key,observation.start_seconds,observation.end_seconds,encoded))
                    db.execute('UPDATE media_analysis SET state="completed",result=?,updated=? WHERE key=?',(json.dumps(report),time.time(),key))
        except asyncio.CancelledError:
            with self.db() as db: db.execute('UPDATE media_analysis SET state="interrupted",error="Worker stopped",updated=? WHERE key=?',(time.time(),key))
            raise
        except Exception:
            logging.getLogger(__name__).exception("Asset analysis failed: job=%s",key)
            with self.db() as db: db.execute('UPDATE media_analysis SET state="error",error="Analysis failed. Check source availability, codec and local model service.",updated=? WHERE key=?',(time.time(),key))

    async def close(self):
        if hasattr(self,'presentation'):await self.presentation.close()
        for task in tuple(self.tasks): task.cancel()
        await asyncio.gather(*self.tasks,return_exceptions=True)


def install(app, runtime, require_auth):
    def checked(req): require_auth(req)
    try:
        from .photo_thumbnails import install_presentation
    except ImportError:
        from photo_thumbnails import install_presentation
    install_presentation(app,runtime,require_auth)
    @app.get('/api/assets')
    def assets(req:Request,query:str='',offset:int=0,media_type:str='all'):
        checked(req)
        try:items=runtime.catalog(query,max(0,offset),media_type)
        except ValueError:raise HTTPException(422,'Invalid media type')
        if hasattr(runtime,'native'):items=runtime.native.perception.enrich_cards(items)
        return {'assets':items,'sources':list(runtime.sources()),'search_mode':'metadata and observations'}
    @app.get('/api/assets/sources')
    def sources(req:Request):
        checked(req)
        return {'sources':runtime.source_status(),'apple_media':'Provider-managed representations allowed; original export disabled during analysis'}
    @app.post('/api/assets')
    def register(req:Request,body:Register):
        checked(req)
        try:return runtime.register(body.source,body.locator)
        except (ValueError,OSError): raise HTTPException(422,'Source reference is unavailable or outside configured roots')
    @app.post('/api/assets/{asset_id}/analyze')
    async def analyze(req:Request,asset_id:str,profile:str="container"):
        checked(req)
        try:return await runtime.analyze(asset_id,profile)
        except (ValueError,OSError): raise HTTPException(422,'Source or local analysis model unavailable')
    @app.get('/api/assets/analysis/{key}')
    def job(req:Request,key:str):
        checked(req)
        try:return runtime.job(key)
        except ValueError: raise HTTPException(404,'Analysis not found')
    @app.get('/api/assets/{asset_id}/playback')
    def playback(req:Request,asset_id:str):
        checked(req)
        try:
            asset,_=runtime.resolve(asset_id)
            return {'asset_id':asset_id,'url':f"/api/assets/{asset_id}/stream?revision={asset['revision']}",'revision':asset['revision'],'capabilities':['read','seek','stream'],'requires_operator_session':True}
        except (ValueError,OSError): raise HTTPException(409,'Source disconnected or unavailable')
    @app.api_route('/api/assets/{asset_id}/stream',methods=['GET','HEAD'])
    async def stream(req:Request,asset_id:str,revision:str|None=None):
        checked(req)
        try:asset,path=runtime.resolve(asset_id)
        except (ValueError,OSError): raise HTTPException(409,'Source disconnected or unavailable')
        if revision is not None and revision!=asset['revision']:
            raise HTTPException(409,'Source revision changed; refresh playback')
        size=asset['size_bytes'];start=0;end=size-1;partial=False
        etag='"'+asset['revision']+'"'
        media_type=mimetypes.guess_type(asset['filename'])[0] or 'application/octet-stream'
        headers={'Accept-Ranges':'bytes','Cache-Control':'private, no-store','ETag':etag}
        # HEAD advertises the full representation. If-Range accepts an exact
        # strong validator only; unsupported dates or stale validators fall back to 200.
        value=req.headers.get('range') if req.method=='GET' else None
        if value and req.headers.get('if-range') not in (None,etag):value=None
        if value:
            import re
            try:
                match=re.fullmatch(r'bytes=([0-9]{0,20})-([0-9]{0,20})',value)
                if not match or size<=0:raise ValueError()
                a,b=match.groups()
                if not a:
                    count=int(b)
                    if count<=0:raise ValueError()
                    start=max(0,size-count)
                else:start=int(a);end=min(int(b),size-1) if b else size-1
                if start<0 or start>end or start>=size:raise ValueError()
                partial=True
            except ValueError:
                return Response(status_code=416,headers={**headers,'Content-Range':f'bytes */{size}'})
        headers['Content-Length']=str(max(0,end-start+1))
        if partial:headers['Content-Range']=f'bytes {start}-{end}/{size}'
        if req.method=='HEAD':return Response(status_code=200,headers=headers,media_type=media_type)
        try:
            expected=path.stat()
            if expected.st_size!=size or (asset['source']!='productions' and stat_revision(expected)!=asset['revision']):
                raise OSError('Source changed after resolution')
        except OSError:raise HTTPException(409,'Source changed before playback')
        return RangeFileResponse(runtime,path,expected,start,max(0,end-start+1),
                                 status_code=206 if partial else 200,headers=headers,media_type=media_type)
    @app.post('/api/assets/batches')
    def batch(req:Request,body:Selection):
        checked(req)
        try:
            for asset_id in body.asset_ids: runtime.get(asset_id)
        except ValueError: raise HTTPException(422,'Unknown asset')
        entry={'id':uuid.uuid4().hex,**body.model_dump()}
        with runtime.db() as db: db.execute('INSERT INTO media_selections VALUES(?,?)',(entry['id'],json.dumps(entry)))
        return entry
