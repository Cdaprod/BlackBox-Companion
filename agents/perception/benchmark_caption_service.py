"""Bounded isolated HTTP test of the actual qualified caption model.

Uses the current production visual encoder's memory residency, but does not
replace its service or publish any catalog caption. One controlled maintenance
interval is used to avoid concurrent heavy model loading during commissioning.
"""
import base64,hashlib,io,json,os,sys,threading,time,urllib.request
from benchmark_mvge import ROOT,SITE,api,active,pressure
from benchmark_mvge_semantics import CHECKPOINT,bridge_residency
from qualify_frame_captioner import OUTPUT
from benchmark_caption_grounding import current_samples

def probe():
    sys.path.insert(0,str(SITE));os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    from service import make_server
    from caption_provider import CaptionProvider
    from commission_mvge import local_encoder
    from dataclasses import dataclass
    @dataclass(frozen=True)
    class Space:dimensions:int=256
    class FixtureVisual:
        space=Space()
        max_batch=12
        def query(self,text):return [1.]+[0.]*255
    if '--launch-context' in sys.argv:
        from benchmark_mvge_semantics import fixtures
        samples=[]
        for sheet,expected in fixtures(4):
            for j in range(3):
                stream=io.BytesIO();sheet.crop((j*256,0,(j+1)*256,256)).save(stream,'JPEG',quality=86)
                samples.append(({'candidate':None},base64.b64encode(stream.getvalue()).decode()))
    else:
        samples=current_samples()
        if len(samples)!=24:raise RuntimeError('24 current qualification frames required')
    provider=CaptionProvider(CHECKPOINT,OUTPUT,pressure)
    credential='synthetic-caption-test-'+os.urandom(24).hex()
    server=make_server(FixtureVisual(),credential,0,captioner=provider)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    def call(path,body=None):
        req=urllib.request.Request('http://127.0.0.1:'+str(server.server_port)+path,
            data=None if body is None else json.dumps(body).encode(),
            headers={'Authorization':'Bearer '+credential,'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=120) as response:return json.load(response)
    try:
        assert call('/capabilities')['captioning']==provider.capabilities()
        frames=[f for _,f in samples]
        began=time.perf_counter();result=call('/captions',{'frames':frames});elapsed=time.perf_counter()-began
        assert result['frame_sha256']==[hashlib.sha256(base64.b64decode(f,validate=True)).hexdigest() for f in frames]
        valid=sum(isinstance(x,str) for x in result['captions'])
        assert len(result['captions'])==len(samples) and valid==len(samples) and pressure()=='normal'
        assert call('/health')['state']=='ready'
        assert local_encoder('/health')['state']=='ready'
        print(json.dumps({'frames':len(samples),'valid':valid,'seconds':elapsed,'inference_seconds':result['inference_seconds'],
            'caption_rate':round(valid*3600/elapsed),'exact_repeat':sum(x==item['candidate'] for x,(item,_) in zip(result['captions'],samples)),
            'pressure':pressure(),'qualification_digest':result['qualification_digest'],'published':0}),flush=True)
    finally:server.shutdown();server.server_close();thread.join(3)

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
        probe()
    finally:
        if paused:
            for _ in range(3):
                try:
                    if not api('/api/media/index/maintenance?enabled=false',True)['maintenance']:
                        print('Production admission restored',flush=True);break
                except Exception:time.sleep(3)
            else:raise RuntimeError('Admission restoration unverified')
if __name__=='__main__':
    # Match the installed service's actual interpreter, not a mixed sys.path.
    runtime=SITE.parents[2]
    from pathlib import Path
    if '--launch-context' in sys.argv and '--context-ready' not in sys.argv:
        import plistlib
        from commission_mvge import PLIST
        j=plistlib.loads(PLIST.read_bytes())
        allowed={'HOME','PATH','TMPDIR','LANG','LC_ALL','HF_HOME','HF_HUB_OFFLINE','TRANSFORMERS_OFFLINE','PYTHONUNBUFFERED'}
        # Copy only non-secret configuration from the existing LaunchAgent.
        # This reproduces interpreter/environment/cwd, not launchd QoS.
        env={k:v for k,v in j.get('EnvironmentVariables',{}).items() if k in allowed}
        env.setdefault('HOME',str(Path.home()))
        env.setdefault('PATH','/usr/bin:/bin')
        script=Path(__file__).resolve()
        if j.get('WorkingDirectory'):os.chdir(j['WorkingDirectory'])
        python=runtime/'bin/python'
        os.execve(str(python),[str(python),str(script),*sys.argv[1:],'--context-ready'],env)
    if Path(sys.prefix).resolve()!=runtime.resolve():
        python=runtime/'bin/python'
        os.execv(str(python),[str(python),__file__,*sys.argv[1:]])
    main()
