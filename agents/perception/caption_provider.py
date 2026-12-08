"""Qualified, bounded independent-frame inference within the existing local encoder.

No source access, media persistence, user-provided prompts, or new network port.
A caption model lives only within a bounded work unit to avoid indefinite
co-residency with the legacy host VLM. Every result is model-inferred.
"""
import gc
import hashlib
import json
import math
import re
import time
from pathlib import Path

REVISION="93760be4f1f69842a46bc13dbdc0f19e291392a3"
PRODUCER="mlx-community/Qwen3.5-2B-MLX-4bit:"+REVISION
PROMPT="Describe only visible subjects, objects, setting, colors and composition in one concise sentence. Do not infer identity, location, continuous motion or unseen events. No JSON."
PROMPT_DIGEST=hashlib.sha256(PROMPT.encode()).hexdigest()
CONTRACT="independent-frame-caption-v1"

def qualified_report(report):
    # A narrow prior model qualification, not a claim of human ground truth.
    if (report.get('checkpoint')!=REVISION or report.get('state')!='review_required'
        or type(report.get('sample_count')) is not int or report['sample_count']<24
        or report.get('valid')!=report['sample_count']
        or type(report.get('matched_top1')) is not int
        or not .9<=report['matched_top1']/report['sample_count']<=1
        or not all(type(report.get(k)) in (int,float) and math.isfinite(report[k]) for k in ('mean_paired_cosine','mean_shuffled_cosine'))
        or report['mean_paired_cosine']-report['mean_shuffled_cosine']<.3):
        raise ValueError('Real-frame model qualification required')
    return {k:report[k] for k in ('checkpoint','sample_count','valid','matched_top1','mean_paired_cosine','mean_shuffled_cosine')}

def valid_caption(text):
    return isinstance(text,str) and text.strip()==text and 5<=len(text.split())<=60 and len(text)<=400 and not any(ord(c)<32 for c in text) and not text.startswith(('{','[','```'))

class CaptionProvider:
    max_frames=24
    def __init__(self,checkpoint,qualification,pressure):
        self.checkpoint=Path(checkpoint)
        if self.checkpoint.name!=REVISION or not self.checkpoint.is_dir():raise ValueError('Pinned caption checkpoint unavailable')
        report=json.loads(Path(qualification).read_text())['report']
        self.qualification=qualified_report(report)
        self.qualification_digest=hashlib.sha256(json.dumps(self.qualification,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
        self.pressure=pressure

    def capabilities(self):
        return {'contract':CONTRACT,'producer':PRODUCER,'prompt_digest':PROMPT_DIGEST,
                'qualification_digest':self.qualification_digest,'qualification':self.qualification,
                'max_frames':self.max_frames,'physical_batch':12}

    def generate(self,images):
        if not 1<=len(images)<=self.max_frames or any(max(i.size)>384 or min(i.size)<1 for i in images):
            raise ValueError('Bounded prepared frames required')
        if self.pressure()!='normal':raise RuntimeError('Normal host memory pressure required')
        import mlx.core as mx
        from mlx_vlm import load,generate
        from mlx_vlm.generate import batch_generate
        from mlx_vlm.prompt_utils import apply_chat_template
        from PIL import Image
        # The visual encoder remains resident. Restore its memory policy after
        # this bounded unit; the bridge serializes host background model calls.
        previous_limit=mx.set_memory_limit(5*1024**3)
        model=processor=result=None
        started=time.perf_counter()
        try:
            model,processor=load(str(self.checkpoint),trust_remote_code=False)
            if self.pressure()!='normal':raise RuntimeError('Host pressure increased')
            prompt=apply_chat_template(processor,model.config,PROMPT,num_images=1,enable_thinking=False)
            generate(model,processor,prompt,image=[Image.new('RGB',(256,256),'gray')],max_tokens=32,temperature=0)
            captions=[];inference=0.
            for offset in range(0,len(images),12):
                if self.pressure()!='normal':raise RuntimeError('Host pressure increased')
                part=images[offset:offset+12];begin=time.perf_counter()
                result=batch_generate(model,processor,images=part,prompts=[PROMPT]*len(part),
                    max_tokens=64,greedy_sampling=True,group_by_shape=True)
                inference+=time.perf_counter()-begin
                if len(result.texts)!=len(part):raise ValueError('Incomplete caption batch')
                captions.extend(v.strip() if isinstance(v,str) and valid_caption(v.strip()) else None for v in result.texts)
            if self.pressure()!='normal':raise RuntimeError('Host pressure increased')
            return {'captions':captions,'inference_seconds':inference,'elapsed_seconds':time.perf_counter()-started,
                    **self.capabilities()}
        finally:
            del model,processor,result
            gc.collect();mx.clear_cache();mx.set_memory_limit(previous_limit)
