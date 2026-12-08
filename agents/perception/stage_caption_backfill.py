"""Bounded local L3 caption + embedding backfill; never publish without integration admission.

Candidate identity binds exact prepared JPEG bytes, timestamp, source owner,
asset revision, model and prompt. Existing text space is verified before embedding.
The stage file is private, idempotent and separate from the canonical index.
"""
import base64,hashlib,io,json,math,os,sqlite3,sys,time
from pathlib import Path
from benchmark_mvge import ROOT,SITE,api,active,pressure,bridge
from benchmark_mvge_semantics import CHECKPOINT,REVISION,bridge_residency
from qualify_frame_captioner import PROMPT

STAGE=ROOT/".runtime/mvge-mlx-benchmark/caption-backfill.sqlite3"
PRODUCER="mlx-community/Qwen3.5-2B-MLX-4bit:"+REVISION
PROMPT_DIGEST=hashlib.sha256(PROMPT.encode()).hexdigest()
VERSION="prepared-independent-frame-v1"
SPACE={"digest":"1b226e2802dbb772b5fc32a58f103ca1804ef7501331012de126ab22f67475ef","dimensions":384,"modality":"text","model":"all-minilm:22m","normalization":"l2","version":1}

# This query is also used after inference to revalidate every candidate source.
SOURCE_QUERY="""select distinct p.owner,p.asset,p.revision,p.data
from prep.prepared p join media_assets a on a.id=p.asset and a.revision=p.revision
join native_assets n on n.asset_id=p.asset and n.agent_id=p.owner and json_extract(n.payload,'$.revision')=p.revision
join media_agents g on g.id=p.owner and g.revoked=0
where p.kind='frames' and p.state='ready' and p.bytes>0
and json_extract(n.payload,'$.media_type')='video'
and (?=1 or coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') not in ('screenshot','screen_recording'))
and not exists(select 1 from semantic_enrichment s where s.asset_id=p.asset and s.revision=p.revision and s.state='stopped')
and not exists(select 1 from temporal_depth_jobs t where t.asset_id=p.asset and t.revision=p.revision and t.kind='understanding' and t.state='stopped')
and not exists(select 1 from retrieval_records r left join context_nodes c on c.node_id=r.id where r.asset_id=p.asset and r.revision=p.revision and r.vector is not null and coalesce(c.active,1)=1 and json_extract(r.payload,'$.predicate')='visible_frame_description')"""

def source_rows(limit,excluded,only=None):
    return bridge("""import os,sqlite3,json,sys
req=json.load(sys.stdin)
db=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
db.execute('attach database ? as prep',('file:'+os.path.join(os.path.dirname(os.environ['INVENTORY_DB']),'prepared-media.sqlite3')+'?mode=ro',))
policy=json.loads(db.execute('select payload from indexing_policy where id=1').fetchone()[0])
if not policy.get('enabled') or not policy.get('semantic_enrichment') or not policy.get('prepared_media'):raise ValueError('Indexing policy does not permit prepared semantic work')
args=[int(policy.get('include_screen_media',False))]
sql=req['query']
if policy.get('asset_ids'):
 sql+=' and p.asset in ('+','.join('?' for _ in policy['asset_ids'])+')';args.extend(policy['asset_ids'])
excluded={tuple(x) for x in req['excluded']}
if req['only'] is not None:
 if not req['only']:print('[]');sys.exit(0)
 sql+=' and p.asset in ('+','.join('?' for _ in req['only'])+')';args.extend(req['only'])
items=[]
for owner,asset,revision,data in db.execute(sql+' order by p.asset,p.owner',args):
 if (owner,asset,revision) in excluded:continue
 frames=json.loads(data)
 if len(frames)!=3:continue
 items.append(dict(owner=owner,asset=asset,revision=revision,frames=frames))
 if len(items)>=req['limit']:break
print(json.dumps(items))
""",{"query":SOURCE_QUERY,"limit":limit,"excluded":excluded,"only":only},timeout=60)

