"""Qualified, bounded independent-frame inference within the existing local encoder.

No source access, media persistence, user-provided prompts, or new network port.
A caption model lives only within a bounded work unit to avoid indefinite
co-residency with the legacy host VLM. Every result is model-inferred.
"""
import base64
import gc
import os
import subprocess
import sys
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

WORKER_PHASES=('entry','decode','qualification','imports','load','warmup','batch','cleanup','complete')
def worker_phase(phase):
    if phase not in WORKER_PHASES:raise ValueError('Unknown worker phase')
    print('CAPTION_PHASE:'+phase,file=sys.stderr,flush=True)

def last_worker_phase(output):
    # Never expose raw child stderr: libraries can include private context.
    if not isinstance(output,bytes):return 'unknown'
    phases=[line.removeprefix(b'CAPTION_PHASE:').decode('ascii') for line in output.splitlines()
        if line in {b'CAPTION_PHASE:'+p.encode('ascii') for p in WORKER_PHASES}]
    return phases[-1] if phases else 'unknown'

# Diagnostic markers are fixed categories only, never exception messages.
WORKER_FAILURE_TYPES=('RuntimeError','ValueError','TypeError','IndexError','MemoryError','OSError','Other')
def worker_failure(phase,error):
    kind=type(error).__name__
    if phase not in WORKER_PHASES:phase='entry'
    if kind not in WORKER_FAILURE_TYPES:kind='Other'
    print('CAPTION_FAILURE:'+phase+':'+kind,file=sys.stderr,flush=True)

def last_worker_failure(output):
    if not isinstance(output,bytes):return ('unknown','unknown')
    allowed={('CAPTION_FAILURE:'+phase+':'+kind).encode('ascii'):(phase,kind)
        for phase in WORKER_PHASES for kind in WORKER_FAILURE_TYPES}
    # Preserve the first causal failure even if cleanup subsequently fails.
    return next((allowed[line] for line in output.splitlines() if line in allowed),('unknown','unknown'))

def bounded_caption_batch(images,generate,pressure,*,max_attempts=7,partial=False):
    """Recover shape/batch failures in the same loaded model, in input order.

    Never retry under elevated memory pressure; never substitute captions.
    The outer worker deadline still bounds all attempts and model cleanup.
    """
    if not 1<=len(images)<=12 or not 1<=max_attempts<=7:raise ValueError('Invalid physical caption batch')
    attempts=0
    splits=0
    def run(part,reserve=0):
        nonlocal attempts,splits
        if pressure()!='normal':raise RuntimeError('Host pressure increased')
        if attempts>=max_attempts-reserve:
            if partial:return [None]*len(part)
            raise RuntimeError('Caption split budget exhausted')
        attempts+=1
        try:
            values=generate(part)
            if len(values)!=len(part):raise ValueError('Incomplete caption batch')
            return list(values)
        except (RuntimeError,ValueError,IndexError) as error:
            if pressure()!='normal':raise
            if len(part)<2 or attempts+2>max_attempts-reserve:
                if partial:
                    worker_failure('batch',error)
                    return [None]*len(part)
                raise
            splits+=1
            middle=len(part)//2
            left=run(part[:middle],reserve+1)
            return left+run(part[middle:],reserve)
    values=run(images)
    if partial and all(value is None for value in values):raise RuntimeError('No recoverable caption results')
    return values,{'attempts':attempts,'splits':splits}

def recover_missing_captions(images,values,single,pressure,within_budget,*,limit=6):
    """Fill only missing slots with bounded independent generation.

    Never overwrite valid output, invent observations, or continue under
    elevated pressure. The caller's deadline includes model loading.
    """
    if len(images)!=len(values) or not 0<=limit<=6:raise ValueError('Invalid recovery batch')
    result=[v.strip() if isinstance(v,str) and valid_caption(v.strip()) else None for v in values]
    attempts=0
    for index,image in enumerate(images):
        if result[index] is not None:continue
        if attempts>=limit or not within_budget():break
        if pressure()!='normal':raise RuntimeError('Host pressure increased')
        attempts+=1
        try:
            value=single(image)
            if isinstance(value,str) and valid_caption(value.strip()):result[index]=value.strip()
        except (RuntimeError,ValueError,IndexError,TypeError) as error:
            worker_failure('batch',error)
        if pressure()!='normal':raise RuntimeError('Host pressure increased')
    return result,attempts

