"""Direct frame indexing using the existing scoped native-job and durable vector outbox."""
import asyncio,base64,hashlib,json,os,time,uuid,threading
from contextlib import contextmanager
from collections import OrderedDict
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from fastapi import HTTPException,Request as WebRequest

try:
    from .quality import Quality,measure_frames
    from .preview_cache import PreviewCache
    from .metadata_proposals import propose, display_context, hydration_status
    from .native_metadata import project
    from .semantic_tags import VOCABULARY_VERSION
except ImportError:
    from quality import Quality,measure_frames
    from preview_cache import PreviewCache
    from metadata_proposals import propose, display_context, hydration_status
    from native_metadata import project
    from semantic_tags import VOCABULARY_VERSION

class EncoderAdmission:
    """One bridge-owned inference in flight; waiting queries outrank new background work."""
    def __init__(self):
        self.condition=threading.Condition()
        self.active=False
        self.foreground_waiters=0
        self.local=threading.local()

    @contextmanager
    def foreground(self):
        prior=getattr(self.local,'foreground',False)
        self.local.foreground=True
        with self.condition:self.foreground_waiters+=1;self.condition.notify_all()
        try:yield
        finally:
            self.local.foreground=prior
            with self.condition:self.foreground_waiters-=1;self.condition.notify_all()

    @contextmanager
    def acquire(self,timeout=210):
        deadline=time.monotonic()+timeout
        with self.condition:
            while self.active or (self.foreground_waiters and not getattr(self.local,'foreground',False)):
                remaining=deadline-time.monotonic()
                if remaining<=0:raise TimeoutError('Encoder admission deadline exceeded')
                self.condition.wait(remaining)
            self.active=True
        try:yield
        finally:
            with self.condition:self.active=False;self.condition.notify_all()