def embed(texts):
    return bridge("""import os,json,urllib.request,sys,math
data=json.load(sys.stdin);s=data['space']
base=os.environ['OLLAMA_URL'].rstrip('/')
tags=json.load(urllib.request.urlopen(base+'/api/tags',timeout=10))
if not any(m.get('name')==s['model'] and m.get('digest','').removeprefix('sha256:')==s['digest'] for m in tags.get('models',[])):raise ValueError('Text model identity changed')
req=urllib.request.Request(base+'/api/embed',data=json.dumps({'model':s['model'],'input':data['texts'],'truncate':False}).encode(),headers={'Content-Type':'application/json'})
v=json.load(urllib.request.urlopen(req,timeout=60))['embeddings']
if len(v)!=len(data['texts']):raise ValueError('Incomplete text batch')
out=[]
for r in v:
 if len(r)!=s['dimensions'] or any(not math.isfinite(x) for x in r):raise ValueError('Invalid vector')
 n=math.sqrt(sum(x*x for x in r))
 if n<=0:raise ValueError('Zero vector')
 out.append([x/n for x in r])
print(json.dumps(out))
""",{"space":SPACE,"texts":texts},timeout=90)

def identity(item,seconds,digest):
    return hashlib.sha256(json.dumps([VERSION,item['owner'],item['asset'],item['revision'],seconds,digest,PRODUCER,PROMPT_DIGEST],separators=(',',':'),allow_nan=False).encode()).hexdigest()

