"""Operator-run upgrade of the existing encoder, reusing the commissioned model/venv.
No package downloads, new services, Photos access or permission changes.
Requires the bridge maintenance API and the real logged-in macOS session.
"""
import argparse,fcntl,json,math,os,plistlib,shutil,subprocess,tempfile,time,urllib.request
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
LABEL='dev.cdaprod.companion.perception'
DOMAIN=f'gui/{os.getuid()}'
PLIST=Path.home()/'Library/LaunchAgents'/f'{LABEL}.plist'
DOCKER='/Applications/Docker.app/Contents/Resources/bin/docker'
CONTAINER='blackbox-companion-blackbox-bridge-1'

def gate(enabled):
    code="""import json,os,sqlite3,sys,urllib.request
req=urllib.request.Request('http://127.0.0.1:8795/api/media/index/maintenance?enabled='+sys.argv[1],data=b'',method='POST',headers={'Authorization':'Bearer '+os.environ['BRIDGE_TOKEN']})
with urllib.request.urlopen(req,timeout=35) as res:status=json.load(res)
if status.get('maintenance')!=(sys.argv[1]=='true'):raise RuntimeError('Maintenance acknowledgement mismatch')
c=sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro',uri=True,timeout=5)
status['sampling_jobs']=c.execute("SELECT count(*) FROM media_analysis WHERE state IN ('sampling','running')").fetchone()[0]
print(json.dumps(status))
"""
    last=None
    for attempt in range(3):
        try:
            result=subprocess.run([DOCKER,'exec',CONTAINER,'python','-c',code,str(enabled).lower()],capture_output=True,text=True,timeout=50,check=True)
            return json.loads(result.stdout)
        except (subprocess.TimeoutExpired,subprocess.CalledProcessError) as error:
            last=error
            detail=error.stderr or ''
            if isinstance(detail,bytes):detail=detail.decode(errors='replace')
            if any(x in detail for x in ('HTTP Error 401','HTTP Error 403','HTTP Error 404','HTTP Error 422')):
                raise RuntimeError('Bridge maintenance API rejected the request; verify the deployed bridge and credentials') from None
            print(f'Bridge maintenance request temporarily unavailable ({attempt+1}/3; requested pause={enabled}).',flush=True)
            if attempt<2:time.sleep(3)
    raise RuntimeError(f'Unable to confirm bridge maintenance state {enabled}; check bridge health and retry the maintenance request explicitly.') from last

def request(path,token,body=None,timeout=90):
    req=urllib.request.Request('http://127.0.0.1:11436'+path,
        data=None if body is None else json.dumps(body).encode(),
        headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=timeout) as res:return json.load(res)

def launch(action,*args):
    subprocess.run(['/bin/launchctl',action,*args],check=True)

def await_space(token,expected=None):
    deadline=time.monotonic()+720
    last_report=0.
    while time.monotonic()<deadline:
        try:result=request('/space',token,timeout=15)
        except OSError:
            if time.monotonic()-last_report>15:
                try:health=request('/health',token,timeout=5)
                except OSError:health={'state':'listener_pending'}
                if health.get('state')=='failed':raise RuntimeError('Encoder initialization failed: '+str(health.get('error_type')))
                print('Encoder startup:',health.get('state','unknown'),flush=True)
                last_report=time.monotonic()
            time.sleep(4);continue
        if expected is not None and result!=expected:raise RuntimeError('Embedding space changed')
        return result
    raise RuntimeError('Encoder did not become reachable')

