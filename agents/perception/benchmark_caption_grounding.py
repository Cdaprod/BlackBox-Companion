"""Read-only, local multimodal caption grounding benchmark.

Compare matching and mismatching images using the installed canonical encoder.
This is a discrimination test, not a human-verified semantic accuracy test.
No caption, image, or vector is emitted into the job output.
"""
import base64,hashlib,json,math,time
from statistics import mean
from benchmark_mvge import bridge,pressure
from commission_mvge import local_encoder
from qualify_frame_captioner import OUTPUT

def current_samples():
    items=json.loads(OUTPUT.read_text())['items']
    specs=[{k:x[k] for k in ('asset','revision','seconds','derivative_sha256')} for x in items]
    frames=bridge("""import os,sqlite3,json,sys,hashlib,base64
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
d.execute('attach database ? as prep',('file:'+os.path.join(os.path.dirname(os.environ['INVENTORY_DB']),'prepared-media.sqlite3')+'?mode=ro',))
out=[]
for x in json.load(sys.stdin):
 rows=d.execute('''SELECT p.data FROM prep.prepared p JOIN media_assets a ON a.id=p.asset AND a.revision=p.revision
 JOIN native_assets n ON n.asset_id=p.asset AND n.agent_id=p.owner AND json_extract(n.payload,'$.revision')=p.revision
 JOIN media_agents g ON g.id=p.owner AND g.revoked=0 WHERE p.asset=? AND p.revision=? AND p.kind='frames' AND p.state='ready' ''',(x['asset'],x['revision'])).fetchall()
 found=None
 for row, in rows:
  for f in json.loads(row):
   if f['seconds']==x['seconds'] and hashlib.sha256(base64.b64decode(f['jpeg'],validate=True)).hexdigest()==x['derivative_sha256']:found=f['jpeg']
 out.append(found)
print(json.dumps(out))
""",specs,timeout=60)
    return [(item,frame) for item,frame in zip(items,frames) if frame and item.get('structural_valid')]

def checked(response,space,count):
    if response['space']!=space or len(response['vectors'])!=count:raise ValueError('Encoder space or batch changed')
    for v in response['vectors']:
        if len(v)!=256 or any(not math.isfinite(x) for x in v) or abs(sum(x*x for x in v)-1)>.002:raise ValueError('Invalid embedding')
    return response['vectors']

def scores(q,images):
    matrix=[[sum(x*y for x,y in zip(a,b)) for b in images] for a in q]
    n=len(matrix)
    paired=[r[i] for i,r in enumerate(matrix)]
    negatives=[v for i,r in enumerate(matrix) for j,v in enumerate(r) if i!=j]
    return {'paired_mean':mean(paired),'mismatched_mean':mean(negatives),
            'top1':sum(max(range(n),key=lambda j:r[j])==i for i,r in enumerate(matrix)),
            'top3':sum(i in sorted(range(n),key=lambda j:r[j],reverse=True)[:3] for i,r in enumerate(matrix)),
            'paired_min':min(paired),'paired_max':max(paired),
            'mismatched_p95':sorted(negatives)[int(.95*(len(negatives)-1))],
            'above_mismatch_p95':sum(v>sorted(negatives)[int(.95*(len(negatives)-1))] for v in paired)}

def main():
    samples=current_samples()
    if len(samples)<16:raise ValueError('Insufficient current matched derivatives')
    health=local_encoder('/health')
    if health.get('state') not in ('ready','busy') or pressure()!='normal':raise RuntimeError('Encoder not ready or memory pressure')
    space=local_encoder('/space')
    caps=local_encoder('/capabilities')
    if space.get('dimensions')!=256 or caps.get('execution',{}).get('engine')!='mlx':raise ValueError('Qualified MLX encoder required')
    # Compare real samples without global maintenance; use small bounded batches.
    start=time.perf_counter();images=[]
    for i in range(0,len(samples),6):
        if pressure()!='normal':raise RuntimeError('Memory pressure')
        batch=[f for _,f in samples[i:i+6]]
        images.extend(checked(local_encoder('/images',{'frames':batch},timeout=90),space,len(batch)))
        print('Grounding frames encoded',len(images),flush=True)
    q=[];ref=[]
    for i,(item,_) in enumerate(samples):
        if pressure()!='normal':raise RuntimeError('Memory pressure')
        q.extend(checked(local_encoder('/query',{'query':item['candidate']},timeout=60),space,1))
        ref.extend(checked(local_encoder('/query',{'query':item['reference']},timeout=60),space,1))
        if (i+1)%6==0:print('Caption and reference query pairs encoded',i+1,flush=True)
    if local_encoder('/space')!=space:raise ValueError('Encoder changed during benchmark')
    report={'samples':len(samples),'candidate':scores(q,images),'reference':scores(ref,images),'seconds':time.perf_counter()-start,
        'limitations':'Same-cohort discrimination, not calibrated accuracy or an admission threshold. No publication.'}
    print(json.dumps(report),flush=True)

if __name__=='__main__':main()
