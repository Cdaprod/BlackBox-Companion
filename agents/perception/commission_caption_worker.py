"""Guarded activation of the prepared-caption worker, preserving the visual index.

No new port, credentials, model downloads, Photos authorization or source writes.
Rollback to the prior bridge is allowed only before activation can have committed.
"""
import base64,hashlib,io,json,os,plistlib,subprocess,sys,time
from pathlib import Path
from launchd_registration import unload as unload_registration, bootstrap as bootstrap_registration
from benchmark_mvge import ROOT,SITE,api,active,pressure,reference,fixture,bridge,DOCKER,CONTAINER
from benchmark_mvge_semantics import CHECKPOINT,bridge_residency,fixtures
from qualify_frame_captioner import OUTPUT
from commission_mvge import PLIST,LABEL,LAUNCHCTL,NEW as BASE,run,inspect,env,mounts,others,ready,snap,drain,atomic,local_encoder

TAG='blackbox-companion-bridge-candidate:mvge-caption-20261208'
OLD='sha256:fa4291b0920366480ff003fb1a0fd8baf4ee2e10adf289bf538cc71d875d586f'
BACKUP=ROOT/'.runtime/mvge-caption-20261208'
OVERRIDE=BACKUP/'candidate.yaml'
NEW=BASE+['-f',str(OVERRIDE)]
KEY='prepared_caption_inference_v1'
QUALIFICATION='080f76c47cd5eacaa7597381b6452bc61ada6cd4128fa8af4f3fdcd78db1f87a'

def activation():
    return bridge("""import os,sqlite3,json
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
r=d.execute("SELECT value FROM retrieval_metadata WHERE key='prepared_caption_inference_v1'").fetchone()
print(json.dumps(r[0] if r else None))""")

def restart():
    subprocess.run([LAUNCHCTL,'kickstart','-k',f'gui/{os.getuid()}/{LABEL}'],check=True,timeout=30)

def reload_job():
    # Only the already-authorized, existing LaunchAgent is replaced.
    domain=f'gui/{os.getuid()}'
    unload_registration(domain,LABEL)
    bootstrap_registration(domain,LABEL,PLIST)

def restore_job(plist):
    domain=f'gui/{os.getuid()}'
    unload_registration(domain,LABEL)
    atomic(PLIST,plist)
    bootstrap_registration(domain,LABEL,PLIST)

def resume():
    for _ in range(3):
        try:
            if not api('/api/media/index/maintenance?enabled=false',True)['maintenance']:return
        except Exception:time.sleep(3)
    raise RuntimeError('Admission restoration unverified')