def atomic_source(path,data):
    fd,tmp=tempfile.mkstemp(prefix='.companion-encoder-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:f.write(data)
        os.chmod(tmp,path.stat().st_mode & 0o777)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def commission(probe_multimodal=False,enable_video=False):
    subprocess.run(['/bin/launchctl','print',DOMAIN+'/'+LABEL],stdout=subprocess.DEVNULL,check=True)
    prior=PLIST.read_bytes()
    config=plistlib.loads(prior)
    args=config['ProgramArguments']
    if config['Label']!=LABEL or len(args)<4 or args[2]!='--config':raise RuntimeError('Unexpected LaunchAgent')
    python,service,_,secret=args[:4]
    service=Path(service).resolve(strict=True)
    if not service.is_relative_to(ROOT/'.runtime/releases') or service.name!='service.py':raise RuntimeError('Unexpected encoder release')
    if not Path(python).is_file() or not Path(secret).is_file():raise RuntimeError('Existing encoder environment unavailable')
    token=json.loads(Path(secret).read_text())['token']
    fixture_code="""from PIL import Image
import io,base64,json
items=[]
for color in ('red','green','blue'):
 out=io.BytesIO();Image.new('RGB',(256,144),color).save(out,'JPEG')
 items.append(base64.b64encode(out.getvalue()).decode())
print(json.dumps(items))
"""
    fixtures=json.loads(subprocess.check_output([python,'-c',fixture_code],text=True,timeout=20))
    stage=Path(tempfile.mkdtemp(prefix='encoder-batched.',dir=ROOT/'.runtime/releases'))
    os.chmod(stage,0o700)
    files=('service.py','embedding_provider.py')
    backup=stage/'previous-source';backup.mkdir(mode=0o700)
    for f in files:
        shutil.copy2(ROOT/'agents/perception'/f,stage/f)
        shutil.copy2(service.parent/f,backup/f)
    if probe_multimodal:
        candidate=stage/'service.py'
        source=candidate.read_text()
        marker='ENABLE_SYNTHETIC_MULTIMODAL = False'
        if source.count(marker)!=1:raise RuntimeError('Unexpected synthetic commissioning contract')
        candidate.write_text(source.replace(marker,'ENABLE_SYNTHETIC_MULTIMODAL = True',1))
    if enable_video:
        candidate=stage/'service.py';source=candidate.read_text()
        marker='ENABLE_SAMPLED_VIDEO = False'
        if source.count(marker)!=1:raise RuntimeError('Unexpected video commissioning contract')
        candidate.write_text(source.replace(marker,'ENABLE_SAMPLED_VIDEO = True',1))
    (stage/'prior-launchagent.plist').write_bytes(prior)
    gated=False;switched=False
    try:
        gated=True
        print('Pausing analysis admission; preserving queued jobs.',flush=True)
        deadline=time.monotonic()+240
        while time.monotonic()<deadline:
            status=gate(True)
            if not status['active_batches'] and not status['keyword_busy'] and not status['sampling_jobs']:break
            print(f'Draining: {status["active_batches"]} active batches, {status["sampling_jobs"]} sampling/running jobs.',flush=True)
            time.sleep(4)
        else:raise RuntimeError('Native analysis has not drained')
        print('Checking existing encoder after analysis drains.',flush=True)
        expected=await_space(token)
        baseline=request('/images',token,{'frames':fixtures},timeout=180)
        if baseline['space']!=expected:raise RuntimeError('Baseline embedding space differs')
        query_fixture='a red rectangle moves across a dark scene'
        if probe_multimodal or enable_video:
            baseline_query=request('/query',token,{'query':query_fixture},timeout=180)
            if baseline_query['space']!=expected:raise RuntimeError('Baseline query space differs')
        if PLIST.read_bytes()!=prior:raise RuntimeError('LaunchAgent changed independently')
        # Preserve the registered job and its plist; no bootout/bootstrap.
        for f in files:
            if (service.parent/f).read_bytes()!=(backup/f).read_bytes():raise RuntimeError('Installed source changed independently')
        switched=True
        for f in files:atomic_source(service.parent/f,(stage/f).read_bytes())
        print('Restarting the registered encoder, without changing its LaunchAgent.',flush=True)
        launch('kickstart','-k',DOMAIN+'/'+LABEL)
        await_space(token,expected)
        caps=request('/capabilities',token,timeout=5)
        if caps['image_batch_max']<6 or caps['image_batch_forward'] is not True:raise RuntimeError('Batch contract unavailable')
        start=time.monotonic()
        result=request('/images',token,{'frames':fixtures*2},timeout=180)
        if result['space']!=expected or len(result['vectors'])!=6:raise RuntimeError('Incompatible batch output')
        for i,v in enumerate(result['vectors']):
            baseline_vector=baseline['vectors'][i%3]
            if len(v)!=len(baseline_vector) or len(v)!=expected['dimensions']:raise RuntimeError('Dimension changed')
            cosine=sum(a*b for a,b in zip(v,baseline_vector))/math.sqrt(sum(a*a for a in v)*sum(b*b for b in baseline_vector))
            if not math.isfinite(cosine) or cosine<0.995:raise RuntimeError('Batched vector differs from commissioned space')
        batch=result.get('batch',{})
        if batch.get('images')!=6 or not isinstance(batch.get('forward_passes'),int) or not 1<=batch['forward_passes']<=6:raise RuntimeError('Missing actual batch telemetry')
        if batch.get('pressure')=='normal' and batch['forward_passes']!=1:raise RuntimeError('Normal-pressure batch was not encoded in one pass')
        print('Batched encoder verified: six synthetic images, unchanged space, seconds',round(time.monotonic()-start,2),flush=True)
        print('Actual batch telemetry:',json.dumps(batch),flush=True)
        if enable_video:
            if caps.get('video') is not True or caps.get('audio') or caps.get('video_contract')!='ordered-three-frame-video-v1':raise RuntimeError('Sampled video capability mismatch')
            candidate_query=request('/query',token,{'query':query_fixture},timeout=180)
            if candidate_query['space']!=expected:raise RuntimeError('Query space changed')
            a=baseline_query['vectors'][0];b=candidate_query['vectors'][0]
            if len(a)!=len(b) or len(a)!=expected['dimensions']:raise RuntimeError('Query dimensions changed')
            similarity=sum(x*y for x,y in zip(a,b))/math.sqrt(sum(x*x for x in a)*sum(y*y for y in b))
            if not math.isfinite(similarity) or similarity<.995:raise RuntimeError('Existing query vector is incompatible')
            timestamps=[0.,.5,1.]
            receipt=request('/video-sequence',token,{'frames':fixtures,'timestamps':timestamps},timeout=180)
            sequence_space={**expected,'modality':'sampled_video_sequence','prompt_version':'ordered-three-frame-video-v1'}
            vectors=receipt.get('vectors',[])
            if receipt.get('space')!=sequence_space or receipt.get('timestamps')!=timestamps or receipt.get('coverage')!='ordered_sampled_frames' or len(vectors)!=1 or len(vectors[0])!=expected['dimensions'] or not all(math.isfinite(x) for x in vectors[0]) or abs(math.sqrt(sum(x*x for x in vectors[0]))-1)>.001:raise RuntimeError('Video sequence contract failed')
            print('Sampled video production contract verified:',json.dumps({k:v for k,v in receipt.items() if k!='vectors'}),flush=True)
        if probe_multimodal:
            if caps.get('synthetic_multimodal_probe') is not True or caps.get('audio') or caps.get('video'):
                raise RuntimeError('Synthetic-only commissioning capability mismatch')
            candidate_query=request('/query',token,{'query':query_fixture},timeout=180)
            if candidate_query['space']!=expected:raise RuntimeError('Query space changed')
            a=baseline_query['vectors'][0];b=candidate_query['vectors'][0]
            if len(a)!=len(b) or len(a)!=expected['dimensions']:raise RuntimeError('Query dimensions changed')
            similarity=sum(x*y for x,y in zip(a,b))/math.sqrt(sum(x*x for x in a)*sum(y*y for y in b))
            if not math.isfinite(similarity) or similarity<.995:raise RuntimeError('Existing query vector is incompatible')
            for modality in ('audio','video'):
                print('Testing resident model synthetic',modality,flush=True)
                report=request('/probe-modality',token,{'modality':modality},timeout=180)
                if report.get('state')!='verified' or report.get('modality')!=modality or report.get('synthetic_only') is not True or report.get('dimensions')!=expected['dimensions'] or not math.isfinite(report.get('norm',0)) or abs(report.get('norm',0)-1)>.001:
                    raise RuntimeError('Invalid synthetic modality evidence')
                print('Synthetic modality receipt:',json.dumps(report),flush=True)
            print('Synthetic-only multimodal tests passed; restoring production visual encoder.',flush=True)
            # Intentionally restore the previously commissioned runtime even on success.
        else:switched=False
    finally:
        try:
            if switched:
                for f in files:atomic_source(service.parent/f,(backup/f).read_bytes())
                print('Previous encoder source restored; checking service recovery.',flush=True)
                launch('kickstart','-k',DOMAIN+'/'+LABEL)
                await_space(token,expected)
                print('Previous encoder verified operational',flush=True)
        finally:
            if gated:
                gate(False)
                print('Bridge analysis admission resumed.',flush=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--enable-video',action='store_true',help='Commission bounded sampled-video production route; audio remains disabled')
    modes.add_argument('--probe-multimodal',action='store_true',help='Temporarily validate synthetic audio/video with the resident model; always restore the original release')
    args=parser.parse_args()
    lock_path=ROOT/'.runtime/releases/.encoder-commission.lock'
    with lock_path.open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RuntimeError('Another encoder commissioning instance is active') from None
        commission(args.probe_multimodal,args.enable_video)

if __name__=='__main__':main()
