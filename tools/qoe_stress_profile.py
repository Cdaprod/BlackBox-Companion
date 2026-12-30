"""Profile the existing synthetic 256-source stress test with a hard deadline."""
import argparse
from collections import Counter, defaultdict
import faulthandler
import json
import os
from pathlib import Path
import re
import resource
import signal
import subprocess
import sys
import tempfile
import threading
import time


def command_kind(command):
    """Classify without retaining paths, arguments or source identities."""
    if not isinstance(command, (list, tuple)) or not command:
        return 'other'
    executable = Path(str(command[0])).name
    if executable == 'ffprobe':
        return 'probe'
    if executable != 'ffmpeg':
        return 'other'
    if '-filter_complex' in command:
        return 'picture_encode'
    if '-frames:v' in command and 'rawvideo' in command:
        return 'picture_fidelity_sample'
    if 'copy' in command:
        return 'stream_copy'
    if 'framehash' in command:
        return 'frame_hash'
    if 'aac' in command and '-c:a' in command:
        return 'audio_encode'
    if 'f32le' in command:
        return 'audio_decode'
    return 'other_ffmpeg'


class StageTimings:
    """Bounded per-stage observations; durations are local monotonic intervals."""
    def __init__(self, sample_limit=8192):
        self.lock = threading.Lock()
        self.counts = Counter()
        self.samples = defaultdict(list)
        self.sample_limit = sample_limit

    def begin(self, label):
        with self.lock:
            self.counts[label + '_started'] += 1
        return time.monotonic()

    def end(self, label, started, failed):
        elapsed = time.monotonic() - started
        with self.lock:
            self.counts[label + ('_failed' if failed else '_completed')] += 1
            if len(self.samples[label]) < self.sample_limit:
                self.samples[label].append(elapsed)

    def snapshot(self):
        with self.lock:
            counts = dict(self.counts)
            samples = {k: sorted(v) for k, v in self.samples.items()}
        stages = {}
        for label, values in samples.items():
            n = len(values)
            stages[label] = dict(samples=n, total_seconds=round(sum(values), 4),
                p50_ms=round(values[(n-1)//2]*1000, 2),
                p95_ms=round(values[min(n-1, (95*n+99)//100-1)]*1000, 2))
        return dict(commands=counts, stages=stages)


def worker(base, stack_interval=0):
    import pytest
    import bridge.render_executor as render
    timings=StageTimings();stop=threading.Event();start=time.monotonic()
    def instrument(name,fn):
        def wrapped(args,*a,**kw):
            label=name+'_'+command_kind(args)
            started=timings.begin(label); failed=True
            try:
                result=fn(args,*a,**kw);failed=False
                return result
            finally:timings.end(label,started,failed)
        return wrapped
    def instrument_hashes(fn):
        def wrapped(*a,**kw):
            label='verify_frame_hash';started=timings.begin(label);failed=True
            try:
                yield from fn(*a,**kw)
                failed=False
            finally:timings.end(label,started,failed)
        return wrapped
    render.checked_process=instrument('checked',render.checked_process)
    render.capture_file=instrument('capture',render.capture_file)
    render.frame_hashes=instrument_hashes(render.frame_hashes)
    if hasattr(render, 'PictureSampleCache'):
        sample_picture = render.PictureSampleCache.sample
        def observed_sample(cache, *args, **kwargs):
            hits = cache.hits
            result = sample_picture(cache, *args, **kwargs)
            with timings.lock:
                timings.counts['picture_cache_hit' if cache.hits > hits else 'picture_cache_miss'] += 1
            return result
        render.PictureSampleCache.sample = observed_sample
    def sample():
        while not stop.is_set():
            print('QOE_STRESS_PROGRESS '+json.dumps(dict(seconds=round(time.monotonic()-start,1),
                **timings.snapshot())),flush=True)
            stop.wait(15)
    thread=threading.Thread(target=sample,daemon=True);thread.start()
    faulthandler.enable(all_threads=True)
    if stack_interval:
        faulthandler.dump_traceback_later(stack_interval,repeat=True)
    try:
        return pytest.main(['-q','-s','tests/test_photokit_render_sources.py::'
            'test_incremental_variable_source_scale[256]','--basetemp',base])
    finally:
        stop.set();thread.join(timeout=1)
        if stack_interval:faulthandler.cancel_dump_traceback_later()


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--timeout',type=int,choices=range(30,301),default=120)
    p.add_argument('--stack-interval',type=int,choices=range(0,61),default=0,
                   help='opt in to periodic stack dumps; zero disables them')
    p.add_argument('--worker',help=argparse.SUPPRESS)
    a=p.parse_args()
    if a.worker:return worker(a.worker,a.stack_interval)
    root=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='bb-qoe-stress-') as td:
        log=Path(td)/'log'
        with log.open('w') as f:
            proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker',td+'/test',
                '--stack-interval',str(a.stack_interval)],
                cwd=root,env={**os.environ,'PYTHONPATH':str(root)},stdout=f,stderr=subprocess.STDOUT,
                start_new_session=True)
            t=time.monotonic();timed_out=False
            try:code=proc.wait(timeout=a.timeout)
            except subprocess.TimeoutExpired:
                timed_out=True
                os.killpg(proc.pid,signal.SIGTERM)
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
                code=None
        progress=[];failure_frames=[]
        output=log.read_text(errors='replace')
        if code is not None and code != 0:
            failure_frames=[dict(file=Path(path).name,line=int(line),function=fn)
                for path,line,fn in re.findall(r'File "([^"\n]+)", line (\d+), in ([\w<>]+)',output)[:20]]
        for line in output.splitlines():
            if line.startswith('QOE_STRESS_PROGRESS '):
                progress.append(json.loads(line.split(' ',1)[1]))
        print(json.dumps(dict(schema=3,source='synthetic',sources=256,timeout_seconds=a.timeout,
            timed_out=timed_out,exit_code=code,elapsed_seconds=round(time.monotonic()-t,1),
            stack_interval=a.stack_interval,failure_frames=failure_frames,
            progress=progress,child_cpu_seconds=round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime+
            resource.getrusage(resource.RUSAGE_CHILDREN).ru_stime,1)),indent=2))
    return int(timed_out or code!=0)


if __name__=='__main__':sys.exit(main())