def recover_load_pressure(pressure,release,*,seconds=8,clock=time.monotonic,sleep=time.sleep):
    """Wait only for transient warning pressure after allocating weights.
    Do not run inference under warning, critical or unknown pressure.
    """
    deadline=clock()+seconds
    state=pressure()
    while state=='warning' and clock()<deadline:
        release()
        sleep(min(.5,max(0,deadline-clock())))
        state=pressure()
    if state!='normal':raise RuntimeError('Host pressure increased')
    return True

class CaptionProvider:
    max_frames=24
    def __init__(self,checkpoint,qualification,pressure):
        self.checkpoint=Path(checkpoint)
        if self.checkpoint.name!=REVISION or not self.checkpoint.is_dir():raise ValueError('Pinned caption checkpoint unavailable')
        self.qualification_path=Path(qualification).resolve()
        report=json.loads(self.qualification_path.read_text())['report']
        self.qualification=qualified_report(report)
        self.qualification_digest=hashlib.sha256(json.dumps(self.qualification,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
        self.pressure=pressure

    def capabilities(self):
        return {'contract':CONTRACT,'producer':PRODUCER,'prompt_digest':PROMPT_DIGEST,
                'qualification_digest':self.qualification_digest,'qualification':self.qualification,
                'max_frames':self.max_frames,'physical_batch':12}

    def generate(self,images):
        """Use a fresh Metal context; no second model in the resident encoder process."""
        if not 1<=len(images)<=self.max_frames or any(max(i.size)>384 or min(i.size)<1 for i in images):
            raise ValueError('Bounded prepared frames required')
        if self.pressure()!='normal':raise RuntimeError('Normal host memory pressure required')
        # Lossless RGB transfer: do not recompress or create a media file.
        frames=[]
        for image in images:
            im=image.convert('RGB')
            frames.append({'size':list(im.size),'rgb':base64.b64encode(im.tobytes()).decode('ascii')})
        request=json.dumps({'frames':frames},separators=(',',':')).encode()
        if len(request)>15_000_000:raise ValueError('Caption IPC request too large')
        # The child receives no service credential, only the exact pinned
        # checkpoint and qualification paths. No shell, network or media files.
        env={k:v for k,v in os.environ.items() if k in ('HOME','PATH','TMPDIR','LANG','LC_ALL','SYSTEMROOT')}
        env.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',PYTHONUNBUFFERED='1')
        started=time.perf_counter()
        try:
            process=subprocess.run([sys.executable,str(Path(__file__).resolve()),'--worker',str(self.checkpoint),str(self.qualification_path)],
                input=request,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,timeout=75,check=False)
        except subprocess.TimeoutExpired as error:
            import logging
            logging.warning('Caption worker deadline: phase=%s',last_worker_phase(error.stderr))
            raise RuntimeError('Caption subprocess exceeded deadline') from None
        if process.returncode!=0 or len(process.stdout)>100_000:
            import logging
            phase,kind=last_worker_failure(process.stderr)
            logging.warning('Caption worker failure: status=%d phase=%s cause_phase=%s cause_type=%s',process.returncode,last_worker_phase(process.stderr),phase,kind)
            raise RuntimeError('Caption subprocess failed')
        result=json.loads(process.stdout)
        if not isinstance(result,dict) or any(result.get(k)!=v for k,v in self.capabilities().items()):
            raise ValueError('Caption subprocess identity changed')
        captions=result.get('captions')
        if not isinstance(captions,list) or len(captions)!=len(frames) or any(x is not None and not valid_caption(x) for x in captions):
            raise ValueError('Invalid caption subprocess result')
        for field in ('inference_seconds','elapsed_seconds'):
            if type(result.get(field)) not in (int,float) or not math.isfinite(result[field]) or result[field]<0:raise ValueError('Invalid caption timing')
        if self.pressure()!='normal':raise RuntimeError('Host pressure increased')
        return {**result,'elapsed_seconds':time.perf_counter()-started}

    def _generate_local(self,images):
        """Only executed in the disposable worker process."""
        if not 1<=len(images)<=self.max_frames or any(max(i.size)>384 or min(i.size)<1 for i in images):
            raise ValueError('Bounded prepared frames required')
        if self.pressure()!='normal':raise RuntimeError('Normal host memory pressure required')
        worker_phase('imports')
        import mlx.core as mx
        from mlx_vlm import load,generate
        from mlx_vlm.generate import batch_generate
        from mlx_vlm.prompt_utils import apply_chat_template
        from PIL import Image
        # The visual encoder remains in its separate parent process. The
        # bridge serializes host background model calls.
        previous_limit=mx.set_memory_limit(5*1024**3)
        previous_cache=mx.set_cache_limit(128*1024**2)
        model=processor=result=None
        started=time.perf_counter()
        phase='load'
        try:
            worker_phase(phase)
            model,processor=load(str(self.checkpoint),trust_remote_code=False)
            def release():
                mx.synchronize();gc.collect();mx.clear_cache()
            recover_load_pressure(self.pressure,release)
            # The first actual batch initializes the graph. Avoid a separate
            # autoregressive warmup and its discarded KV cache.
            captions=[];inference=0.;attempts=splits=direct_attempts=0
            for offset in range(0,len(images),6):
                if self.pressure()!='normal':raise RuntimeError('Host pressure increased')
                phase='batch';worker_phase(phase)
                part=images[offset:offset+6];begin=time.perf_counter()
                def generate_part(items):
                    return batch_generate(model,processor,images=items,prompts=[PROMPT]*len(items),
                        max_tokens=64,greedy_sampling=True,group_by_shape=True).texts
                try:
                    values,stats=bounded_caption_batch(part,generate_part,self.pressure,partial=True)
                except RuntimeError:
                    if self.pressure()!='normal':raise
                    # A failed physical group cannot discard another group's
                    # completed captions. A wholly failed request still fails.
                    values=[None]*len(part);stats={'attempts':0,'splits':0}
                def generate_single(image):
                    prompt=apply_chat_template(processor,model.config,PROMPT,num_images=1,enable_thinking=False)
                    reply=generate(model,processor,prompt,image=[image],max_tokens=64,temperature=0)
                    return getattr(reply,'text',reply)
                values,used=recover_missing_captions(part,values,generate_single,self.pressure,
                    lambda:time.perf_counter()-started<60,limit=max(0,6-direct_attempts))
                direct_attempts+=used
                attempts+=stats['attempts'];splits+=stats['splits']
                inference+=time.perf_counter()-begin
                captions.extend(values)
            if self.pressure()!='normal':raise RuntimeError('Host pressure increased')
            if not any(c is not None for c in captions):raise RuntimeError('No valid caption results')
            return {'captions':captions,'inference_seconds':inference,'elapsed_seconds':time.perf_counter()-started,
                    'physical_attempts':attempts,'fallback_splits':splits,'direct_attempts':direct_attempts,**self.capabilities()}
        except Exception as error:
            worker_failure(phase,error)
            raise
        finally:
            worker_phase('cleanup')
            del model,processor,result
            try:
                gc.collect();mx.clear_cache();mx.set_cache_limit(previous_cache);mx.set_memory_limit(previous_limit)
            except Exception as error:
                worker_failure('cleanup',error)
                raise


def worker_main():
    # The service module only provides pressure sensing; do not initialize its encoder.
    worker_phase('entry')
    from service import memory_pressure
    from PIL import Image
    if len(sys.argv)!=4 or sys.argv[1]!='--worker':raise ValueError('Worker invocation required')
    raw=sys.stdin.buffer.read(15_000_001)
    if len(raw)>15_000_000:raise ValueError('Caption IPC request too large')
    request=json.loads(raw)
    if not isinstance(request,dict) or set(request)!={'frames'} or not isinstance(request['frames'],list) or not 1<=len(request['frames'])<=24:
        raise ValueError('Invalid worker request')
    worker_phase('decode')
    images=[]
    for item in request['frames']:
        if not isinstance(item,dict) or set(item)!={'size','rgb'}:raise ValueError('Invalid worker frame')
        size=item['size']
        if not isinstance(size,list) or len(size)!=2 or any(type(n) is not int or not 1<=n<=384 for n in size):raise ValueError('Invalid worker geometry')
        pixels=base64.b64decode(item['rgb'],validate=True)
        if len(pixels)!=size[0]*size[1]*3:raise ValueError('Invalid worker pixels')
        images.append(Image.frombytes('RGB',tuple(size),pixels))
    worker_phase('qualification')
    provider=CaptionProvider(sys.argv[2],sys.argv[3],memory_pressure)
    # Libraries may print progress; keep stdout exclusively machine-readable.
    from contextlib import redirect_stdout
    with redirect_stdout(sys.stderr):result=provider._generate_local(images)
    worker_phase('complete')
    print(json.dumps(result,allow_nan=False,separators=(',',':')),flush=True)

if __name__=='__main__':worker_main()
