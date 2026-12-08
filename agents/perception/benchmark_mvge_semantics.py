"""Synthetic semantic throughput benchmark; no production media or vector writes.

Compare single and batched generation on the pinned 2B model. Each item is a
three-panel chronological contact sheet, not a multi-image or continuous video.
Fail closed on malformed output, cross-panel confusion and unsupported claims.
"""
import json
import os
import re
import sys
import time
from pathlib import Path
from statistics import median

from benchmark_mvge import ROOT, SITE, api, active, pressure, bridge

REVISION="93760be4f1f69842a46bc13dbdc0f19e291392a3"
CHECKPOINT=Path.home()/".cache/huggingface/hub/models--mlx-community--Qwen3.5-2B-MLX-4bit/snapshots"/REVISION
SCHEMA={
    "type":"object","additionalProperties":False,
    "required":["description","frames","keywords","uncertainty","sampled_change"],
    "properties":{
        "description":{"type":"string","minLength":1},
        "frames":{"type":"array","minItems":3,"maxItems":3,"items":{
            "type":"object","additionalProperties":False,
            "required":["description"],"properties":{"description":{"type":"string","minLength":1}}}},
        "keywords":{"type":"array","maxItems":8,"items":{"type":"string"}},
        "uncertainty":{"type":"string"},
        "sampled_change":{"type":["string","null"]}
    }
}
PROMPT=("Read three chronological samples of ONE video, from left to right. "
        "Return a JSON array of exactly five items: "
        "[overall visible description, [first sample description, second sample description, third sample description], "
        "[specific keywords], uncertainty explanation, change description or null]. "
        "Use strings, not nested objects. Describe visible content, not the panel layout. "
        "Compare what differs between samples; describe specific visible differences, never continuous motion. "
        "Use JSON null only if no visible difference is supported. No markdown. "
        "Example format: [\"A dog outdoors\",[\"Dog on grass\",\"Dog beside tree\",\"Dog beside fence\"],[\"dog\",\"grass\"],\"Location unknown\",\"Background differs from grass to fence\"]")

def fixtures(count=8):
    from PIL import Image, ImageDraw
    colors=[("red",(220,25,25)),("blue",(20,65,220)),("green",(25,160,45)),("yellow",(230,205,25))]
    for i in range(count):
        # Stable fixtures deliberately vary color and shape across panels.
        names=[];sheet=Image.new("RGB",(768,256),(242,242,242));d=ImageDraw.Draw(sheet)
        for j in range(3):
            name,rgb=colors[(i+j if i%2==0 else i)%len(colors)]
            shape=("circle","square")[(i+j if i%2==0 else i)%2]
            x=j*256+56;y=58
            if shape=="circle":d.ellipse((x,y,x+144,y+144),fill=rgb)
            else:d.rectangle((x,y,x+144,y+144),fill=rgb)
            names.append((name,shape))
            if j:d.line((j*256,0,j*256,255),fill=(30,30,30),width=4)
        yield sheet,names

def validate(raw,expected):
    def text_field(v,allow_empty=False):
        return isinstance(v,str) and len(v)<=1600 and (allow_empty or bool(v.strip()))
    try:
        value=json.loads(raw)
        if isinstance(value,list) and len(value)==5 and isinstance(value[1],list) and len(value[1])==3 and all(isinstance(f,str) for f in value[1]):
            value=dict(zip(SCHEMA["required"],[value[0],[{"description":f} for f in value[1]],value[2],value[3],value[4]]))
        if (not isinstance(value,dict) or set(value)!=set(SCHEMA["required"])
            or not text_field(value["description"]) or not text_field(value["uncertainty"],True)
            or not isinstance(value["frames"],list) or len(value["frames"])!=3
            or any(not isinstance(f,dict) or set(f)!={"description"} or not text_field(f["description"]) for f in value["frames"])
            or not isinstance(value["keywords"],list) or len(value["keywords"])>8
            or any(not text_field(k) for k in value["keywords"])
            or not (value["sampled_change"] is None or text_field(value["sampled_change"]))):
            raise ValueError("schema")
    except (ValueError,TypeError,KeyError):return {"valid":False,"reason":"schema"}
    correct=[]
    colors={"red","blue","green","yellow"}
    alias={"circle":{"circle","circular","round","disc","disk"},"square":{"square","rectangle","rectangular","box"}}
    for frame,(color,shape) in zip(value["frames"],expected):
        words=set(re.findall(r"[a-z]+",frame["description"].lower()))
        shapes={name for name,terms in alias.items() if words&terms}
        correct.append(words&colors=={color} and shapes=={shape})
    changing=len(set(expected))>1
    change=value["sampled_change"]
    words=set(re.findall(r"[a-z]+",(change or "").lower()))
    # This is a narrow synthetic ground-truth score, not a general semantic
    # entailment verifier. Require a supported difference in color or shape.
    color_set={c for c,_ in expected};shape_set={s for _,s in expected}
    supported=change is None
    if changing:
        color_change=len(color_set)>1 and (("color" in words or "colors" in words) or len(words&color_set)>=2)
        shape_change=len(shape_set)>1 and (("shape" in words or "shapes" in words) or all(words&alias[x] for x in shape_set))
        supported=bool(change and (color_change or shape_change) and not (words&colors-color_set)
            and not words&{"moves","moving","motion","rotates","rotation","flies","traveling","travels"})
    return {"valid":all(correct) and supported,"frame_accuracy":sum(correct)/3,
        "change_assessment":supported,"vector_candidates":5+int(changing) if all(correct) and supported else 0}