def main():
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets',type=int,choices=range(1,65),default=24)
    parser.add_argument('--batch',type=int,choices=(6,12),default=6)
    args=parser.parse_args()
    os.umask(0o077)
    with sqlite3.connect(STAGE) as db:
        db.execute("""create table if not exists candidates(id text primary key,owner text,asset text,revision text,seconds real,derivative_sha256 text,producer text,prompt_digest text,caption text,space text,vector blob,state text,created real)""")
        excluded=db.execute("select owner,asset,revision from candidates group by owner,asset,revision having count(*)>=3").fetchall()
    os.chmod(STAGE,0o600)
    if api('/api/media/index/performance').get('maintenance') is not False:raise RuntimeError('Maintenance unavailable')
    paused=False;wall=time.perf_counter()
    try:
        paused=True;assert api('/api/media/index/maintenance?enabled=true',True)['maintenance']
        deadline=time.monotonic()+180
        while True:
            count=active();gate=api('/api/media/index/maintenance?enabled=true',True)
            print('Drain',count,flush=True)
            if count==0 and not gate['active_batches'] and not gate['keyword_busy']:break
            if time.monotonic()>deadline:raise RuntimeError('Drain deadline')
            time.sleep(5)
        for _ in range(20):
            if pressure()=='normal' and bridge_residency()==0:break
            time.sleep(4)
        else:raise RuntimeError('Insufficient available memory')
        items=source_rows(args.assets,excluded)
        if not items:print('No uncovered prepared frames',flush=True);return
        sys.path.insert(0,str(SITE));os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
        import mlx.core as mx
        from mlx_vlm import load,generate
        from mlx_vlm.generate import batch_generate
        from mlx_vlm.prompt_utils import apply_chat_template
        from PIL import Image
        mx.set_memory_limit(3*1024**3);mx.set_cache_limit(256*1024**2)
        model,processor=load(str(CHECKPOINT),trust_remote_code=False)
        if pressure()!='normal':raise RuntimeError('Memory pressure')
        formatted=apply_chat_template(processor,model.config,PROMPT,num_images=1,enable_thinking=False)
        generate(model,processor,formatted,image=[Image.new('RGB',(256,256),'gray')],max_tokens=32,temperature=0)
        work=[]
        for x in items:
            stamps=[f['seconds'] for f in x['frames']]
            if any(type(t) not in (float,int) or not math.isfinite(t) or t<0 for t in stamps) or not stamps[0]<stamps[1]<stamps[2]:continue
            for f in x['frames']:
                raw=base64.b64decode(f['jpeg'],validate=True)
                if len(raw)>1_000_000:raise ValueError('Derivative too large')
                with Image.open(io.BytesIO(raw)) as im:
                    if im.format!='JPEG' or max(im.size)>384:raise ValueError('Derivative geometry changed')
                digest=hashlib.sha256(raw).hexdigest()
                work.append((x,f['seconds'],digest,raw))
        candidates=[];elapsed=0.
        for start in range(0,len(work),args.batch):
            if pressure()!='normal':raise RuntimeError('Memory pressure changed')
            batch=work[start:start+args.batch]
            images=[Image.open(io.BytesIO(w[3])).convert('RGB') for w in batch]
            t=time.perf_counter()
            result=batch_generate(model,processor,images=images,prompts=[PROMPT]*len(batch),max_tokens=64,greedy_sampling=True,group_by_shape=True)
            elapsed+=time.perf_counter()-t
            if len(result.texts)!=len(batch):raise ValueError('Incomplete caption batch')
            for (x,stamp,digest,_),caption in zip(batch,result.texts):
                caption=caption.strip()
                if not (5<=len(caption.split())<=60 and len(caption)<=400 and '\n' not in caption and not caption.startswith(('{','[','```'))):continue
                candidates.append((x,stamp,digest,caption))
            print('Frame captions staged in memory',len(candidates),flush=True)
        del model,processor,result
        import gc,struct
        gc.collect();mx.clear_cache()
        if not candidates:raise RuntimeError('No structurally valid captions')
        texts=list(dict.fromkeys(c[3] for c in candidates));t=time.perf_counter()
        by_text={}
        for start in range(0,len(texts),24):
            part=texts[start:start+24]
            by_text.update(zip(part,embed(part)))
        embedding_seconds=time.perf_counter()-t
        # Re-read exact current eligible prepared evidence. No stale/revoked source
        # is allowed even into the review stage after the model returns.
        # Bound revalidation to the exact cohort rather than returning every
        # prepared derivative in the catalog as it grows.
        target_ids=sorted({x['asset'] for x in items})
        current=source_rows(len(items)*2,[],target_ids)
        live={(x['owner'],x['asset'],x['revision'],f['seconds'],hashlib.sha256(base64.b64decode(f['jpeg'],validate=True)).hexdigest()) for x in current for f in x['frames']}
        written=0;assets=set()
        with sqlite3.connect(STAGE) as db:
            for x,stamp,digest,caption in candidates:
                if (x['owner'],x['asset'],x['revision'],stamp,digest) not in live:continue
                vec=by_text[caption]
                key=identity(x,stamp,digest)
                written+=db.execute("insert or ignore into candidates values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (key,x['owner'],x['asset'],x['revision'],stamp,digest,PRODUCER,PROMPT_DIGEST,caption,json.dumps(SPACE,sort_keys=True),struct.pack('<384f',*vec),'review_required',time.time())).rowcount
                assets.add(x['asset'])
            total=db.execute('select count(*) from candidates').fetchone()[0]
        print(json.dumps({'new_candidate_vectors':written,'assets':len(assets),'stage_total':total,
            'caption_seconds':elapsed,'embedding_seconds':embedding_seconds,'wall_seconds':time.perf_counter()-wall,
            'compute_vectors_per_hour':round(written*3600/max(.001,elapsed+embedding_seconds)),
            'batch_size':args.batch,'production_published':0,'state':'review_required'}),flush=True)
    finally:
        if paused:
            for _ in range(3):
                try:
                    if not api('/api/media/index/maintenance?enabled=false',True)['maintenance']:
                        print('Production admission restored',flush=True);break
                except Exception:time.sleep(3)
            else:raise RuntimeError('Admission restoration unverified')
if __name__=='__main__':main()
