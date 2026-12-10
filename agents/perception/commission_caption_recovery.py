"""Host-only caption recovery. Default is read-only; --apply is a local operator action.
Preserves the existing bridge, model checkpoints, pairing, and published evidence.
"""
import argparse
import base64
import fcntl
import hashlib
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path
from benchmark_mvge import ROOT,SITE,api,bridge,pressure,reference,fixture
from commission_mvge import PLIST,LABEL,inspect,local_encoder,ready,drain,atomic
from commission_poster_studio import snapshot,resume,require
from launchd_registration import unload,bootstrap
from qualify_mvge import sequence_reference

FILES=('service.py','mlx_provider.py','caption_provider.py')
BRIDGE='sha256:f351f35040eb5c05ca5ab06636d940322b05b11d8b7cba2ab9e3ba40ee1f4f90'

def candidate_sources(old):
    data={name:(ROOT/'agents/perception'/name).read_bytes() for name in FILES}
    require(b'ENABLE_SAMPLED_VIDEO = True' in old.read_bytes(),'Previously commissioned video space required')
    require(data['service.py'].count(b'ENABLE_SAMPLED_VIDEO = False')==1,'Unexpected video admission source')
    data['service.py']=data['service.py'].replace(b'ENABLE_SAMPLED_VIDEO = False',b'ENABLE_SAMPLED_VIDEO = True')
    for name,raw in data.items():compile(raw,name,'exec')
    return data

def preflight():
    source_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    for name in FILES:
        require(subprocess.check_output(['git','show',source_commit+':agents/perception/'+name],cwd=ROOT)==(ROOT/'agents/perception'/name).read_bytes(),'Commit host changes before commissioning')
    before=inspect()
    require(before['Image']==BRIDGE and before['State']['Health']['Status']=='healthy','Expected verified bridge required')
    raw=PLIST.read_bytes();cfg=plistlib.loads(raw)
    require(cfg['Label']==LABEL and cfg['ProcessType']=='Standard','Existing Standard perception registration required')
    require(cfg.get('KeepAlive') is True,'Supervised restart required for bounded in-process inference')
    old=Path(cfg['ProgramArguments'][1]).resolve()
    require(old==ROOT/'.runtime/releases/encoder-caption-recovery-96aa2d361969/src/service.py','Unexpected installed host; reassess')
    data=candidate_sources(old)
    for marker in ('mlx-runtime.json','caption-runtime.json'):
        config=json.loads(old.with_name(marker).read_text())
        for key in ('checkpoint','qualification'):
            require(Path(config[key]).exists(),'Pinned local model or qualification missing')
    caps=local_encoder('/capabilities');space=local_encoder('/space')
    require(caps.get('video') and caps.get('execution',{}).get('engine')=='mlx' and caps.get('captioning'),'Qualified current runtime required')
    require(api('/api/media/index/performance')['maintenance'] is False,'Maintenance already active')
    retained=snapshot()
    require(retained['poster_activation'] and retained['activation'] and retained['independent']==[0,0,0],'Existing activation and idle independent work required')
    print(json.dumps({'bridge':before['Image'],'host_changed':[n for n in FILES if old.with_name(n).read_bytes()!=data[n]],
          'vectors':len(retained['vectors']),'posters':retained['posters'],'caption_lineage':len(retained['captions']),
          'pressure':pressure()}),flush=True)
    return raw,cfg,old,data,caps,space,before['Id']

def preserve(old,new):
    for k in ('vectors','captions','keeps','poster_ids'):
        require(set(old[k])<=set(new[k]),'Lost '+k)
    for k in ('policy','activation','poster_activation'):
        require(old[k]==new[k],k+' changed')