def run():
    if not CHECKPOINT.is_dir():raise RuntimeError("Pinned semantic checkpoint absent")
    sys.path.insert(0,str(SITE));os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
    import mlx.core as mx
    from mlx_vlm import load,generate
    from mlx_vlm.generate import batch_generate
    from mlx_vlm.prompt_utils import apply_chat_template
    mx.set_memory_limit(3*1024**3);mx.set_cache_limit(256*1024**2)
    print("Loading pinned 2B model",flush=True)
    started=time.perf_counter();model,processor=load(str(CHECKPOINT),trust_remote_code=False)
    print("Load seconds",round(time.perf_counter()-started,3),"pressure",pressure(),flush=True)
    if pressure()!="normal":raise RuntimeError("Memory pressure changed")
    examples=list(fixtures())
    if "--independent-frames" in sys.argv:
        # Give each sampled frame its own prompt and identity. No contact sheet
        # or inferred temporal transition is passed to this task.
        prompt_text="Describe only the visible subject, its color and shape, and background in one short sentence. Do not infer movement, identity or unseen events. No JSON."
        individual=[(sheet.crop((j*256,0,(j+1)*256,256)),expected[j]) for sheet,expected in examples for j in range(3)]
        formatted=apply_chat_template(processor,model.config,prompt_text,num_images=1,enable_thinking=False)
        generate(model,processor,formatted,image=[individual[0][0]],max_tokens=32,temperature=0)
        colors={"red","blue","green","yellow"}
        alias={"circle":{"circle","circular","round","disc","disk"},"square":{"square","rectangle","rectangular","box"}}
        for size in (3,6,12):
            if pressure()!="normal":break
            selected=individual[:size];began=time.perf_counter()
            result=batch_generate(model,processor,images=[v[0] for v in selected],prompts=[prompt_text]*size,max_tokens=40,greedy_sampling=True,group_by_shape=True)
            elapsed=time.perf_counter()-began
            if len(result.texts)!=size:raise ValueError("Incomplete independent caption batch")
            correct=[]
            for raw,(_,expected) in zip(result.texts,selected):
                color,shape=expected
                words=set(re.findall(r"[a-z]+",raw.lower()))
                shapes={name for name,terms in alias.items() if words&terms}
                valid=words&colors=={color} and shapes=={shape} and not words&{"moving","motion","rotating","travels"}
                correct.append(bool(valid))
            print(json.dumps({"mode":"independent-frame","batch":size,"seconds":round(elapsed,3),
                "valid":sum(correct),"frame_accuracy":sum(correct)/size,
                "candidate_L3_text_vectors_per_hour":round(sum(correct)*3600/elapsed),
                "peak_memory_bytes":mx.get_peak_memory(),"pressure":pressure(),
                "limitations":"Synthetic visual caption candidates only; no temporal claims or persistent writes."}),flush=True)
            if "--diagnostic" in sys.argv:print("Synthetic captions",repr(result.texts[:3])[:900],flush=True)
            if pressure()!="normal":break
        return
    # Warm the model and processor. No timing or scoring from the warmup.
    prompt=apply_chat_template(processor,model.config,PROMPT,num_images=1,enable_thinking=False)
    generate(model,processor,prompt,image=[examples[0][0]],max_tokens=128,temperature=0)
    for size in ((1,2,4) if "--diagnostic" in sys.argv else (1,2,4,8)):
        if pressure()!="normal":break
        images=[x[0] for x in examples[:size]]
        began=time.perf_counter()
        if size==1:
            result=generate(model,processor,prompt,image=images,max_tokens=192,temperature=0)
            texts=[result.text]
        else:
            result=batch_generate(model,processor,images=images,prompts=[PROMPT]*size,
                max_tokens=192,greedy_sampling=True,group_by_shape=True)
            texts=result.texts
        elapsed=time.perf_counter()-began
        if len(texts)!=size:raise ValueError("Incomplete batch")
        scores=[validate(raw,item[1]) for raw,item in zip(texts,examples)]
        if "--diagnostic" in sys.argv:
            print("Synthetic output",repr(texts[0])[:1800],"score",scores[0],flush=True)
        report={"batch":size,"seconds":round(elapsed,3),"valid":sum(s["valid"] for s in scores),
            "frame_accuracy":sum(s.get("frame_accuracy",0) for s in scores)/size,
            "candidate_vectors_per_hour":round(sum(s.get("vector_candidates",0) for s in scores)*3600/elapsed),
            "peak_memory_bytes":mx.get_peak_memory(),"pressure":pressure(),
            "limitations":"Synthetic color/shape score only; candidate count excludes acquisition, embedding and persistence."}
        print(json.dumps(report),flush=True)
        if pressure()!="normal":break

