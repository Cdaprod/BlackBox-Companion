"""Local-only real-frame caption comparison, with a deliberately non-publishing result.

Reference observations are existing inferred captions, not ground truth. The
timestamp-matched prepared JPEG is a different derivative from the original
inference JPEG. Report paired-vs-shuffled text agreement and keep private review
data on the MacBook. Never write observations or retrieval records.
"""
import base64, hashlib, io, json, math, os, sys, time
from pathlib import Path
from statistics import mean
from benchmark_mvge import ROOT, SITE, api, active, pressure, bridge
from benchmark_mvge_semantics import CHECKPOINT, REVISION, bridge_residency

PROMPT="Describe only visible subjects, objects, setting, colors and composition in one concise sentence. Do not infer identity, location, continuous motion or unseen events. No JSON."
OUTPUT=ROOT/".runtime/mvge-mlx-benchmark/real-frame-caption-review.json"

def samples():
    return bridge("""import os,sqlite3,json,hashlib
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
d.execute('attach database ? as prep',('file:'+os.path.join(os.path.dirname(os.environ['INVENTORY_DB']),'prepared-media.sqlite3')+'?mode=ro',))
rows=d.execute('''select p.asset,p.revision,p.data,s.start,s.payload,r.id
from prep.prepared p join media_assets a on a.id=p.asset and a.revision=p.revision
join native_assets n on n.asset_id=p.asset and n.agent_id=p.owner and json_extract(n.payload,'$.revision')=p.revision
join media_agents g on g.id=p.owner and g.revoked=0
join semantic_observations s on s.asset_id=p.asset and json_extract(s.payload,'$.content_revision')=p.revision
join media_analysis m on m.key=s.analysis_key and m.state='completed'
join native_jobs j on j.key=m.key and j.agent_id=p.owner and n.local_id=json_extract(j.payload,'$.local_identifier')
join retrieval_records r on r.asset_id=p.asset and r.revision=p.revision and r.vector is not null
and json_extract(r.payload,'$.analysis_key')=s.analysis_key and json_extract(r.payload,'$.predicate')='visible_frame_description'
and json_extract(r.payload,'$.start_seconds')=s.start and json_extract(r.payload,'$.value')=json_extract(s.payload,'$.value')
left join context_nodes c on c.node_id=r.id
where p.kind='frames' and p.state='ready' and p.bytes>0 and coalesce(c.active,1)=1
and json_extract(n.payload,'$.media_type')='video' and json_extract(s.payload,'$.predicate')='visible_frame_description'
order by p.asset,s.start,r.id limit 2000''').fetchall()
items=[]
seen=set()
for asset,revision,data,stamp,payload,rid in rows:
 if asset in seen:continue
 f=next((f for f in json.loads(data) if abs(f['seconds']-stamp)<.001),None)
 if f is None:continue
 seen.add(asset)
 o=json.loads(payload)
 items.append(dict(asset=asset,revision=revision,seconds=f['seconds'],jpeg=f['jpeg'],reference=o['value'],reference_id=rid,reference_producer=o['producer']))
 if len(items)==24:break
print(json.dumps(items))
""",timeout=45)

def text_agreement(items):
    return bridge("""import os,sqlite3,json,sys,urllib.request,math
items=json.load(sys.stdin)
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
spaces=d.execute("select distinct space from retrieval_records where vector is not null and json_extract(payload,'$.predicate')='visible_frame_description'").fetchall()
if len(spaces)!=1:raise ValueError('Ambiguous text space')
space=json.loads(spaces[0][0])
# Use the same installed local text encoder, not the visual query space.
base=os.getenv('OLLAMA_URL','http://ollama:11434').rstrip('/')
def request(path,body):
 r=urllib.request.Request(base+path,data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})
 return json.load(urllib.request.urlopen(r,timeout=40))
show=request('/api/show',{'model':space['model']})
# The tag digest is checked against the actual local model list.
tags=json.load(urllib.request.urlopen(base+'/api/tags',timeout=10))
if not any(m.get('name')==space['model'] and m.get('digest','').removeprefix('sha256:')==space['digest'] for m in tags.get('models',[])):
 raise ValueError('Text embedding digest changed')
texts=[x['candidate'] for x in items]+[x['reference'] for x in items]
v=request('/api/embed',{'model':space['model'],'input':texts,'truncate':False})['embeddings']
if len(v)!=len(texts) or any(len(row)!=space['dimensions'] for row in v):raise ValueError('Embedding contract')
def norm(row):
 n=math.sqrt(sum(x*x for x in row))
 if not math.isfinite(n) or n<=0:raise ValueError('Invalid vector')
 return [x/n for x in row]
v=list(map(norm,v));n=len(items)
scores=[[sum(a*b for a,b in zip(v[i],v[n+j])) for j in range(n)] for i in range(n)]
print(json.dumps({'paired':[scores[i][i] for i in range(n)],'shuffled':[scores[i][j] for i in range(n) for j in range(n) if i!=j],
 'top1':sum(max(range(n),key=lambda j:scores[i][j])==i for i in range(n)), 'space':space}))
""",[{k:v for k,v in x.items() if k in ('candidate','reference')} for x in items],timeout=90)