def verify_model(caps,space,prior_sequence):
    sys.path.insert(0,str(SITE))
    from PIL import Image,ImageDraw
    from caption_provider import valid_caption
    frames=[]
    for color in ('blue','green','orange'):
        im=Image.new('RGB',(256,256),color)
        ImageDraw.Draw(im).rectangle((40,40,180,180),fill='white')
        buf=io.BytesIO();im.save(buf,'JPEG',quality=86);frames.append(base64.b64encode(buf.getvalue()).decode())
    for size in (1,3):
        sent=frames[:size];start=time.monotonic()
        reply=local_encoder('/captions',{'frames':sent},timeout=100)
        require(reply.get('qualification_digest')==caps['captioning']['qualification_digest'],'Caption qualification changed')
        require(reply.get('frame_sha256')==[hashlib.sha256(base64.b64decode(f)).hexdigest() for f in sent],'Caption frame identity changed')
        require(len(reply['captions'])==size and all(valid_caption(c) for c in reply['captions']),'Synthetic caption incomplete')
        print('Synthetic captions verified',size,round(time.monotonic()-start,2),'seconds',flush=True)
    baseline=json.loads((ROOT/'.runtime/mvge-mlx-benchmark/synthetic-reference.json').read_text())
    require(baseline['space']==space,'Baseline visual space mismatch')
    observed=reference([fixture(i) for i in range(6)])
    require(observed['space']==space and len(observed['vectors'])==6,'Visual space mismatch')
    cosine=lambda a,b:sum(x*y for x,y in zip(a,b))
    visual=min(cosine(a,b) for a,b in zip(observed['vectors'],baseline['vectors']))
    query=cosine(observed['query'],baseline['query'])
    require(visual>=.999 and query>=.999 and pressure()=='normal','Visual/query parity or pressure check failed')
    sequence=sequence_reference([fixture(i) for i in range(3)])
    require(sequence['space']==prior_sequence['space'] and len(sequence['vector'])==len(prior_sequence['vector'])==256,'Sequence space changed')
    sequence_cosine=cosine(sequence['vector'],prior_sequence['vector'])
    require(sequence_cosine>=.999 and pressure()=='normal','Sequence parity or pressure check failed')
    # Exercise both directions repeatedly in the actual supervised process.
    # A standalone caption benchmark cannot prove visual/caption residency swaps.
    reply=local_encoder('/captions',{'frames':frames},timeout=100)
    require(reply.get('qualification_digest')==caps['captioning']['qualification_digest']
        and reply.get('frame_sha256')==[hashlib.sha256(base64.b64decode(f)).hexdigest() for f in frames]
        and len(reply['captions'])==3 and all(valid_caption(c) for c in reply['captions']),
        'Repeated caption residency transition failed')
    repeated=reference([fixture(i) for i in range(6)])
    repeat_cosine=min(cosine(a,b) for a,b in zip(repeated['vectors'],baseline['vectors']))
    require(repeated['space']==space and len(repeated['vectors'])==6 and repeat_cosine>=.999
        and pressure()=='normal','Repeated visual residency transition failed')
    return {'visual_cosine':visual,'query_cosine':query,'sequence_cosine':sequence_cosine,
        'repeated_visual_cosine':repeat_cosine,'synthetic_captions':7}

def apply():
    with (ROOT/'.runtime/creative-channel-cutover.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        raw,cfg,old,data,caps,space,container=preflight()
        digest=hashlib.sha256(b''.join(data[n] for n in FILES)).hexdigest()
        release=ROOT/'.runtime/releases'/('encoder-caption-recovery-'+digest[:12])
        require(not release.exists(),'Candidate already staged; inspect its receipt before retrying')
        release.mkdir(mode=0o700)
        shutil.copytree(old.parent,release/'src',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        new=release/'src/service.py'
        for name,content in data.items():atomic(new.with_name(name),content)
        changed_cfg=dict(cfg);changed_cfg['ProgramArguments']=list(cfg['ProgramArguments']);changed_cfg['ProgramArguments'][1]=str(new)
        atomic(release/'prior-launchagent.plist',raw)
        source_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
        receipt={'state':'staged','source_commit':source_commit,'source_digest':digest,'files':{n:hashlib.sha256(data[n]).hexdigest() for n in FILES}}
        atomic(release/'receipt.json',json.dumps(receipt).encode())
        domain=f'gui/{os.getuid()}';paused=changed=success=False
        try:
            paused=True;drain(240)
            retained=snapshot()
            require(retained['independent']==[0,0,0] and pressure()=='normal','Independent work or host pressure prevents update')
            require(local_encoder('/health')['state']=='ready','Existing host not idle')
            require(PLIST.read_bytes()==raw,'Registration changed concurrently')
            sys.path.insert(0,str(SITE))
            prior_sequence=sequence_reference([fixture(i) for i in range(3)])
            require(pressure()=='normal','Host pressure changed during baseline')
            changed=True
            unload(domain,LABEL);atomic(PLIST,plistlib.dumps(changed_cfg));bootstrap(domain,LABEL,PLIST)
            require(ready(space,True,timeout=180)==caps,'Runtime capability mismatch')
            result=verify_model(caps,space,prior_sequence)
            preserve(retained,snapshot())
            require(inspect()['Id']==container,'Bridge unexpectedly changed')
            receipt.update(result,state='verified')
            atomic(release/'receipt.json',json.dumps(receipt).encode())
            success=True
            print('Host caption recovery verified; bridge unchanged',flush=True)
        finally:
            try:
                if not success and changed:
                    unload(domain,LABEL);atomic(PLIST,raw);bootstrap(domain,LABEL,PLIST)
                    require(ready(space,True,timeout=180)==caps,'Prior host recovery unverified')
                    receipt['state']='rolled_back';atomic(release/'receipt.json',json.dumps(receipt).encode())
                    print('Prior host restored',flush=True)
            finally:
                if paused:resume()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true',help='Locally authorize host-only update and synthetic parity tests')
    args=parser.parse_args()
    if args.apply:apply()
    else:preflight()
