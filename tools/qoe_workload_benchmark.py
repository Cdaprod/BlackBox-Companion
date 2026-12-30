"""Bounded Proxy 2 workload benchmark. No cloud access or production writes."""
import argparse
import hashlib
import types
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
import resource
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bridge.media_representations import ProxyEncoder, PreviewCache, representation_key


def percentile(values, p):
    import math
    return sorted(values)[max(0, math.ceil(len(values)*p)-1)] if values else None


def distribution(values):
    return dict(n=len(values),p50=percentile(values,.5),p95=percentile(values,.95))


def run(source, repeats):
    results={}
    for mode in ('idle','concurrent_proxy','render_load'):
        encoder=ProxyEncoder()
        samples=[]
        for _ in range(repeats):
            stop=threading.Event()
            load=None
            if mode=='render_load':
                # Bounded local FFmpeg decode/encode pressure, not a production render.
                load=subprocess.Popen(['ffmpeg','-nostdin','-v','error','-stream_loop','-1',
                    '-re','-threads','1','-i',str(source),'-t','12','-an','-c:v','libx264',
                    '-threads','2','-preset','veryfast','-f','null','-'],
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            def encode():
                timings={}
                begin=time.monotonic()
                data=encoder.encode(source,'standard',0,3,stop,lambda k,v:timings.update({k:v}))
                return dict(elapsed_ms=round((time.monotonic()-begin)*1000,2),
                            bytes=len(data),**timings)
            try:
                if mode=='concurrent_proxy':
                    barrier=threading.Barrier(3)
                    def simultaneous():
                        barrier.wait(timeout=10)
                        return encode()
                    with ThreadPoolExecutor(max_workers=3) as pool:
                        batch=list(pool.map(lambda _:simultaneous(),range(3)))
                    samples.extend(batch)
                else:
                    samples.append(encode())
            finally:
                if load is not None:
                    load.terminate()
                    try:load.wait(timeout=3)
                    except subprocess.TimeoutExpired:load.kill();load.wait()
        results[mode]=dict(samples=samples,metrics={
            k:distribution([s[k] for s in samples if k in s])
            for k in ('elapsed_ms','encoder_queue_ms','proxy_encoding_ms','proxy_validation_ms','bytes')})
    cache=PreviewCache()
    try:
        key=representation_key('benchmark','v1',0,3,'standard')
        payload=encoder.encode(source,'standard',0,3,threading.Event())
        cache.put(key,payload,3,3)
        times=[]
        for _ in range(repeats*10):
            begin=time.monotonic();hit=cache.acquire(key)
            if not hit:raise RuntimeError('cache miss')
            cache.release(key);times.append(round((time.monotonic()-begin)*1000,3))
        results['cache_lookup_ms']=dict(samples=times,**distribution(times))
    finally:cache.close()
    return results


def compare(source, repeats, ref):
    # Execute only the requested local Git revision of the existing encoder.
    code=subprocess.check_output(['git','show',ref+':bridge/media_representations.py'],text=True)
    baseline=types.ModuleType('bb_qoe_baseline')
    exec(compile(code,'baseline/media_representations.py','exec'),baseline.__dict__)
    current=globals()['ProxyEncoder']
    results={'baseline':{},'candidate':{}}
    try:
        for i in range(repeats):
            order=('baseline','candidate') if i%2==0 else ('candidate','baseline')
            for label in order:
                globals()['ProxyEncoder']=baseline.ProxyEncoder if label=='baseline' else current
                batch=run(source,1)
                for mode,values in batch.items():
                    target=results[label].setdefault(mode,{})
                    if mode=='cache_lookup_ms':
                        target.setdefault('samples',[]).extend(values['samples'])
                    else:
                        target.setdefault('samples',[]).extend(values['samples'])
    finally:
        globals()['ProxyEncoder']=current
    for side in results.values():
        for mode,values in side.items():
            samples=values['samples']
            if mode=='cache_lookup_ms':values.update(distribution(samples))
            else:
                values['metrics']={k:distribution([s[k] for s in samples if k in s])
                    for k in ('elapsed_ms','encoder_queue_ms','proxy_encoding_ms','proxy_validation_ms','bytes')}
    return results


def fitness_task(results, ref):
    """Produce a reviewable task from paired measurements, never a release gate."""
    base=results['baseline']['concurrent_proxy']['metrics']
    new=results['candidate']['concurrent_proxy']['metrics']
    stages=('encoder_queue_ms','proxy_encoding_ms','proxy_validation_ms')
    worst=max(stages,key=lambda k:base[k]['p95'] or 0)
    before,after=base[worst],new[worst]
    return dict(kind='engineering_review',deficiency=worst,
        baseline_ref=ref,baseline_p95_ms=before['p95'],candidate_p95_ms=after['p95'],
        sample_count=before['n'],evidence_scope='synthetic direct encoder, three simultaneous requests',
        reproduction='python tools/qoe_workload_benchmark.py --baseline-ref '+ref+' --repeats 5',
        proposed_correction=('Wake on encoder exit with cancellation deadline' if worst=='encoder_queue_ms' else 'Investigate the measured stage before changing it'),
        expected_improvement='Reduce the dominant stage and end-to-end proxy latency',
        resource_constraints='One encoder slot; one bounded waiter; existing disk and timeout limits',
        regression_criteria='No cancellation leaks, invalid output, or increased encoder concurrency',
        qualification='Exploratory; repeat with authorized originals and real playback workloads before release',
        automatic_activation=False)


def vm_counters():
    # macOS system-wide counters; other processes contribute to the delta.
    try:
        output=subprocess.check_output(['vm_stat'],text=True,timeout=3)
        counters={}
        for line in output.splitlines():
            name,sep,value=line.partition(':')
            if sep and name in ('Pageouts','Swapouts','Compressions','Decompressions'):
                counters[name]=int(value.strip().rstrip('.'))
        return counters
    except (OSError,ValueError,subprocess.SubprocessError):
        return {}


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--source',type=Path,help='Authorized local file, at least 3 seconds; never uploaded')
    p.add_argument('--baseline-ref',help='Compare encoder at a local Git ref in alternating order')
    p.add_argument('--repeats',type=int,default=5,choices=range(1,11))
    a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix='bb-qoe-load-') as tmp:
        source=a.source
        if source is None:
            source=Path(tmp)/'fixture.mp4'
            subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                'testsrc2=size=640x360:rate=30:duration=4','-c:v','libx264',
                '-threads','2','-preset','veryfast','-pix_fmt','yuv420p',str(source)],check=True,timeout=30)
        vm_before=vm_counters()
        begin=time.monotonic()
        cpu=resource.getrusage(resource.RUSAGE_CHILDREN)
        own=resource.getrusage(resource.RUSAGE_SELF)
        results=compare(source,a.repeats,a.baseline_ref) if a.baseline_ref else run(source,a.repeats)
        end=resource.getrusage(resource.RUSAGE_CHILDREN)
        own_end=resource.getrusage(resource.RUSAGE_SELF)
        vm_after=vm_counters()
        elapsed=time.monotonic()-begin
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
        print(json.dumps(dict(schema=1,revision=revision,platform=platform.platform(),
            fitness_task=fitness_task(results,a.baseline_ref) if a.baseline_ref else None,
            cpu_count=os.cpu_count(),baseline_ref=a.baseline_ref,
            source_sha256=hashlib.file_digest(source.open('rb'),'sha256').hexdigest(),repeats=a.repeats,source_kind='authorized_local' if a.source else 'synthetic',
            endpoint='proxy encode and cache only; no PhotoKit or browser',
            workload_notes='render_load is one bounded FFmpeg process; other system workloads uncontrolled',
            elapsed_s=round(elapsed,2),
            working_tree_dirty=bool(subprocess.check_output(['git','status','--porcelain'],text=True)),
            encoder_sha256=hashlib.file_digest((Path(__file__).resolve().parents[1]/'bridge/media_representations.py').open('rb'),'sha256').hexdigest(),
            child_cpu_percent=round(100*(end.ru_utime+end.ru_stime-cpu.ru_utime-cpu.ru_stime)/max(elapsed,.001),1),
            self_peak_rss_platform_units=own_end.ru_maxrss,
            child_io_blocks=dict(input=end.ru_inblock-cpu.ru_inblock,output=end.ru_oublock-cpu.ru_oublock),
            system_vm_delta={k:vm_after[k]-v for k,v in vm_before.items() if k in vm_after},
            child_cpu_s=round(end.ru_utime+end.ru_stime-cpu.ru_utime-cpu.ru_stime,2),
            child_peak_rss_platform_units=end.ru_maxrss,results=results),indent=2))


if __name__=='__main__':main()
