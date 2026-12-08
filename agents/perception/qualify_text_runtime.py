"""Capture and compare the canonical text embedding runtime using synthetic inputs.

This does not install models, pull images, modify catalog vectors or restart
containers. Capture a baseline before a version change; compare after staging.
The receipt contains only generated text fixtures and their embeddings.
"""
import argparse
import hashlib
import json
import math
import os
import time
from pathlib import Path
from benchmark_mvge import ROOT,bridge

MODEL="all-minilm:22m"
DIGEST="1b226e2802dbb772b5fc32a58f103ca1804ef7501331012de126ab22f67475ef"
DIMENSIONS=384
FIXTURES=(
    "A red rectangle on a blue background.",
    "A blue circle on a red background.",
    "Water droplets collect on a green leaf.",
    "A person walks along a paved street.",
    "A mountain reflected in still water.",
    "A close-up of an electrical terminal block.",
    "A fast-moving train passes a railway platform.",
    "Warm sunlight illuminates an empty room.",
)
BASELINE=ROOT/'.runtime/runtime-qualification/text-embedding-baseline.json'

def snapshot(target):
    # Both targets are existing configured local services. Never follow a
    # user-provided URL, pull a model, or emit service configuration.
    return bridge("""import os,urllib.request,json,sys
data=json.load(sys.stdin)
key={'primary':'OLLAMA_URL','query':'QUERY_OLLAMA_URL'}[data['target']]
url=os.environ.get(key)
if not url:raise ValueError('Configured text runtime unavailable')
base=url.rstrip('/')
def call(path,body=None):
    req=urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=30) as response:return json.load(response)
def verify():
    matches=[m for m in call('/api/tags').get('models',[]) if m.get('name')==data['model']]
    if len(matches)!=1 or matches[0].get('digest','').removeprefix('sha256:')!=data['digest']:raise ValueError('Canonical text model digest mismatch')
verify()
version=call('/api/version')['version']
result=call('/api/embed',{'model':data['model'],'input':data['fixtures'],'truncate':False})
verify()
if call('/api/version')['version']!=version:raise ValueError('Runtime changed during qualification')
print(json.dumps({'version':version,'embeddings':result['embeddings']}))
""",{'target':target,'model':MODEL,'digest':DIGEST,'fixtures':FIXTURES},timeout=80)

def normalize(v):
    if len(v)!=DIMENSIONS or any(type(x) not in (int,float) or not math.isfinite(x) for x in v):raise ValueError('Invalid embedding')
    norm=math.sqrt(sum(x*x for x in v))
    if norm<=0:raise ValueError('Zero embedding')
    return [x/norm for x in v]

def receipt(target):
    data=snapshot(target)
    if len(data['embeddings'])!=len(FIXTURES):raise ValueError('Incomplete embedding batch')
    vectors=[normalize(v) for v in data['embeddings']]
    return {'schema':'canonical-text-runtime-v1','target':target,'model':MODEL,'digest':DIGEST,
        'dimensions':DIMENSIONS,'fixtures_sha256':hashlib.sha256(json.dumps(FIXTURES).encode()).hexdigest(),
        'runtime_version':data['version'],'vectors':vectors,'created':time.time()}

def compare(before,after):
    for key in ('schema','target','model','digest','dimensions','fixtures_sha256'):
        if before.get(key)!=after.get(key):raise ValueError('Embedding contract changed')
    a,b=before['vectors'],after['vectors']
    if len(a)!=len(FIXTURES) or len(b)!=len(a):raise ValueError('Invalid receipt length')
    a=list(map(normalize,a));b=list(map(normalize,b))
    cosine=[sum(x*y for x,y in zip(u,v)) for u,v in zip(a,b)]
    max_abs=max(abs(x-y) for u,v in zip(a,b) for x,y in zip(u,v))
    drift=max(abs(sum(x*y for x,y in zip(a[i],a[j]))-sum(x*y for x,y in zip(b[i],b[j]))) for i in range(len(a)) for j in range(len(a)))
    return {'previous_runtime':before['runtime_version'],'candidate_runtime':after['runtime_version'],
        'fixtures':len(a),'min_cosine':min(cosine),'max_absolute_error':max_abs,'max_pairwise_similarity_drift':drift,
        'passed':min(cosine)>=.99999 and max_abs<=.001 and drift<=.001}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('capture','compare'))
    parser.add_argument('--target',choices=('primary','query'),default='primary')
    parser.add_argument('--expect-version')
    args=parser.parse_args()
    path=BASELINE.with_name('text-embedding-'+args.target+'-baseline.json')
    if args.mode=='capture' and path.exists():raise RuntimeError('Baseline already exists; retain it for candidate comparison')
    current=receipt(args.target)
    if args.expect_version and current['runtime_version']!=args.expect_version:raise RuntimeError('Unexpected runtime version')
    if args.mode=='capture':
        path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        # Create-only, no replacement of an established baseline.
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as f:json.dump(current,f,allow_nan=False)
        print(json.dumps({k:v for k,v in current.items() if k!='vectors'}),flush=True)
    else:
        result=compare(json.loads(path.read_text()),current)
        print(json.dumps(result),flush=True)
        if not result['passed']:raise RuntimeError('Text embedding parity failed')

if __name__=='__main__':main()
