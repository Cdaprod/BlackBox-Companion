"""Direct frame indexing using the existing scoped native-job and durable vector outbox."""
import base64,hashlib,json,os,time
from urllib.request import Request,urlopen
from fastapi import HTTPException,Request as WebRequest

try:
    from .quality import Quality,measure_frames
    from .preview_cache import PreviewCache
except ImportError:
    from quality import Quality,measure_frames
    from preview_cache import PreviewCache

class Perception:
    def __init__(self,native):self.n=native;self.r=native.r;self.quality=Quality(self.r);self.previews=PreviewCache()
    def call(self,path,body=None):
        url=os.getenv('PERCEPTION_URL','').rstrip('/');token=os.getenv('PERCEPTION_TOKEN','')
        if not url or len(token)<32:raise ValueError('Direct encoder is not configured')
        request=Request(url+path,data=json.dumps(body).encode() if body is not None else None,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
        with urlopen(request,timeout=30) as response:raw=response.read(100_001)
        if len(raw)>100_000:raise ValueError('Encoder response exceeded limit')
        return json.loads(raw)
    async def encode(self,key,p,body):
        import asyncio
        began=time.perf_counter()
        result=await asyncio.to_thread(self.call,'/images',{'frames':[f.jpeg for f in body.frames]})
        if result['space']!=p['space'] or len(result['vectors'])!=len(body.frames):raise ValueError('Encoder space or coverage changed')
        evidence=await asyncio.to_thread(measure_frames,body.frames)
        space=json.dumps(result['space'],sort_keys=True);records=[]
        for i,(frame,vector) in enumerate(zip(body.frames,result['vectors'])):
            vector=self.n.normalized(vector)
            if len(vector)!=result['space']['dimensions']:raise ValueError('Invalid dimensions')
            payload={'value':'Direct visual evidence; no generated description','level':'L3','start_seconds':frame.actual_seconds,'end_seconds':frame.actual_seconds,'coverage':'sampled_frames','epistemic_state':'observed','representation':'fast','evidence_ids':['sha256:'+hashlib.sha256(base64.b64decode(frame.jpeg)).hexdigest()],'sampling':p['sampling'],'producer':result['space']}
            records.append({'id':key+':visual:'+str(i),'asset_id':p['asset_id'],'revision':p['revision'],'level':'L3','provider':'apple_photos','payload':payload,'vector':vector})
        # Authorize the final commit again; cancelled/stale/revoked jobs cannot publish vectors.
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            valid=db.execute('SELECT 1 FROM media_analysis m JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision JOIN native_jobs j ON j.key=m.key JOIN media_agents agent ON agent.id=j.agent_id AND agent.revoked=0 WHERE m.key=? AND m.state="running"',(key,)).fetchone()
            if not valid:raise ValueError('Job no longer authorized')
            for record in records:self.n.retrieval._write(db,record['id'],record['asset_id'],record['revision'],space,'L3','apple_photos',record['payload'],record['vector'])
            quality_report=self.quality.persist(db,key,p,evidence)
            report={'quality':quality_report,'asset_id':p['asset_id'],'revision':p['revision'],'purpose':'direct_perception','space':result['space'],'frame_timestamps':[f.actual_seconds for f in body.frames],'metrics':{'encoding_and_transport_ms':(time.perf_counter()-began)*1000,'persistent_media_bytes':0},'qwen_invoked':False,'retrieval':'durable_vector_outbox','coverage':'sampled representations; no continuous temporal claims'}
            db.execute('UPDATE media_analysis SET state="completed",result=?,error=NULL,updated=? WHERE key=?',(json.dumps(report),time.time(),key))
        self.previews.put(p['asset_id'],p['revision'],body.frames)
        with self.r.db() as db:policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
        if policy.get('concept_tags',True):
            try:
                tags=await asyncio.to_thread(self.n.tags.classify,len(records),True,[r['id'] for r in records])
                report['concept_tags']={'state':'candidate_tags_indexed','vectors':tags['vectors_scored'],'vocabulary_cache_hit':tags['vocabulary_cache_hit'],'total_ms':tags['total_ms'],'review_required':True}
            except Exception:report['concept_tags']={'state':'unavailable','reason':'Visual vectors preserved; compatible concept encoding pending'}
            with self.r.db() as db:db.execute('UPDATE media_analysis SET result=? WHERE key=? AND state="completed"',(json.dumps(report),key))
        return report
    def search(self,query,audience='operator',orientation=None):
        began=time.perf_counter();result=self.call('/query',{'query':query})
        space=json.dumps(result['space'],sort_keys=True)
        vector=self.n.normalized(result['vectors'][0])
        filters={'orientation':orientation} if orientation else {}
        if orientation not in (None,'portrait','landscape','square'):raise ValueError('Invalid orientation')
        reply=self.n.retrieval.search(space,vector,'',20,filters,audience)
        return {**reply,'space':result['space'],'metrics':{'total_ms':(time.perf_counter()-began)*1000},'latency_target_verified':False}

def install(app,perception,require_auth):
    @app.post('/api/assets/{asset_id}/perceive')
    async def perceive(req:WebRequest,asset_id:str):
        require_auth(req)
        try:return await perception.n.analyze(asset_id,purpose='perception')
        except (ValueError,OSError) as error:raise HTTPException(503,'Direct encoder/source unavailable')
    @app.get('/api/media/search/visual')
    async def search(req:WebRequest,query:str,orientation:str|None=None):
        import asyncio
        require_auth(req)
        try:return await asyncio.to_thread(perception.search,query,'operator',orientation)
        except (ValueError,OSError):raise HTTPException(503,'Direct visual retrieval unavailable')
