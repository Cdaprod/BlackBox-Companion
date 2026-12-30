"""Profile the existing synthetic 256-source stress test with a hard deadline."""
import argparse
from collections import Counter
import faulthandler
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import threading
import time


def worker(base):
    import pytest
    import bridge.render_executor as render
    counts=Counter();lock=threading.Lock();stop=threading.Event();start=time.monotonic()
    def instrument(name,fn):
        def wrapped(args,*a,**kw):
            label=name
            if isinstance(args,(list,tuple)) and args:
                cmd=str(args[0])
                label+=('_probe' if 'ffprobe' in cmd else
                        '_encode' if '-filter_complex' in args else
                        '_copy' if 'copy' in args else '_other')
            with lock:counts[label+'_started']+=1
            result=fn(args,*a,**kw)
            with lock:counts[label+'_completed']+=1
            return result
        return wrapped
    render.checked_process=instrument('checked',render.checked_process)
    render.capture_file=instrument('capture',render.capture_file)
    def sample():
        while not stop.is_set():
            with lock:values=dict(counts)
            print('QOE_STRESS_PROGRESS '+json.dumps(dict(seconds=round(time.monotonic()-start,1),
                commands=values)),flush=True)
            stop.wait(15)
    thread=threading.Thread(target=sample,daemon=True);thread.start()
    faulthandler.dump_traceback_later(30,repeat=True)
    try:
        return pytest.main(['-q','-s','tests/test_photokit_render_sources.py::'
            'test_incremental_variable_source_scale[256]','--basetemp',base])
    finally:
        stop.set();thread.join(timeout=1);faulthandler.cancel_dump_traceback_later()


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--timeout',type=int,choices=range(30,301),default=120)
    p.add_argument('--worker',help=argparse.SUPPRESS)
    a=p.parse_args()
    if a.worker:return worker(a.worker)
    root=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='bb-qoe-stress-') as td:
        log=Path(td)/'log'
        with log.open('w') as f:
            proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker',td+'/test'],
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
        progress=[]
        for line in log.read_text(errors='replace').splitlines():
            if line.startswith('QOE_STRESS_PROGRESS '):
                progress.append(json.loads(line.split(' ',1)[1]))
        print(json.dumps(dict(schema=1,source='synthetic',sources=256,timeout_seconds=a.timeout,
            timed_out=timed_out,exit_code=code,elapsed_seconds=round(time.monotonic()-t,1),
            progress=progress,child_cpu_seconds=round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime+
            resource.getrusage(resource.RUSAGE_CHILDREN).ru_stime,1)),indent=2))
    return int(timed_out or code!=0)


if __name__=='__main__':sys.exit(main())
