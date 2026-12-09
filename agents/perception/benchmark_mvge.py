"""Local synthetic-only throughput and numerical parity benchmark.

The production encoder remains untouched. A guarded maintenance interval prevents
concurrent background inference. No real asset, caption, or embedding is exported.
"""
import base64
import ctypes
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
DOCKER="/Applications/Docker.app/Contents/Resources/bin/docker"
CONTAINER="blackbox-companion-blackbox-bridge-1"
REVISION="f9972ac22e696a105c482202646979e33e4b5a1e"
MODEL=Path.home()/".cache/huggingface/hub/models--google--embeddinggemma-2/snapshots"/REVISION
SITE=ROOT/".runtime/mvge-mlx-benchmark/venv/lib/python3.13/site-packages"

def bridge(source, data=None, timeout=60, *, quiet=False):
    return json.loads(subprocess.check_output([DOCKER,"exec","-i",CONTAINER,"python","-c",source],
        input=None if data is None else json.dumps(data),text=True,timeout=timeout,
        stderr=subprocess.PIPE if quiet else None))

def api(path,post=False,*,quiet=False):
    return bridge("""import os,json,urllib.request
r=urllib.request.Request('http://127.0.0.1:8795'+"""+repr(path)+""",headers={'Authorization':'Bearer '+os.environ['BRIDGE_TOKEN']},method="""+repr("POST" if post else "GET")+""")
print(json.dumps(json.load(urllib.request.urlopen(r,timeout=40))))""",quiet=quiet)

def active():
    return bridge("""import os,sqlite3,json,time
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
print(json.dumps(d.execute("select count(*) from media_analysis m join native_jobs j on j.key=m.key where m.state='running' or (m.state='sampling' and j.lease_until>?)",(time.time(),)).fetchone()[0]))""")

def pressure():
    libc=ctypes.CDLL(None,use_errno=True)
    value=ctypes.c_int();size=ctypes.c_size_t(ctypes.sizeof(value))
    if libc.sysctlbyname(b"kern.memorystatus_vm_pressure_level",ctypes.byref(value),ctypes.byref(size),None,0)!=0:
        return "unknown"
    return {1:"normal",2:"warning",4:"critical"}.get(value.value,"unknown")

def fixture(i):
    from PIL import Image,ImageDraw
    im=Image.new("RGB",(640,360),((31*i+45)%256,(67*i+90)%256,(101*i+130)%256))
    draw=ImageDraw.Draw(im)
    for k in range(7):
        x=(83*k+19*i)%540;y=(43*k+11*i)%260
        draw.rectangle((x,y,x+80,y+65),fill=((i*43+k*37)%256,(i*17+k*71)%256,(i*11+k*29)%256))
    buf=io.BytesIO();im.save(buf,format="JPEG",quality=86)
    return base64.b64encode(buf.getvalue()).decode()

def reference(frames):
    return bridge("""import os,json,sys,time,urllib.request
data=json.load(sys.stdin);base=os.environ['PERCEPTION_URL'].rstrip('/')
def request(path,payload=None):
 r=urllib.request.Request(base+path,data=None if payload is None else json.dumps(payload).encode(),headers={'Authorization':'Bearer '+os.environ['PERCEPTION_TOKEN'],'Content-Type':'application/json'})
 return json.load(urllib.request.urlopen(r,timeout=180))
began=time.perf_counter()
result=request('/images',{'frames':data['frames']})
elapsed=time.perf_counter()-began
q=request('/query',{'query':data['query']})
print(json.dumps({'space':result['space'],'vectors':result['vectors'],'seconds':elapsed,'query':q['vectors'][0]}))
""",{"frames":frames,"query":"colored geometric rectangles"},timeout=260)

def local_processor():
    # Transformers 5.27 resolves subprocessors before the MLX processor's
    # legacy hook. Explicitly construct the installed local NumPy adapters.
    from mlx_vlm.models.embedding_gemma2.processing_embedding_gemma2 import EmbeddingGemma2Processor
    config=json.loads((MODEL/"processor_config.json").read_text())
    args=EmbeddingGemma2Processor._get_arguments_from_pretrained(
        MODEL,processor_dict=config,local_files_only=True,trust_remote_code=False)
    return EmbeddingGemma2Processor(*args,chat_template=(MODEL/"chat_template.jinja").read_text(),
        **{k:config[k] for k in ("image_seq_length","audio_seq_length","audio_ms_per_token") if k in config})

