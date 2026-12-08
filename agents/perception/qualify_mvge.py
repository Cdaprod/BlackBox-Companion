"""Qualify MLX against real, already-authorized prepared frames, locally only.

No media or vectors are written to disk or emitted in the report. An explicit
receipt records numerical equivalence, not proof of retrieval relevance.
"""
import base64,io,json,os,sys,time,math
from pathlib import Path
from dataclasses import asdict
from benchmark_mvge import ROOT,SITE,MODEL,bridge,api,active,pressure,reference,fixture

RECEIPT=ROOT/".runtime/mvge-mlx-benchmark/qualification.json"

def existing_frames():
    return bridge("""import os,sqlite3,json
db=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
db.execute('attach database ? as prep',('file:'+os.path.join(os.path.dirname(os.environ['INVENTORY_DB']),'prepared-media.sqlite3')+'?mode=ro',))
rows=db.execute('''select p.data from prep.prepared p join media_assets a on a.id=p.asset and a.revision=p.revision
join native_assets n on n.asset_id=p.asset and n.agent_id=p.owner and json_extract(n.payload,'$.revision')=p.revision
join media_agents g on g.id=n.agent_id and g.revoked=0
where p.state='ready' and p.kind='frames' and p.bytes>0 and json_extract(n.payload,'$.media_type')='video'
order by a.id limit 6''').fetchall()
out=[json.loads(r[0])[1]['jpeg'] for r in rows if len(json.loads(r[0]))>=3]
print(json.dumps(out))
""")

def sequence_reference(frames):
    return bridge("""import os,json,sys,urllib.request,time
data=json.load(sys.stdin)
req=urllib.request.Request(os.environ['PERCEPTION_URL'].rstrip('/')+'/video-sequence',data=json.dumps(data).encode(),headers={'Authorization':'Bearer '+os.environ['PERCEPTION_TOKEN'],'Content-Type':'application/json'})
result=json.load(urllib.request.urlopen(req,timeout=180))
print(json.dumps({'space':result['space'],'vector':result['vectors'][0]}))
""",{"frames":frames,"timestamps":[1.0,2.0,3.0]},timeout=200)

def main():
    sys.path.insert(0,str(SITE));os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
    from PIL import Image
    from mlx_provider import MLXGemmaProvider,CANONICAL,EXECUTION
    import numpy as np
    # Reuse pre-existing derivatives only, never request new Photos authorization.
    frames=existing_frames()
    if len(frames)!=6:raise RuntimeError("Six current authorized prepared samples required")
    status=api("/api/media/index/performance")
    if status.get("maintenance") is not False:raise RuntimeError("Already in maintenance")
    paused=False
    try:
        paused=True;assert api("/api/media/index/maintenance?enabled=true",True)["maintenance"]
        deadline=time.monotonic()+240
        while True:
            count=active();print("Draining",count,flush=True)
            if count==0:
                gate=api("/api/media/index/maintenance?enabled=true",True)
                if not gate["active_batches"] and not gate["keyword_busy"]:break
            if time.monotonic()>deadline:raise RuntimeError("Qualification drain deadline")
            time.sleep(5)
        if pressure()!="normal":raise RuntimeError("Normal memory pressure required")
        ref=reference(frames)
        seq=[fixture(i) for i in range(3)]
        sr=sequence_reference(seq)
        if ref["space"]!=asdict(CANONICAL):raise ValueError("Reference space changed")
        print("Reference visual seconds",round(ref["seconds"],3),flush=True)
        if pressure()!="normal":raise RuntimeError("Host pressure changed")
        provider=MLXGemmaProvider(checkpoint=MODEL,require_qualification=False)
        if sr["space"]!=asdict(provider.video_space):raise ValueError("Sequence space changed")
        def images(raw):return [Image.open(io.BytesIO(base64.b64decode(v))).convert("RGB") for v in raw]
        provider.image(images(frames[:1])[0])
        t=time.perf_counter();v=np.asarray(provider.images(images(frames)),dtype=np.float32);elapsed=time.perf_counter()-t
        expected=np.asarray(ref["vectors"],dtype=np.float32)
        q=np.asarray(provider.query("colored geometric rectangles"),dtype=np.float32)
        qcos=float(q@np.asarray(ref["query"],dtype=np.float32))
        scos=float(np.asarray(provider.video(images(seq),[1.,2.,3.]),dtype=np.float32)@np.asarray(sr["vector"],dtype=np.float32))
        vcos=float(np.sum(v*expected,axis=1).min())
        error=float(np.max(np.abs(v-expected)))
        result={"canonical_space":asdict(CANONICAL),"execution":EXECUTION,"real_visual_count":6,
            "min_real_visual_cosine":vcos,"max_abs_error":error,"query_cosine":qcos,"sequence_cosine":scos,
            "visual_seconds":elapsed,"reference_seconds":ref["seconds"],"pressure":pressure(),
            "state":"qualified" if vcos>=.999 and qcos>=.999 and scos>=.999 and error<=.01 and pressure()=="normal" else "rejected"}
        print(json.dumps(result),flush=True)
        if result["state"]!="qualified":raise ValueError("Compatibility qualification failed")
        temp=RECEIPT.with_suffix(".tmp");temp.write_text(json.dumps(result,indent=2));os.chmod(temp,0o600);temp.replace(RECEIPT)
    finally:
        if paused:
            for _ in range(3):
                try:
                    if not api("/api/media/index/maintenance?enabled=false",True)["maintenance"]:
                        print("Production admission restored",flush=True);break
                except Exception:time.sleep(3)
            else:raise RuntimeError("Admission restoration unverified")

if __name__=="__main__":main()
