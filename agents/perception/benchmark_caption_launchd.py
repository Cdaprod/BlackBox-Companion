"""One-shot synthetic launchd caption test; no persistent service or new port.

Replicate the installed service scheduling class, interpreter, environment and
working directory without replacing the production encoder. The temporary
job is removed and indexing admission restored on every exit.
"""
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from benchmark_mvge import ROOT,SITE,api,active,pressure
from benchmark_mvge_semantics import CHECKPOINT,bridge_residency,fixtures
from qualify_frame_captioner import OUTPUT
from commission_mvge import PLIST,LAUNCHCTL

def child():
    from caption_provider import CaptionProvider
    provider=CaptionProvider(CHECKPOINT,OUTPUT,pressure)
    images=[sheet.crop((j*256,0,(j+1)*256,256)) for sheet,_ in fixtures(4) for j in range(3)]
    started=time.perf_counter()
    result=provider.generate(images)
    valid=sum(isinstance(c,str) for c in result['captions'])
    print(json.dumps({'frames':len(images),'valid':valid,'seconds':time.perf_counter()-started,
        'inference_seconds':result['inference_seconds'],'pressure':pressure(),
        'qualification_digest':result['qualification_digest']}),flush=True)
    if valid!=len(images) or pressure()!='normal':raise RuntimeError('Synthetic launchd qualification failed')

def launch_probe():
    installed=plistlib.loads(PLIST.read_bytes())
    process_type=installed.get('ProcessType','Standard')
    if '--process-type' in sys.argv:
        index=sys.argv.index('--process-type')
        process_type=sys.argv[index+1]
        if process_type not in ('Background','Adaptive','Standard'):raise ValueError('Invalid diagnostic process type')
    python=SITE.parents[2]/'bin/python'
    assert python.is_file()
    allowed={'HOME','PATH','TMPDIR','LANG','LC_ALL','HF_HOME','HF_HUB_OFFLINE','TRANSFORMERS_OFFLINE','PYTHONUNBUFFERED'}
    env={k:v for k,v in installed.get('EnvironmentVariables',{}).items() if k in allowed}
    env.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',PYTHONUNBUFFERED='1')
    domain=f'gui/{os.getuid()}'
    label=f'dev.cdaprod.companion.caption-fixture-{os.getpid()}'
    target=domain+'/'+label
    with tempfile.TemporaryDirectory(prefix='caption-launchd-',dir=ROOT/'.runtime') as raw:
        root=Path(raw);out=root/'stdout';err=root/'stderr';plist=root/'probe.plist'
        job={'Label':label,'ProgramArguments':[str(python),str(Path(__file__).resolve()),'--child'],
            'EnvironmentVariables':env,'WorkingDirectory':installed.get('WorkingDirectory',str(ROOT)),
            'ProcessType':process_type,'RunAtLoad':True,'KeepAlive':False,
            'StandardOutPath':str(out),'StandardErrorPath':str(err)}
        plist.write_bytes(plistlib.dumps(job));os.chmod(plist,0o600)
        # Never unload or change the production label.
        result=subprocess.run([LAUNCHCTL,'print',target],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=8)
        if result.returncode==0:raise RuntimeError('Temporary label collision')
        attempted=False
        try:
            attempted=True
            subprocess.run([LAUNCHCTL,'bootstrap',domain,str(plist)],check=True,timeout=25,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            print('Synthetic job started with ProcessType',job['ProcessType'],flush=True)
            deadline=time.monotonic()+100
            while time.monotonic()<deadline:
                state=subprocess.run([LAUNCHCTL,'print',target],capture_output=True,text=True,timeout=8)
                lines=[line.strip() for line in state.stdout.splitlines()]
                if state.returncode==0 and 'state = not running' in lines and any(x.startswith('last exit code =') and 'never' not in x for x in lines):
                    print('Synthetic job exit',[x for x in lines if x.startswith('last exit code =')][:1],flush=True)
                    break
                time.sleep(2)
            else:raise RuntimeError('Synthetic launchd deadline')
            if out.is_file():
                lines=out.read_text(errors='replace').splitlines()
                for line in reversed(lines):
                    try:report=json.loads(line)
                    except ValueError:continue
                    if isinstance(report,dict) and set(report)=={'frames','valid','seconds','inference_seconds','pressure','qualification_digest'}:
                        print(json.dumps(report),flush=True)
                        if report['frames']==report['valid']==12 and report['pressure']=='normal':return
            if err.is_file():
                # Only synthetic job output and allowlisted diagnostic messages.
                for line in err.read_text(errors='replace').splitlines():
                    if line.startswith(('WARNING:root:Caption worker deadline:','WARNING:root:Caption worker failure:')):
                        print(line[:200],flush=True)
            raise RuntimeError('Synthetic launchd qualification failed')
        finally:
            if attempted:
                subprocess.run([LAUNCHCTL,'bootout',target],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
                check=subprocess.run([LAUNCHCTL,'print',target],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=8)
                if check.returncode==0:raise RuntimeError('Temporary job removal unverified')
                print('Temporary launchd job removed',flush=True)

def main():
    if api('/api/media/index/performance').get('maintenance') is not False:raise RuntimeError('Maintenance unavailable')
    paused=False
    try:
        paused=True;assert api('/api/media/index/maintenance?enabled=true',True)['maintenance']
        deadline=time.monotonic()+180
        while True:
            count=active();gate=api('/api/media/index/maintenance?enabled=true',True)
            print('Drain',count,flush=True)
            if count==0 and not gate['active_batches'] and not gate['keyword_busy']:break
            if time.monotonic()>deadline:raise RuntimeError('Drain deadline')
            time.sleep(5)
        for _ in range(20):
            if pressure()=='normal' and bridge_residency()==0:break
            time.sleep(4)
        else:raise RuntimeError('Insufficient available memory')
        launch_probe()
    finally:
        if paused:
            for _ in range(3):
                try:
                    if not api('/api/media/index/maintenance?enabled=false',True)['maintenance']:
                        print('Production admission restored',flush=True);break
                except Exception:time.sleep(3)
            else:raise RuntimeError('Admission restoration unverified')

if __name__=='__main__':
    if '--child' in sys.argv:child()
    else:main()