def main():
    if api('/api/media/index/performance').get('maintenance') is not False:raise RuntimeError('Maintenance unavailable')
    paused=False
    try:
        paused=True;assert api('/api/media/index/maintenance?enabled=true',True)['maintenance']
        deadline=time.monotonic()+180
        while True:
            count=active()
            gate=api('/api/media/index/maintenance?enabled=true',True)
            print('Drain',count,flush=True)
            if count==0 and not gate['active_batches'] and not gate['keyword_busy']:break
            if time.monotonic()>deadline:raise RuntimeError('Drain deadline')
            time.sleep(5)
        for _ in range(20):
            if pressure()=='normal' and bridge_residency()==0:break
            time.sleep(4)
        else:raise RuntimeError('Insufficient available memory')
        items=samples()
        if len(items)<12:raise RuntimeError('Insufficient matched current samples')
        sys.path.insert(0,str(SITE));os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
        import mlx.core as mx
        from mlx_vlm import load,generate
        from mlx_vlm.generate import batch_generate
        from mlx_vlm.prompt_utils import apply_chat_template
        from PIL import Image
        mx.set_memory_limit(3*1024**3);mx.set_cache_limit(256*1024**2)
        model,processor=load(str(CHECKPOINT),trust_remote_code=False)
        if pressure()!='normal':raise RuntimeError('Memory pressure')
        def image(x):return Image.open(io.BytesIO(base64.b64decode(x['jpeg'],validate=True))).convert('RGB')
        from PIL import Image as PILImage
        prompt=apply_chat_template(processor,model.config,PROMPT,num_images=1,enable_thinking=False)
        generate(model,processor,prompt,image=[PILImage.new('RGB',(256,256),'gray')],max_tokens=32,temperature=0)
        elapsed=0.;valid=[]
        for start in range(0,len(items),6):
            batch=items[start:start+6]
            if pressure()!='normal':raise RuntimeError('Memory pressure changed')
            t=time.perf_counter()
            result=batch_generate(model,processor,images=[image(x) for x in batch],prompts=[PROMPT]*len(batch),max_tokens=64,greedy_sampling=True,group_by_shape=True)
            elapsed+=time.perf_counter()-t
            if len(result.texts)!=len(batch):raise ValueError('Incomplete caption batch')
            for x,caption in zip(batch,result.texts):
                caption=caption.strip()
                raw=base64.b64decode(x.pop('jpeg'),validate=True)
                x['derivative_sha256']=hashlib.sha256(raw).hexdigest()
                x['candidate']=caption
                x['review_state']='unreviewed'
                x['structural_valid']=bool(5<=len(caption.split())<=60 and len(caption)<=400 and '\n' not in caption and not caption.startswith(('{','[','```')))
                if x['structural_valid']:valid.append(x)
            print('Real sample batch',len(batch),'structurally valid so far',len(valid),flush=True)
        # Release model before comparison using the existing text embedding service.
        del model,processor,result
        import gc
        gc.collect();mx.clear_cache()
        if len(valid)<12:raise RuntimeError('Insufficient valid caption candidates')
        score=text_agreement(valid)
        for x,v in zip(valid,score['paired']):x['reference_cosine']=v
        report={'state':'review_required','checkpoint':REVISION,'sample_count':len(items),'valid':len(valid),
            'caption_seconds':elapsed,'candidate_captions_per_hour':round(len(valid)*3600/elapsed),
            'mean_paired_cosine':mean(score['paired']),'mean_shuffled_cosine':mean(score['shuffled']),
            'matched_top1':score['top1'],'comparison_space':score['space'],
            'limitations':'Timestamp-matched derivative; inferred reference is not human ground truth. No production writes.'}
        temp=OUTPUT.with_suffix('.tmp');temp.write_text(json.dumps({'report':report,'items':items},indent=2));os.chmod(temp,0o600);temp.replace(OUTPUT)
        print(json.dumps(report),flush=True)
    finally:
        if paused:
            for _ in range(3):
                try:
                    if not api('/api/media/index/maintenance?enabled=false',True)['maintenance']:
                        print('Production admission restored',flush=True);break
                except Exception:time.sleep(3)
            else:raise RuntimeError('Admission restoration unverified')

if __name__=='__main__':main()