def run_mlx(frames,ref):
    import mlx.core as mx
    import numpy as np
    mx.set_memory_limit(3*1024**3)
    mx.set_cache_limit(256*1024**2)
    from PIL import Image
    from mlx_vlm.embedding_loader import load_embedding_model
    from mlx_vlm.models.embedding_gemma2.processing_embedding_gemma2 import EmbeddingGemma2Processor
    from mlx_vlm.utils import load_config
    config=load_config(MODEL);config['audio_config']=None
    t=time.perf_counter()
    model=load_embedding_model(MODEL,config=config,strict=True)
    processor=local_processor()
    print("MLX checkpoint loaded",round(time.perf_counter()-t,3),"seconds; pressure",pressure(),flush=True)
    if pressure()!="normal":raise RuntimeError("Memory pressure changed during loading")
    images=[Image.open(io.BytesIO(base64.b64decode(v))).convert("RGB") for v in frames]
    def norm(out):
        x=out.text_embeds[:,:256].astype(mx.float32)
        x=x/mx.linalg.norm(x,axis=-1,keepdims=True)
        mx.eval(x)
        x=np.asarray(x)
        if x.ndim!=2 or x.shape[1]!=256 or not np.isfinite(x).all():raise ValueError("Invalid vector")
        return x
    def encode(items,budget=None):
        args={} if budget is None else {"max_soft_tokens":budget}
        return norm(model(**processor(images=[[item] for item in items],return_tensors="mlx",**args)))
    # Warm the Metal kernels using a single synthetic frame.
    encode(images[:1])
    prompt=json.loads((MODEL/"config_sentence_transformers.json").read_text())["prompts"]["SearchQuery"]
    inputs=processor.tokenizer([prompt+"colored geometric rectangles"],padding=True,return_tensors="np")
    q=norm(model(**{key:mx.array(value) for key,value in inputs.items()}))[0]
    q_cos=float(np.dot(q,np.asarray(ref["query"],dtype=np.float32)))
    results=[]
    for budget,batch in [(None,6),(None,12),(140,12),(70,12),(70,24)]:
        if pressure()!="normal":break
        start=time.perf_counter();v=encode(images[:batch],budget)
        elapsed=time.perf_counter()-start
        target=np.asarray(ref["vectors"],dtype=np.float32)
        paired=v[:len(target)]
        cos=np.sum(paired*target,axis=1)
        result={"soft_tokens":budget or "default","batch":batch,"seconds":round(elapsed,3),
            "visual_vectors_per_hour":round(batch*3600/elapsed),
            "min_cosine_vs_reference":round(float(cos.min()),7),
            "max_abs_error":round(float(np.max(np.abs(paired-target))),7),
            "query_cosine":round(q_cos,7),"peak_memory_bytes":mx.get_peak_memory(),"pressure":pressure()}
        results.append(result);print(json.dumps(result),flush=True)
        if pressure()!="normal":break
    return results

def main():
    if not MODEL.is_dir() or not SITE.is_dir():raise RuntimeError("Pinned cached checkpoint or isolated runtime absent")
    sys.path.insert(0,str(SITE));os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
    frames=[fixture(i) for i in range(24)]
    if "--preflight" in sys.argv:
        from PIL import Image
        processor=local_processor()
        items=[Image.open(io.BytesIO(base64.b64decode(v))).convert("RGB") for v in frames[:3]]
        x=processor(images=[[item] for item in items],return_tensors="mlx")
        print("Processor",type(processor).__name__,{k:v.shape for k,v in x.items() if hasattr(v,"shape")},flush=True)
        if x["input_ids"].shape[0]!=3:raise ValueError("Media-only inputs not independently batched")
        return
    # Guard the benchmark; preserve the existing enabled policy and job identities.
    status=api("/api/media/index/performance")
    if status.get("maintenance") is not False:raise RuntimeError("Already in maintenance")
    paused=False
    try:
        paused=True
        assert api("/api/media/index/maintenance?enabled=true",True)["maintenance"]
        deadline=time.monotonic()+240
        while True:
            count=active()
            print("Draining",count,flush=True)
            if count==0:
                gate=api("/api/media/index/maintenance?enabled=true",True)
                if not gate["active_batches"] and not gate["keyword_busy"]:break
            if time.monotonic()>deadline:raise RuntimeError("Benchmark drain deadline")
            time.sleep(5)
        if pressure()!="normal":raise RuntimeError("Normal host memory pressure required")
        cache=ROOT/".runtime/mvge-mlx-benchmark/synthetic-reference.json"
        ref=reference(frames[:6])
        cache.write_text(json.dumps(ref))
        print("FP32 reference",json.dumps({"seconds":ref["seconds"],"batch":6,"visual_vectors_per_hour":round(21600/ref["seconds"]),"space":ref["space"]}),flush=True)
        if ref["space"]["revision"]!=REVISION or ref["space"]["dimensions"]!=256:raise RuntimeError("Unexpected baseline space")
        if pressure()!="normal":raise RuntimeError("Host pressure changed")
        results=run_mlx(frames,ref)
        print("Benchmark complete",len(results),"configurations; synthetic only",flush=True)
    finally:
        if paused:
            for _ in range(3):
                try:
                    if not api("/api/media/index/maintenance?enabled=false",True)["maintenance"]:
                        print("Production admission restored",flush=True);break
                except Exception:time.sleep(3)
            else:raise RuntimeError("Production admission restoration unverified")

if __name__=="__main__":main()