class Perception:
    def __init__(self,native):
        self.n=native;self.r=native.r;self.quality=Quality(self.r);self.previews=PreviewCache()
        self.batch_capable=False;self.video_capable=False;self.batch_checked=0.;self.batch_waiter=None
        self.batch_metrics={'requests':0,'coalesced_requests':0,'images':0}
        self.host_health=None;self.host_health_at=0.;self.last_batch_ms=None
        self.encoder_admission=EncoderAdmission()
        # Coordinate GPU-heavy background calls across both local models.
        # Interactive query admission remains independent of this gate.
        self.host_background_admission=EncoderAdmission()
        self.query_cache=OrderedDict();self.query_cache_lock=threading.Lock();self.query_metrics=threading.local()
        # Fixed stripes bound coordination memory even for arbitrary unique queries.
        self.query_flights=tuple(threading.Lock() for _ in range(64))
        with self.r.db() as db:db.execute('CREATE TABLE IF NOT EXISTS visual_batch_receipts(id TEXT PRIMARY KEY,created REAL,images INTEGER,jobs INTEGER,forward_passes INTEGER,pressure TEXT,elapsed_ms REAL)')

    async def refresh_batch_capability(self):
        if os.getenv('MEDIA_VISUAL_MICROBATCH','0')!='1':return False
        if time.monotonic()-self.batch_checked<60:return self.batch_capable
        self.batch_checked=time.monotonic()
        try:
            caps=await asyncio.to_thread(self.call,'/capabilities')
            health=await asyncio.to_thread(self.call,'/health')
            self.host_health=health;self.host_health_at=time.monotonic()
            self.video_capable=caps.get('video') is True and caps.get('video_contract')=='ordered-three-frame-video-v1' and health.get('state') in ('ready','busy')
            self.batch_capable=caps.get('image_batch_forward') is True and caps.get('image_batch_max',0)>=6 and health.get('state') in ('ready','busy')
        except Exception:self.batch_capable=False;self.video_capable=False;self.host_health=None
        return self.batch_capable

    def admission_limit(self):
        if os.getenv('MEDIA_ADAPTIVE_ADMISSION','0')!='1':return 2 if self.n.pipeline_enabled else 1
        if not self.n.pipeline_enabled:return 1
        if self.host_health is None or time.monotonic()-self.host_health_at>120:return 1
        if self.host_health.get('memory_pressure')=='critical':return 0
        if self.host_health.get('state') not in ('ready','busy'):return 1
        if self.host_health.get('memory_pressure')!='normal' or self.n.retrieval.governor.status()['active_queries']:return 1
        if self.last_batch_ms is not None and self.last_batch_ms>90000:return 1
        return 2

    @staticmethod
    def execution_provenance(result):
        value=result.get('execution')
        if value is None:return {}
        if not isinstance(value,dict) or set(value)!={'engine','mlx_version','mlx_vlm_version','precision','device','checkpoint','visual_token_budget','compatibility'}:
            raise ValueError('Invalid encoder execution provenance')
        if (value.get('engine'),value.get('precision'),value.get('device'),value.get('visual_token_budget'),value.get('compatibility'))!=('mlx','bfloat16','metal','checkpoint_default','canonical-space-qualified-v1'):
            raise ValueError('Unqualified encoder execution provenance')
        if value.get('checkpoint')!=result['space']['revision'] or any(not isinstance(v,str) or not v or len(v)>128 for v in value.values()):
            raise ValueError('Invalid encoder checkpoint provenance')
        return {'encoder_execution':dict(value)}

    def record_batch(self,result,images,jobs,elapsed):
        batch=result.get('batch')
        if not isinstance(batch,dict):return None
        passes=batch.get('forward_passes');pressure=batch.get('pressure')
        if batch.get('images')!=images or type(passes) is not int or not 1<=passes<=images or pressure not in ('normal','warning','critical','unknown'):raise ValueError('Invalid encoder telemetry')
        receipt=uuid.uuid4().hex
        with self.r.db() as db:db.execute('INSERT INTO visual_batch_receipts VALUES(?,?,?,?,?,?,?)',(receipt,time.time(),images,jobs,passes,pressure,elapsed))
        timing=result.get('_bridge_model_timing',{})
        self.last_batch_ms=timing.get('service_ms',elapsed)
        return {'id':receipt,'images':images,'jobs':jobs,'forward_passes':passes,'pressure':pressure,'elapsed_ms':elapsed,
                **({'model_timing':timing} if timing else {})}

    async def single_images(self,frames):
        began=time.perf_counter()
        result=await asyncio.to_thread(self.call,'/images',{'frames':frames})
        receipt=self.record_batch(result,len(frames),1,(time.perf_counter()-began)*1000)
        if receipt:result['batch_receipt']=receipt
        return result

    @property
    def can_coalesce(self):
        # Capability-confirmed, two batches maximum; do not expand while interactive.
        return self.batch_capable and self.n.pipeline_enabled and self.admission_limit()==2 and not self.n.retrieval.governor.status()['active_queries']

    def compatible_partner(self,key,space,frame_count):
        # Avoid adding a batching delay when the queue has no eligible partner.
        if frame_count>3:return False
        with self.r.db() as db:
            rows=db.execute("""SELECT j.payload FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision
                JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                JOIN native_assets n ON n.agent_id=j.agent_id AND n.asset_id=m.asset_id
                WHERE m.key!=? AND m.state IN ('queued','sampling','running')
                AND g.last_seen>? AND json_extract(n.payload,'$.revision')=m.revision
                AND n.local_id=json_extract(j.payload,'$.local_identifier')
                AND json_extract(j.payload,'$.purpose')='perception'
                AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0
                AND json_extract(j.payload,'$.sampling.video_sequence') IS NULL LIMIT 8""",(key,time.time()-45)).fetchall()
        return any(json.loads(r[0]).get('space')==space for r in rows)

    def partner_slot_available(self,key,space):
        # The second slot must be free or already extracting a compatible
        # visual partner. Never wait behind a semantic/preparation inference.
        with self.r.db() as db:
            rows=db.execute("""SELECT m.key,j.payload FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                WHERE m.key!=? AND ((m.state='sampling' AND j.lease_until>?) OR (m.state='running' AND m.updated>?))""",
                (key,time.time(),time.time()-900)).fetchall()
        if len(rows)>1:return False
        for other,raw in rows:
            p=json.loads(raw)
            if self.n.batch_lane(p)!='visual' or p.get('space')!=space or p['sampling'].get('video_sequence'):return False
        return all(other==key or lane=='visual' for other,lane in self.n.active_batches.items())

    async def encode_frames(self,key,space,frames):
        frames=list(frames)
        if not self.can_coalesce:
            return await self.single_images(frames)
        loop=asyncio.get_running_loop();future=loop.create_future()
        item=(key,space,frames,future)
        waiting=self.batch_waiter
        if waiting and waiting[0][1]==space and len(waiting[0][2])+len(frames)<=6:
            first,timer=waiting;self.batch_waiter=None;timer.cancel()
            await self.flush_images([first,item])
        elif waiting:
            # Incompatible spaces never share a request.
            return await self.single_images(frames)
        elif not self.partner_slot_available(key,space) or not self.compatible_partner(key,space,len(frames)):
            return await self.single_images(frames)
        else:
            async def delayed():
                # Native poll and frame extraction need more than a single 12s
                # window. Flush early when capacity or authorization changes.
                for _ in range(12):
                    await asyncio.sleep(2)
                    if not self.can_coalesce or not self.partner_slot_available(key,space):break
                    if not self.compatible_partner(key,space,len(frames)):break
                if self.batch_waiter and self.batch_waiter[0] is item:
                    self.batch_waiter=None
                    await self.flush_images([item])
            timer=asyncio.create_task(delayed());self.batch_waiter=(item,timer)
        try:return await future
        finally:
            if self.batch_waiter and self.batch_waiter[0] is item:
                self.batch_waiter[1].cancel();self.batch_waiter=None

    async def flush_images(self,items):
        live=[]
        try:
            with self.r.db() as db:
                for key,space,frames,future in items:
                    if future.cancelled():continue
                    valid=db.execute("""SELECT 1 FROM media_analysis m JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision
                        JOIN native_jobs j ON j.key=m.key JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                        JOIN native_assets n ON n.agent_id=j.agent_id AND n.asset_id=m.asset_id
                        WHERE m.key=? AND m.state='running' AND n.local_id=json_extract(j.payload,'$.local_identifier')
                        AND json_extract(n.payload,'$.revision')=m.revision""",(key,)).fetchone()
                    if not valid:future.set_exception(ValueError('Source authorization changed'));continue
                    live.append((key,space,frames,future))
            if not live:return
            combined=[frame for _,_,frames,_ in live for frame in frames]
            self.batch_metrics['requests']+=1;self.batch_metrics['images']+=len(combined)
            if len(live)>1:self.batch_metrics['coalesced_requests']+=1
            began=time.perf_counter()
            result=await asyncio.to_thread(self.call,'/images',{'frames':combined})
            if result['space']!=live[0][1] or len(result['vectors'])!=len(combined):raise ValueError('Encoder batch contract changed')
            receipt=self.record_batch(result,len(combined),len(live),(time.perf_counter()-began)*1000)
            offset=0
            for _,_,frames,future in live:
                part=result['vectors'][offset:offset+len(frames)];offset+=len(frames)
                if not future.done():future.set_result({'space':result['space'],'vectors':part,**({'batch_receipt':receipt} if receipt else {}),**({'execution':result['execution']} if 'execution' in result else {})})
        except BaseException as error:
            for _,_,_,future in items:
                if not future.done():
                    if isinstance(error,asyncio.CancelledError):future.cancel()
                    else:future.set_exception(error)
            if isinstance(error,asyncio.CancelledError):raise
    @contextmanager
    def background_model(self):
        began=time.perf_counter()
        if os.getenv('MEDIA_SERIAL_BACKGROUND_MODELS','0')=='1':
            with self.host_background_admission.acquire(timeout=360):
                yield (time.perf_counter()-began)*1000
        else:yield 0.

    def call(self,path,body=None):
        if path in ('/images','/video-sequence','/captions'):
            with self.background_model() as host_wait:
                if path=='/captions' and self.n.vision('host','/api/ps').get('models'):
                    raise RuntimeError('Host semantic model still resident')
                queued=time.perf_counter()
                with self.encoder_admission.acquire():
                    entered=time.perf_counter()
                    result=self._call(path,body)
                    result['_bridge_model_timing']={'host_wait_ms':host_wait,'encoder_wait_ms':(entered-queued)*1000,
                        'service_ms':(time.perf_counter()-entered)*1000}
                    return result
        if path=='/query':
            metrics=getattr(self.query_metrics,'value',None) if path=='/query' else None
            began=time.perf_counter()
            with self.encoder_admission.acquire():
                entered=time.perf_counter()
                if metrics is not None:
                    metrics['admission_wait_ms']+= (entered-began)*1000
                    metrics['encoder_attempts']+=1
                try:return self._call(path,body)
                finally:
                    if metrics is not None:metrics['encoder_http_ms']+=(time.perf_counter()-entered)*1000
        return self._call(path,body)

    def _call(self,path,body=None):
        url=os.getenv('PERCEPTION_URL','').rstrip('/');token=os.getenv('PERCEPTION_TOKEN','')
        if not url or len(token)<32:raise ValueError('Direct encoder is not configured')
        request=Request(url+path,data=json.dumps(body).encode() if body is not None else None,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
        with urlopen(request,timeout=180 if path in ('/images','/video-sequence','/captions') else 30) as response:raw=response.read(100_001)
        if len(raw)>100_000:raise ValueError('Encoder response exceeded limit')
        return json.loads(raw)
    async def encode_video(self,key,p,body):
        if not self.video_capable or os.getenv('MEDIA_VIDEO_SEQUENCES','0')!='1':raise ValueError('Sampled video encoder not commissioned')
        expected={**p['space'],'modality':'sampled_video_sequence','prompt_version':'ordered-three-frame-video-v1'}
        stamps=[f.actual_seconds for f in body.frames]
        if len(stamps)!=3 or not stamps[0]<stamps[1]<stamps[2]:raise ValueError('Ordered distinct frame times required')
        def authorized(db):
            return db.execute("""SELECT 1 FROM media_analysis m JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision
                JOIN native_jobs j ON j.key=m.key JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                JOIN native_assets n ON n.agent_id=j.agent_id AND n.asset_id=m.asset_id
                WHERE m.key=? AND m.state='running' AND n.local_id=json_extract(j.payload,'$.local_identifier')
                AND json_extract(n.payload,'$.revision')=m.revision""",(key,)).fetchone()
        with self.r.db() as db:
            if not authorized(db):raise ValueError('Sequence authorization changed')
        result=await asyncio.to_thread(self.call,'/video-sequence',{'frames':[f.jpeg for f in body.frames],'timestamps':stamps})
        if result.get('space')!=expected or result.get('coverage')!='ordered_sampled_frames' or result.get('timestamps')!=stamps or len(result.get('vectors',[]))!=1:raise ValueError('Sequence encoder contract changed')
        vector=self.n.normalized(result['vectors'][0])
        if len(vector)!=expected['dimensions']:raise ValueError('Invalid sequence dimensions')
        provenance=self.execution_provenance(result)
        payload={**provenance,'value':'Ordered sampled video embedding; no generated caption or continuous motion claim','level':'L1',
            'predicate':'sampled_video_sequence_embedding','coverage':'ordered_sampled_frames','epistemic_state':'encoded_visual_evidence',
            'start_seconds':stamps[0],'end_seconds':stamps[-1],'timestamps':stamps,'sampling':p['sampling'],'producer':expected,
            'evidence_ids':['sha256:'+hashlib.sha256(base64.b64decode(f.jpeg)).hexdigest() for f in body.frames]}
        report={'purpose':'sampled_video_sequence','asset_id':p['asset_id'],'revision':p['revision'],'coverage':'ordered_sampled_frames',
            'frame_timestamps':stamps,'space':expected,'elapsed_ms':result.get('elapsed_ms'),'persistent_media_bytes':0,
            'model_timing':result.get('_bridge_model_timing'),**provenance}
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not authorized(db):raise ValueError('Sequence authorization changed')
            self.n.retrieval._write(db,key+':sequence',p['asset_id'],p['revision'],json.dumps(expected,sort_keys=True),'L1','apple_photos',payload,vector)
            db.execute("UPDATE media_analysis SET state='completed',result=?,error=NULL,updated=? WHERE key=?",(json.dumps(report),time.time(),key))
        return report

    async def encode(self,key,p,body):
        import asyncio
        began=time.perf_counter()
        result=await self.encode_frames(key,p['space'],[f.jpeg for f in body.frames])
        if result['space']!=p['space'] or len(result['vectors'])!=len(body.frames):raise ValueError('Encoder space or coverage changed')
        provenance=self.execution_provenance(result)
        if p.get('shared_source_evidence'):provenance['shared_source_evidence']=p['shared_source_evidence']
        evidence=await asyncio.to_thread(measure_frames,body.frames)
        space=json.dumps(result['space'],sort_keys=True);records=[]
        for i,(frame,vector) in enumerate(zip(body.frames,result['vectors'])):
            vector=self.n.normalized(vector)
            if len(vector)!=result['space']['dimensions']:raise ValueError('Invalid dimensions')
            payload={**provenance,'value':'Direct visual evidence; no generated description','level':'L3','start_seconds':frame.actual_seconds,'end_seconds':frame.actual_seconds,'coverage':'sampled_frames','epistemic_state':'observed','representation':'fast','evidence_ids':['sha256:'+hashlib.sha256(base64.b64decode(frame.jpeg)).hexdigest()],'sampling':p['sampling'],'producer':result['space']}
            records.append({'id':key+':visual:'+str(i),'asset_id':p['asset_id'],'revision':p['revision'],'level':'L3','provider':'apple_photos','payload':payload,'vector':vector})
        # Authorize the final commit again; cancelled/stale/revoked jobs cannot publish vectors.
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            valid=db.execute('SELECT 1 FROM media_analysis m JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision JOIN native_jobs j ON j.key=m.key JOIN media_agents agent ON agent.id=j.agent_id AND agent.revoked=0 WHERE m.key=? AND m.state="running"',(key,)).fetchone()
            if not valid:raise ValueError('Job no longer authorized')
            if p.get('shared_source_evidence') and not self.n.acquisition.shared_visual_allowed(db,key,p):
                raise ValueError('Shared window authorization changed before publication')
            for record in records:self.n.retrieval._write(db,record['id'],record['asset_id'],record['revision'],space,'L3','apple_photos',record['payload'],record['vector'])
            quality_report={'evidence':evidence,'assessment':'sampled_window_only'} if p['sampling'].get('temporal_depth') else self.quality.persist(db,key,p,evidence)
            report={'quality':quality_report,'asset_id':p['asset_id'],'revision':p['revision'],'purpose':'direct_perception','space':result['space'],'frame_timestamps':[f.actual_seconds for f in body.frames],'metrics':{'encoding_and_transport_ms':(time.perf_counter()-began)*1000,'persistent_media_bytes':0},'qwen_invoked':False,'batch_receipt':result.get('batch_receipt'),**provenance,'retrieval':'durable_vector_outbox','coverage':'sampled representations; no continuous temporal claims'}
            db.execute('UPDATE media_analysis SET state="completed",result=?,error=NULL,updated=? WHERE key=?',(json.dumps(report),time.time(),key))
        if not p['sampling'].get('temporal_depth'):
            self.previews.put(p['asset_id'],p['revision'],body.frames)
        with self.r.db() as db:policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
        if policy.get('concept_tags',True):
            try:
                tags=await asyncio.to_thread(self.n.tags.classify,len(records),True,[r['id'] for r in records])
                report['concept_tags']={'state':'candidate_tags_indexed','vectors':tags['vectors_scored'],'vocabulary_cache_hit':tags['vocabulary_cache_hit'],'total_ms':tags['total_ms'],'review_required':True}
            except Exception:report['concept_tags']={'state':'unavailable','reason':'Visual vectors preserved; compatible concept encoding pending'}
            with self.r.db() as db:db.execute('UPDATE media_analysis SET result=? WHERE key=? AND state="completed"',(json.dumps(report),key))
        return report
    def evidence_projection(self,db,assets):
        """Bounded live evidence for shared cards, independent of the background sweep."""
        ids=list(dict.fromkeys(a['asset_id'] for a in assets if a.get('source')=='apple_photos'))
        if not ids:return {}
        marks=','.join('?' for _ in ids)
        authorized={(a,r) for a,r in db.execute("""SELECT DISTINCT a.id,a.revision FROM media_assets a
            JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
            JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE a.id IN ("""+marks+")",ids)}
        counts={}
        for a,r,kind,total,synced in db.execute("""SELECT r.asset_id,r.revision,CASE
            WHEN r.level='L0' AND json_extract(r.payload,'$.predicate')='sampled_video_description' THEN 'L0'
            WHEN r.level='L1' AND json_extract(r.payload,'$.predicate')='sampled_interval_description' THEN 'L1'
            WHEN r.level='L2' AND json_extract(r.payload,'$.predicate')='sampled_visual_change' THEN 'L2'
            WHEN r.level='L3' AND r.id LIKE '%:visual:%' THEN 'L3_visual'
            WHEN r.level='L3' AND json_extract(r.payload,'$.predicate')='visible_frame_description' THEN 'L3_text'
            WHEN r.level='L1' AND json_extract(r.payload,'$.predicate')='sampled_video_sequence_embedding' THEN 'video_sequence'
            ELSE 'other' END,count(*),sum(CASE WHEN r.synced=1 THEN 1 ELSE 0 END)
            FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision
            LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.vector IS NOT NULL AND coalesce(c.active,1)=1
            AND r.asset_id IN ("""+marks+") GROUP BY 1,2,3",ids):
            counts.setdefault((a,r),{})[kind]={'vectors':total,'synced':synced}
        states={}
        for table,kind in [('motion_probe_jobs','motion'),('video_sequence_jobs','sequence')]:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():continue
            for a,r,state in db.execute("SELECT asset_id,revision,state FROM "+table+" WHERE asset_id IN ("+marks+")",ids):
                states.setdefault((a,r),{})[kind]=state
        snapshots={}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='intelligence_manifest'").fetchone():
            for a,r,checked,raw in db.execute("SELECT asset_id,revision,checked,payload FROM intelligence_manifest WHERE asset_id IN ("+marks+")",ids):
                if (a,r) in authorized:
                    value=json.loads(raw)
                    snapshots[(a,r)]={'checked_at':checked,'temporal':value.get('temporal',{})}
        result={}
        for a,r in authorized:
            evidence=counts.get((a,r),{});job=states.get((a,r),{})
            fields={k:evidence.get(k,{'vectors':0,'synced':0}) for k in ('L0','L1','L2','L3_visual','L3_text','video_sequence')}
            result[(a,r)]={'revision':r,'basis':'current_revision_vector_presence','layers':fields,
                'sequence_state':'available' if fields['video_sequence']['vectors'] else job.get('sequence','pending' if self.video_capable else 'encoder_not_commissioned'),
                'motion_state':job.get('motion','pending'),'continuous_motion':'not_verified',
                'manifest_snapshot':snapshots.get((a,r))}
        return result

    def enrich_cards(self,assets):
        if not assets:return assets
        ids=[a['asset_id'] for a in assets];marks=','.join('?' for _ in ids);context={}
        with self.r.db() as db:
            rows=db.execute('SELECT r.asset_id,r.payload FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.asset_id IN ('+marks+') AND coalesce(c.active,1)=1 AND (r.level="L0" OR r.id LIKE "concepts:%") ORDER BY r.rowid DESC LIMIT 1000',ids).fetchall()
            for asset in assets:
                if asset.get('source')!='apple_photos':continue
                aid,revision=asset['asset_id'],asset['revision']
                # Current-revision evidence, including reports whose indexing failed.
                try:proposal=propose(db,aid,revision,VOCABULARY_VERSION,project)
                except (ValueError,LookupError):
                    context[aid]={'description':None,'concept_candidates':[],'description_state':'source_unavailable'}
                    continue
                context[aid]={**display_context(db,aid,revision),'concept_candidates':[],
                              'operator_context':proposal['operator_context']}
                context[aid]['hydration']=hydration_status(db,aid,revision,context[aid])
                context[aid]['related_assets']=self.n.production.visual_neighbors(db,aid,revision)
                context[aid]['hydration']['fields']['cross_asset_relationships']=context[aid]['related_assets']['state']
                # Operator-attested context stays separate from sampled visual metadata.
            intelligence=self.evidence_projection(db,assets)
            metadata=db.execute("SELECT n.asset_id,n.payload FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 JOIN media_assets a ON a.id=n.asset_id AND a.revision=json_extract(n.payload,'$.revision') WHERE n.asset_id IN ("+marks+')',ids).fetchall()
        with self.r.db() as db:jobs=db.execute("SELECT m.asset_id,m.state FROM media_analysis m JOIN native_jobs j ON j.key=m.key JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision WHERE m.asset_id IN ("+marks+") AND json_extract(j.payload,'$.purpose')='perception' AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0 AND json_extract(j.payload,'$.sampling.video_sequence') IS NULL AND json_extract(j.payload,'$.sampling.temporal_depth') IS NULL ORDER BY m.updated DESC LIMIT 200",ids).fetchall()
        states={}
        for asset,state in jobs:states.setdefault(asset,state)
        for asset,payload in rows:
            value=json.loads(payload);c=context.setdefault(asset,{'description':None,'concept_candidates':[]})
            if 'description_state' not in c and value.get('level')=='L0' and value.get('coverage') not in ('metadata_only','source_metadata','poster_only') and not c['description']:c['description']=value.get('value')
            for candidate in value.get('candidates',[])[:3]:
                if candidate['label'] not in c['concept_candidates']:c['concept_candidates'].append(candidate['label'])
        metadata={a:json.loads(p) for a,p in metadata}
        prepared=self.n.prepared.states_for(assets)
        for asset in assets:
            asset['context']=context.get(asset['asset_id'],{'description':None,'concept_candidates':[]})
            projection=intelligence.get((asset['asset_id'],asset['revision']))
            if projection is not None:asset['context']['intelligence']=projection
            if asset['asset_id'] in prepared:
                asset['presentation']=prepared[asset['asset_id']]
                hydration=asset['context'].setdefault('hydration',{})
                hydration.setdefault('fields',{}).update({k+'_preparation':v for k,v in asset['presentation'].items()})
            asset['duration']=metadata.get(asset['asset_id'],{}).get('duration',asset.get('duration',0))
            asset['capture_kind']=metadata.get(asset['asset_id'],{}).get('capture_kind','unknown')
            asset['perception_state']=states.get(asset['asset_id'],'deferred screen media' if asset['capture_kind'] in ('screenshot','screen_recording') else 'still image deferred' if asset.get('media_type')=='image' else 'not yet indexed')
        return assets
    def interactive_query(self,query):
        # An accepted inference is never preempted. Wait briefly only for the
        # explicit busy refusal, not arbitrary server errors or unknown outcomes.
        began=time.monotonic()
        self.query_metrics.value={'cache_hit':False,'admission_wait_ms':0.,'encoder_http_ms':0.,'encoder_attempts':0,'coalesced_wait_ms':0.}
        if os.getenv('MEDIA_QUERY_CACHE','0')!='1':
            with self.encoder_admission.foreground():result=self._interactive_query(query)
        else:
            # Validate the live space before every cache lookup; never persist
            # query strings, embeddings or ranked results.
            if not isinstance(query,str) or not query.strip() or len(query)>1000:raise ValueError('Invalid query')
            space=self.call('/space')
            if not isinstance(space,dict) or space.get('modality')!='shared_text_visual' or space.get('prompt_version')!='search-query-v1-media-unprefixed' or type(space.get('dimensions')) is not int or not 1<=space['dimensions']<=4096:raise ValueError('Invalid query space')
            identity=(hashlib.sha256(query.encode()).hexdigest(),json.dumps(space,sort_keys=True))
            def cached():
                with self.query_cache_lock:
                    item=self.query_cache.get(identity)
                    if item is None:return None
                    if time.monotonic()-item[0]>600:
                        self.query_cache.pop(identity,None);return None
                    self.query_cache.move_to_end(identity)
                    return {'space':dict(space),'vectors':[list(item[1])]}
            result=cached()
            if result is not None:self.query_metrics.value['cache_hit']=True
            else:
                stripe=self.query_flights[int(identity[0][:8],16)%len(self.query_flights)]
                waited=not stripe.acquire(blocking=False)
                if waited:
                    wait_started=time.perf_counter()
                    if not stripe.acquire(timeout=210):raise TimeoutError('Query coalescing deadline exceeded')
                    self.query_metrics.value['coalesced_wait_ms']=(time.perf_counter()-wait_started)*1000
                try:
                    # A waiting caller must not reuse a vector after a model cutover.
                    if waited and self.call('/space')!=space:raise ValueError('Query space changed while waiting')
                    result=cached()
                    if result is not None:self.query_metrics.value['cache_hit']=True
                    else:
                        with self.encoder_admission.foreground():
                            result=self._interactive_query(query)
                            if result.get('space')!=space or len(result.get('vectors',[]))!=1:raise ValueError('Query space changed')
                            vector=self.n.normalized(result['vectors'][0])
                            if len(vector)!=space['dimensions']:raise ValueError('Invalid query dimensions')
                            with self.query_cache_lock:
                                self.query_cache[identity]=(time.monotonic(),tuple(vector))
                                self.query_cache.move_to_end(identity)
                                while len(self.query_cache)>64:self.query_cache.popitem(last=False)
                            result={'space':space,'vectors':[vector]}
                finally:stripe.release()
        self.query_metrics.value['query_ms']=(time.monotonic()-began)*1000
        return result

    def _interactive_query(self,query):
        deadline=time.monotonic()+75
        while True:
            try:return self.call('/query',{'query':query})
            except HTTPError as error:
                if error.code!=503:raise
                try:detail=json.loads(error.read(4096))
                except (ValueError,OSError):raise error
                finally:error.close()
                if not isinstance(detail,dict) or detail.get('error')!='Local encoder busy' or time.monotonic()>=deadline:raise error
                time.sleep(min(2,max(0,deadline-time.monotonic())))

    def search_sequences(self,query,orientation=None):
        """Explicit operator-only query against the ordered-sequence namespace.

        Relevance is experimental. Never fuse scores with still-frame results or
        treat an encoded sequence as a caption or proof of continuous motion.
        """
        if os.getenv('MEDIA_VIDEO_SEQUENCES','0')!='1' or not self.video_capable:raise ValueError('Video sequence retrieval not commissioned')
        if not isinstance(query,str) or not query.strip() or len(query)>1000:raise ValueError('Invalid query')
        if orientation not in (None,'portrait','landscape','square'):raise ValueError('Invalid orientation')
        began=time.perf_counter()
        with self.n.retrieval.governor.interactive():
            result=self.interactive_query(query)
            source=result['space']
            if source.get('modality')!='shared_text_visual' or source.get('prompt_version')!='search-query-v1-media-unprefixed':raise ValueError('Query embedding contract changed')
            if len(result.get('vectors',[]))!=1:raise ValueError('Invalid query result')
            vector=self.n.normalized(result['vectors'][0])
            if len(vector)!=source.get('dimensions'):raise ValueError('Invalid query dimensions')
            expected={**source,'modality':'sampled_video_sequence','prompt_version':'ordered-three-frame-video-v1'}
            space=json.dumps(expected,sort_keys=True)
            filters={'provider':'apple_photos','level':'L1','media_type':'video'}
            if orientation:filters['orientation']=orientation
            reply=self.n.retrieval.search(space,vector,'',20,filters,'operator')
        # Defend against stale backend points and revoked/current-revision changes.
        with self.r.db() as db:
            matches=[]
            for match in reply['matches']:
                if match.get('observation',{}).get('predicate')!='sampled_video_sequence_embedding':continue
                if not db.execute("""SELECT 1 FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision
                    JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
                    JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 LEFT JOIN context_nodes c ON c.node_id=r.id
                    WHERE r.id=? AND r.asset_id=? AND r.revision=? AND r.space=? AND r.vector IS NOT NULL AND coalesce(c.active,1)=1""",
                    (match['node_id'],match['asset_id'],match['revision'],space)).fetchone():continue
                matches.append(match)
        return {**reply,'matches':matches,'candidates':{**reply.get('candidates',{}),'returned':len(matches)},'space':expected,
            'query_space':source,'coverage':'ordered_sampled_frames','relevance_validated':False,
            'metrics':{'total_ms':(time.perf_counter()-began)*1000,**getattr(self.query_metrics,'value',{})},'latency_target_verified':False}

    def search_available(self,query,media_type=None):
        """One bounded foreground attempt; never wait behind active inference."""
        began=time.perf_counter()
        with self.n.retrieval.governor.interactive(), self.encoder_admission.foreground():
            with self.encoder_admission.acquire(timeout=.05):
                result=self._call('/query',{'query':query})
        space=result.get('space',{})
        if space.get('modality')!='shared_text_visual' or space.get('prompt_version')!='search-query-v1-media-unprefixed':raise ValueError('Query embedding contract changed')
        if len(result.get('vectors',[]))!=1:raise ValueError('Invalid query result')
        vector=self.n.normalized(result['vectors'][0])
        if len(vector)!=space.get('dimensions'):raise ValueError('Invalid query dimensions')
        encoded=(time.perf_counter()-began)*1000
        reply=self.n.retrieval.search(json.dumps(space,sort_keys=True),vector,'',20,{'media_type':media_type} if media_type else {},'operator')
        return {**reply,'space':space,'metrics':{'query_ms':encoded,'total_ms':(time.perf_counter()-began)*1000}}

    def search(self,query,audience='operator',orientation=None,media_type=None):
        began=time.perf_counter()
        with self.n.retrieval.governor.interactive():result=self.interactive_query(query)
        space=json.dumps(result['space'],sort_keys=True)
        vector=self.n.normalized(result['vectors'][0])
        filters={k:v for k,v in {'orientation':orientation,'media_type':media_type}.items() if v}
        if orientation not in (None,'portrait','landscape','square'):raise ValueError('Invalid orientation')
        reply=self.n.retrieval.search(space,vector,'',20,filters,audience)
        return {**reply,'space':result['space'],'metrics':{'total_ms':(time.perf_counter()-began)*1000,**getattr(self.query_metrics,'value',{})},'latency_target_verified':False}

def install(app,perception,require_auth):
    def preview_asset(asset_id,revision):
        asset=perception.r.get(asset_id)
        if asset['revision']!=revision:raise ValueError('Source revision changed')
        with perception.r.db() as db:
            if not db.execute("SELECT 1 FROM native_assets n JOIN media_agents a ON a.id=n.agent_id AND a.revoked=0 WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=?",(asset_id,revision)).fetchone():raise ValueError('Authorized source unavailable')
        return asset
    @app.get('/api/media/card-context')
    def card_context(req:WebRequest,asset_ids:str):
        require_auth(req)
        ids=asset_ids.split(',')
        if len(ids)>16 or any(len(x) not in (32,64) or any(c not in '0123456789abcdef' for c in x) for x in ids):raise HTTPException(422,'Invalid bounded asset list')
        try:assets=perception.enrich_cards([perception.r.get(x) for x in dict.fromkeys(ids)])
        except ValueError:raise HTTPException(404,'Asset unavailable')
        from fastapi.responses import JSONResponse
        return JSONResponse({'assets':[{k:a[k] for k in ('asset_id','revision','context','perception_state','duration','filename','source','media_type','geometry') if k in a} for a in assets]},headers={'Cache-Control':'no-store'})
    @app.get('/api/assets/{asset_id}/preview-frames')
    def frames(req:WebRequest,asset_id:str,revision:str):
        require_auth(req)
        try:
            asset=perception.enrich_cards([preview_asset(asset_id,revision)])[0]
            values=perception.previews.get(asset_id,revision,0,86400)
            from fastapi.responses import JSONResponse
            return JSONResponse({'asset':asset,'frames':[{'seconds':f['seconds'],'jpeg':base64.b64encode(f['jpeg']).decode()} for f in values],'kind':'sampled_preview','continuous_video':False},headers={'Cache-Control':'no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/assets/{asset_id}/preview-frames')
    async def acquire_frames(req:WebRequest,asset_id:str,revision:str):
        require_auth(req)
        try:preview_asset(asset_id,revision)
        except ValueError as error:raise HTTPException(409,str(error))
        if perception.n.prepared.managed(asset_id,revision):raise HTTPException(409,'Frame preview is managed by background preparation')
        with perception.r.db() as db:
            if not db.execute('SELECT 1 FROM native_assets n JOIN media_agents a ON a.id=n.agent_id AND a.revoked=0 AND a.last_seen>? WHERE n.asset_id=?',(time.time()-45,asset_id)).fetchone():raise HTTPException(409,'Source agent is offline')
        try:
            return await perception.n.analyze(asset_id,purpose='perception',browser_only=True)
        except ValueError as error:raise HTTPException(429,str(error),headers={'Retry-After':'10'})
    @app.post('/api/assets/{asset_id}/perceive')
    async def perceive(req:WebRequest,asset_id:str):
        require_auth(req)
        try:return await perception.n.analyze(asset_id,purpose='perception')
        except (ValueError,OSError) as error:raise HTTPException(503,'Direct encoder/source unavailable')
    @app.get('/api/media/search/video-sequence')
    async def search_sequences(req:WebRequest,query:str,orientation:str|None=None):
        require_auth(req)
        try:return await asyncio.to_thread(perception.search_sequences,query,orientation)
        except (ValueError,OSError):raise HTTPException(503,'Sampled video retrieval unavailable')
    @app.get('/api/media/search/visual')
    async def search(req:WebRequest,query:str,orientation:str|None=None,media_type:str|None=None):
        import asyncio
        require_auth(req)
        try:return await asyncio.to_thread(perception.search,query,'operator',orientation,media_type)
        except (ValueError,OSError):raise HTTPException(503,'Direct visual retrieval unavailable')
