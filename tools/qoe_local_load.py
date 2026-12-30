"""Opt-in local Ollama load for the paired QoE benchmark. Never pulls models."""
import argparse
import json
import subprocess
import sys
import tempfile
import time
import urllib.request

BASE='http://127.0.0.1:11434'
HTTP=urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(path, payload=None, timeout=15):
    data=None if payload is None else json.dumps(payload).encode()
    return HTTP.open(urllib.request.Request(BASE+path,data=data,
        headers={'Content-Type':'application/json'}),timeout=timeout)


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--model',required=True,help='Exact already-installed Ollama model name')
    p.add_argument('--baseline-ref',default='ecaa0ed')
    p.add_argument('--repeats',type=int,choices=range(1,4),default=2)
    a=p.parse_args()
    with request('/api/ps') as r:
        if json.load(r).get('models'):raise SystemExit('Local inference already active; no load started')
    with request('/api/tags') as r:
        names={m['name'] for m in json.load(r).get('models',[])}
    if a.model not in names:raise SystemExit('Model is not installed; no download attempted')
    payload=dict(model=a.model,stream=True,keep_alive=0,think=False,
                 prompt='Write a numbered list of short observations about machining tolerances.',
                 options=dict(num_predict=512,num_ctx=2048,temperature=0))
    process=None
    started=ended=first=None
    with tempfile.TemporaryFile(mode='w+') as output:
        try:
            started=time.monotonic()
            with request('/api/generate',payload,timeout=90) as stream:
                for line in stream:
                    event=json.loads(line)
                    if event.get('error'):raise RuntimeError('Local inference failed')
                    if first is None and (event.get('response') or event.get('thinking')):
                        first=time.monotonic()
                        process=subprocess.Popen([sys.executable,'tools/qoe_workload_benchmark.py',
                            '--baseline-ref',a.baseline_ref,'--repeats',str(a.repeats)],
                            stdout=output,stderr=subprocess.DEVNULL)
                ended=time.monotonic()
            if process is None:raise RuntimeError('No inference tokens observed')
            finished_before_wait=process.poll() is not None
            process.wait(timeout=120)
            finished=time.monotonic()
            if process.returncode:raise RuntimeError('Benchmark failed')
            output.seek(0)
            report=json.load(output)
            report['local_inference_load']=dict(model=a.model,
                load_to_first_token_ms=round((first-started)*1000,1),
                generation_ms=round((ended-first)*1000,1),
                benchmark_window_ms=round((finished-first)*1000,1),
                overlap_ms=round((min(ended,finished)-first)*1000,1),
                benchmark_done_at_generation_end=finished_before_wait,
                scope='One bounded local generation; overlap is not per-sample attribution')
            print(json.dumps(report,indent=2))
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:process.wait(timeout=5)
                except subprocess.TimeoutExpired:process.kill();process.wait()


if __name__=='__main__':main()