def main():
    before=inspect();assert before['Image']==OLD and before['State']['Health']['Status']=='healthy'
    assert activation() is None
    assert api('/api/media/index/performance')['maintenance'] is False
    assert 'MEDIA_SERIAL_BACKGROUND_MODELS=1' in env(before)
    expected=local_encoder('/space');old_caps=local_encoder('/capabilities')
    assert old_caps.get('execution',{}).get('engine')=='mlx' and 'captioning' not in old_caps
    old_plist=PLIST.read_bytes();configuration=plistlib.loads(old_plist);args=configuration['ProgramArguments']
    assert configuration.get('ProcessType')=='Background'
    qualified=dict(configuration,ProcessType='Standard')
    candidate_plist=plistlib.dumps(qualified)
    assert {k:v for k,v in qualified.items() if k!='ProcessType'}=={k:v for k,v in configuration.items() if k!='ProcessType'}
    service=Path(args[1]);assert service==ROOT/'.runtime/releases/encoder.nhCnP2Og/src/service.py'
    marker=service.with_name('caption-runtime.json');provider=service.with_name('caption_provider.py')
    assert not marker.exists() and not provider.exists()
    prior=service.read_bytes()
    assert b'ENABLE_SAMPLED_VIDEO = True' in prior and b'isolate_runtime()' in prior
    candidate=(ROOT/'agents/perception/service.py').read_text()
    assert candidate.count('ENABLE_SAMPLED_VIDEO = False')==1
    candidate=candidate.replace('ENABLE_SAMPLED_VIDEO = False','ENABLE_SAMPLED_VIDEO = True')
    BACKUP.mkdir(mode=0o700,parents=True,exist_ok=True)
    backup_file=BACKUP/'prior-service.py'
    if backup_file.exists():assert backup_file.read_bytes()==prior
    else:atomic(backup_file,prior)
    plist_backup=BACKUP/'prior-launchagent.plist'
    if plist_backup.exists():assert plist_backup.read_bytes()==old_plist
    else:atomic(plist_backup,old_plist)
    OVERRIDE.write_text('services:\n  blackbox-bridge:\n    image: '+TAG+'\n    environment:\n      MEDIA_PREPARED_CAPTION_INFERENCE: "1"\n')
    old=json.loads(run(BASE+['config','--format','json']))
    new=json.loads(run(NEW+['config','--format','json']))
    new['services']['blackbox-bridge']['image']=old['services']['blackbox-bridge']['image']
    assert new['services']['blackbox-bridge']['environment'].pop('MEDIA_PREPARED_CAPTION_INFERENCE')=='1'
    assert old==new
    candidate_id=run([DOCKER,'image','inspect','--format','{{.Id}}',TAG]).strip()
    assert candidate_id==os.environ['CAPTION_CANDIDATE_IMAGE_ID']
    other=others();start=snap()
    assert start['activated']==['enabled'] and start['policy']['enabled'] and start['policy']['semantic_enrichment']
    paused=changed=bridge_attempt=activation_attempt=success=plist_changed=False
    try:
        paused=True;drain(240);retained=snap()
        for _ in range(15):
            if pressure()=='normal' and bridge_residency()==0:break
            time.sleep(4)
        else:raise RuntimeError('Host residency or pressure unsuitable')
        changed=True
        atomic(provider,(ROOT/'agents/perception/caption_provider.py').read_bytes())
        atomic(marker,json.dumps({'checkpoint':str(CHECKPOINT),'qualification':str(OUTPUT)}).encode())
        atomic(service,candidate.encode())
        # Standard was the only tested launchd process type that completed
        # the synthetic caption workload within its bounded deadline.
        plist_changed=True
        atomic(PLIST,candidate_plist)
        reload_job();caps=ready(expected,True,timeout=240)
        cap=caps.get('captioning')
        assert cap and cap['qualification_digest']==QUALIFICATION and cap['max_frames']==24
        # Test actual installed route using generated images only.
        sys.path.insert(0,str(SITE))
        frames=[]
        for sheet,_ in fixtures(4):
            for j in range(3):
                stream=io.BytesIO();sheet.crop((j*256,0,(j+1)*256,256)).save(stream,'JPEG',quality=86)
                frames.append(base64.b64encode(stream.getvalue()).decode())
        began=time.perf_counter();result=local_encoder('/captions',{'frames':frames},timeout=120)
        assert result['qualification_digest']==QUALIFICATION and result['frame_sha256']==[hashlib.sha256(base64.b64decode(f)).hexdigest() for f in frames]
        assert len(result['captions'])==12 and all(isinstance(c,str) for c in result['captions'])
        print('Installed caption service verified: 12 synthetic frames',round(time.perf_counter()-began,3),'seconds',flush=True)
        # Verify the visual encoder's canonical space and numerical parity
        # after caption model cleanup, before any bridge replacement.
        oldref=json.loads((ROOT/'.runtime/mvge-mlx-benchmark/synthetic-reference.json').read_text())
        test=reference([fixture(i) for i in range(6)])
        assert test['space']==expected and len(test['vectors'])==6
        assert min(sum(x*y for x,y in zip(a,b)) for a,b in zip(test['vectors'],oldref['vectors']))>=.999
        assert sum(x*y for x,y in zip(test['query'],oldref['query']))>=.999
        assert local_encoder('/health')['memory_pressure']=='normal'
        assert plistlib.loads(PLIST.read_bytes())==qualified
        bridge_attempt=True
        subprocess.run(NEW+['up','-d','--no-deps','--no-build','--pull','never','blackbox-bridge'],cwd=ROOT,check=True,timeout=90,stdout=subprocess.DEVNULL)
        for _ in range(10):
            try:
                if api('/api/health') is not None:break
            except Exception:time.sleep(3)
        else:raise RuntimeError('Candidate bridge unavailable')
        after=inspect()
        assert after['Image']==candidate_id and sorted(x for x in env(after) if x!='MEDIA_PREPARED_CAPTION_INFERENCE=1')==env(before)
        assert mounts(after)==mounts(before) and others()==other
        current=snap();assert current['policy']==start['policy'] and current['activated']==start['activated']
        assert all(current['counts'][k]>=v for k,v in retained['counts'].items())
        assert bridge("""import os,sqlite3,json,sys
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True)
print(json.dumps(all(d.execute('SELECT 1 FROM media_analysis WHERE key=?',(x,)).fetchone() for x in json.load(sys.stdin))))""",retained['queued'])
        assert activation() is None
        resume()
        print('Compatible bridge verified; prior vectors',current['counts']['vectors'],'queued identities',len(retained['queued']),flush=True)
        # The new bridge understands all future lineage before activation.
        # After this point do not roll back to a bridge unable to validate it.
        activation_attempt=True
        activated=api('/api/media/index/prepared-captions/activation?enabled=true&qualification='+QUALIFICATION,True)
        assert activated=={'enabled':True,'qualification_digest':QUALIFICATION} and activation()==QUALIFICATION
        success=True
        print('Production inferred-caption worker activated',candidate_id,flush=True)
    finally:
        if not success:
            if activation_attempt:
                # A failed HTTP response may follow a committed activation.
                # Keep the lineage-aware bridge, disable future admission.
                try:api('/api/media/index/prepared-captions/activation?enabled=false',True)
                finally:resume()
                print('Activation unverified; compatible bridge retained, worker disabled if confirmed',flush=True)
            else:
                try:
                    if bridge_attempt:drain(180)
                    if changed:
                        atomic(service,prior);marker.unlink(missing_ok=True);provider.unlink(missing_ok=True)
                        if plist_changed:restore_job(old_plist)
                        else:restart()
                        ready(expected,True,timeout=240)
                    if bridge_attempt:subprocess.run(BASE+['up','-d','--no-deps','--no-build','--pull','never','blackbox-bridge'],cwd=ROOT,check=True,timeout=90,stdout=subprocess.DEVNULL)
                finally:
                    if paused:resume()
                print('Prior MLX runtime restored',flush=True)

if __name__=='__main__':main()