def bridge_residency():
    return bridge("""import os,json,urllib.request
try:
 r=json.load(urllib.request.urlopen(os.getenv('NATIVE_OLLAMA_URL','http://host.docker.internal:11434').rstrip('/')+'/api/ps',timeout=8));print(json.dumps(len(r.get('models',[]))))
except Exception:print('null')""",timeout=15)

def main():
    if "--fixtures" in sys.argv:
        sys.path.insert(0,str(SITE))
        examples=list(fixtures())
        assert len(examples)==8 and all(x[0].size==(768,256) for x in examples)
        for _,expected in examples:
            value={"description":"Synthetic shapes","frames":[{"description":f"{c} {s}"} for c,s in expected],
                   "keywords":["shapes"],"uncertainty":"","sampled_change":"Different colors and shapes" if len(set(expected))>1 else None}
            assert validate(json.dumps(value),expected)["valid"]
            value["frames"].reverse()
            if len(set(expected))>1:assert not validate(json.dumps(value),expected)["valid"]
        print("Fixture and strict scoring tests passed",flush=True)
        return
    # Do not interfere with another cutover or an intentionally paused service.
    status=api("/api/media/index/performance")
    if status.get("maintenance") is not False:raise RuntimeError("Cannot establish idle maintenance ownership")
    paused=False
    try:
        paused=True
        assert api("/api/media/index/maintenance?enabled=true",True)["maintenance"]
        deadline=time.monotonic()+240
        while True:
            count=active();print("Draining",count,flush=True)
            if count==0:
                gate=api("/api/media/index/maintenance?enabled=true",True)
                if not gate["active_batches"] and not gate["keyword_busy"]:break
            if time.monotonic()>deadline:raise RuntimeError("Drain deadline")
            time.sleep(5)
        # The prior 9B model may remain resident briefly after the queue drains.
        # Do not force-unload any user model or exceed host memory pressure.
        deadline=time.monotonic()+90
        while pressure()!="normal":
            if time.monotonic()>deadline:raise RuntimeError("Normal host memory pressure required")
            time.sleep(3)
        # Wait for the existing host model's ordinary keep-alive to expire.
        # Only observe its local residency; never change its lifecycle.
        for _ in range(15):
            resident=bridge_residency()
            if resident==0:break
            if resident is None:raise RuntimeError("Host model residency unavailable")
            print("Waiting for existing host model residency to clear",resident,flush=True)
            time.sleep(4)
        else:raise RuntimeError("Existing model remains resident; avoid simultaneous benchmark loading")
        if pressure()!="normal":raise RuntimeError("Normal host memory pressure required")
        run()
    finally:
        if paused:
            for _ in range(3):
                try:
                    if not api("/api/media/index/maintenance?enabled=false",True)["maintenance"]:
                        print("Production admission restored",flush=True);break
                except Exception:time.sleep(3)
            else:raise RuntimeError("Production admission restoration unverified")

if __name__=="__main__":main()
