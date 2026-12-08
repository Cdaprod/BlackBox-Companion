"""Single guarded cutover of the qualified local MLX encoder and provenance-aware bridge."""
from benchmark_mvge import ROOT,SITE,MODEL,bridge,api,active,pressure,reference,fixture,DOCKER,CONTAINER
from qualify_mvge import RECEIPT,sequence_reference
import json,os,plistlib,subprocess,time,math,sys
from pathlib import Path

COMPOSE="/Applications/Docker.app/Contents/Resources/cli-plugins/docker-compose"
LABEL="dev.cdaprod.companion.perception"
LAUNCHCTL="/bin/launchctl"
PLIST=Path.home()/"Library/LaunchAgents"/(LABEL+".plist")
OVERRIDE=ROOT/".runtime/mvge-mlx-20261207/candidate.yaml"
TAG="blackbox-companion-bridge-candidate:mvge-mlx-20261207"
BASE=[COMPOSE,"-p","blackbox-companion","-f","bridge/compose.yaml"]
for stage in ("strict-evidence-cache","hydration-reuse","shared-short-semantics","historical-semantics-gated","shared-presentation","vector-gap-recovery","vector-throughput"):
    BASE+=["-f",f".runtime/{stage}-20261207/candidate.yaml"]
NEW=BASE+["-f",str(OVERRIDE)]

def run(args,timeout=45):
    return subprocess.check_output(args,cwd=ROOT,timeout=timeout,text=True,stderr=subprocess.DEVNULL)
def inspect():return json.loads(run([DOCKER,"inspect",CONTAINER]))[0]
def env(c):return sorted(c["Config"]["Env"])
def mounts(c):return sorted((m["Type"],m.get("Name"),m["Source"],m["Destination"],m["RW"]) for m in c["Mounts"])
def others():return sorted(x for x in run([DOCKER,"ps","--filter","label=com.docker.compose.project=blackbox-companion","--format","{{.Names}} {{.ID}}"]).splitlines() if not x.startswith(CONTAINER+" "))
def enc(path):
    return bridge("""import os,json,urllib.request
r=urllib.request.Request(os.environ['PERCEPTION_URL'].rstrip('/')+"""+repr(path)+""",headers={'Authorization':'Bearer '+os.environ['PERCEPTION_TOKEN']})
print(json.dumps(json.load(urllib.request.urlopen(r,timeout=8))))""",timeout=20)
def local_encoder(path,body=None,timeout=5):
    # Read the existing configured credential in-process; never emit it.
    import urllib.request
    args=plistlib.loads(PLIST.read_bytes())["ProgramArguments"]
    config=json.loads(Path(args[args.index("--config")+1]).read_text())
    port=int(args[args.index("--port")+1]) if "--port" in args else 11436
    request=urllib.request.Request("http://127.0.0.1:"+str(port)+path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization":"Bearer "+config["token"],"Content-Type":"application/json"})
    with urllib.request.urlopen(request,timeout=timeout) as response:return json.load(response)

def ready(expected,mlx,timeout=300):
    deadline=time.monotonic()+timeout
    last=None
    while time.monotonic()<deadline:
        try:health=local_encoder("/health")
        except Exception as error:health={"state":"listener_pending","error_type":type(error).__name__}
        state=health.get("state")
        phase=(state,health.get("error_type"))
        if phase!=last:
            print("Local encoder readiness",phase,flush=True);last=phase
        if state=="failed":raise RuntimeError("Encoder initialization failed: "+str(health.get("error_type")))
        if state=="ready":
            if local_encoder("/space")!=expected:raise RuntimeError("Local encoder space changed")
            caps=local_encoder("/capabilities")
            if bool(caps.get("execution"))!=mlx:raise RuntimeError("Local encoder runtime identity mismatch")
            try:
                remote=enc("/health")
                if remote["state"]=="ready" and enc("/space")==expected and enc("/capabilities")==caps:return caps
            except Exception as error:
                phase=("bridge_route_pending",type(error).__name__)
                if phase!=last:print("Encoder readiness",phase,flush=True);last=phase
        time.sleep(3)
    raise RuntimeError("Encoder readiness/space verification exceeded bounded deadline")
def snap():
    return bridge("""import os,sqlite3,json,time
db=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
tables=['media_assets','retrieval_records','semantic_observations','compositions','discovery_plans','temporal_depth_jobs','visual_batch_receipts','intelligence_manifest','motion_probe_jobs','video_sequence_jobs','short_semantic_projections']
counts={t:db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in tables}
counts['vectors']=db.execute('SELECT count(*) FROM retrieval_records WHERE vector IS NOT NULL').fetchone()[0]
queued=[r[0] for r in db.execute("SELECT key FROM media_analysis WHERE state IN ('queued','sampling')")]
activated=db.execute("SELECT value FROM retrieval_metadata WHERE key='historical_short_semantics_v1'").fetchone()
print(json.dumps(dict(counts=counts,queued=queued,activated=activated,policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0]))))
""")
def drain(deadline_seconds=360):
    assert api("/api/media/index/maintenance?enabled=true",True)["maintenance"]
    deadline=time.monotonic()+deadline_seconds
    while True:
        count=active();print("Drain",count,flush=True)
        if count==0:
            gate=api("/api/media/index/maintenance?enabled=true",True)
            if not gate["active_batches"] and not gate["keyword_busy"]:return
        if time.monotonic()>deadline:raise RuntimeError("Drain deadline")
        time.sleep(5)
def atomic(path,data):
    temp=path.with_name(path.name+".mvge-tmp")
    temp.write_bytes(data);os.chmod(temp,0o600);temp.replace(path)

def main():
    receipt=json.loads(RECEIPT.read_text());expected=receipt["canonical_space"]
    assert receipt["state"]=="qualified" and receipt["real_visual_count"]>=6 and receipt["min_real_visual_cosine"]>=.999
    assert receipt["query_cosine"]>=.999 and receipt["sequence_cosine"]>=.999 and receipt["max_abs_error"]<=.01
    oldref=json.loads((ROOT/".runtime/mvge-mlx-benchmark/synthetic-reference.json").read_text())
    assert oldref["space"]==expected and SITE.is_dir() and MODEL.is_dir()
    plist_bytes=PLIST.read_bytes();plist=plistlib.loads(plist_bytes)
    assert plist["Label"]==LABEL
    args=plist["ProgramArguments"];service=Path(args[1]).resolve()
    assert service==ROOT/".runtime/releases/encoder.nhCnP2Og/src/service.py"
    assert service.is_file() and args[-2:]==["--device","mps"]
    provider=service.with_name("mlx_provider.py");marker=service.with_name("mlx-runtime.json")
    assert not marker.exists() and not provider.exists(),"Existing runtime override; inspect before proceeding"
    original=service.read_bytes()
    candidate=(ROOT/"agents/perception/service.py").read_text()
    assert "ENABLE_SAMPLED_VIDEO = True" in original.decode()
    assert candidate.count("ENABLE_SAMPLED_VIDEO = False")==1
    candidate=candidate.replace("ENABLE_SAMPLED_VIDEO = False","ENABLE_SAMPLED_VIDEO = True")
    backup=ROOT/".runtime/mvge-mlx-20261207"
    backup.mkdir(mode=0o700,parents=True,exist_ok=True)
    prior_backup=backup/"prior-service.py"
    if prior_backup.exists() and prior_backup.read_bytes()!=original:raise RuntimeError("Rollback backup mismatch")
    if not prior_backup.exists():prior_backup.write_bytes(original)
    OVERRIDE.write_text("services:\n  blackbox-bridge:\n    image: "+TAG+"\n")
    old=json.loads(run(BASE+["config","--format","json"]));new=json.loads(run(NEW+["config","--format","json"]))
    new["services"]["blackbox-bridge"]["image"]=old["services"]["blackbox-bridge"]["image"]
    assert old==new
    before=inspect();assert before["Image"].startswith("sha256:b4f9a3f1e567") and before["State"]["Health"]["Status"]=="healthy"
    candidate_id=run([DOCKER,"image","inspect","--format","{{.Id}}",TAG]).strip()
    assert candidate_id.startswith("sha256:fa4291b09203")
    other=others();start=snap();assert start["activated"]==["enabled"] and start["policy"]["enabled"]
    health=local_encoder("/health")
    if health["state"] in ("ready","busy"):
        assert enc("/space")==expected and not enc("/capabilities").get("execution")
    else:
        # Recovery is only allowed from the exact restored legacy release,
        # with prior numerical qualification and a matching persisted space.
        if "--recover-stalled-encoder" not in sys.argv:raise RuntimeError("Existing encoder not ready")
        if health["state"]!="initializing" or health.get("uptime_seconds",0)<240:raise RuntimeError("Existing encoder not demonstrably stalled")
        if original!=(backup/"prior-service.py").read_bytes():raise RuntimeError("Legacy source changed")
        if local_encoder("/capabilities").get("execution"):raise RuntimeError("Unexpected active MLX provider")
        spaces=bridge("""import os,sqlite3,json
db=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
print(json.dumps([json.loads(r[0]) for r in db.execute("select distinct space from retrieval_records where vector is not null and level='L3' and id like '%:visual:%'")]))""")
        if spaces!=[expected]:raise RuntimeError("Persisted visual embedding space mismatch")
        print("Recovering stalled original encoder; prior qualification and persisted space match",flush=True)
    paused=False;changed=False;bridge_attempt=False;success=False
    def restart():
        subprocess.run([LAUNCHCTL,"kickstart","-k",f"gui/{os.getuid()}/{LABEL}"],check=True,timeout=30)
    def resume():
        for _ in range(3):
            try:
                if not api("/api/media/index/maintenance?enabled=false",True)["maintenance"]:return
            except Exception:time.sleep(3)
        raise RuntimeError("Admission restoration unverified")
    try:
        status=api("/api/media/index/performance")
        if status.get("maintenance") is not False:raise RuntimeError("Cannot establish maintenance ownership")
        paused=True;drain(180);retained=snap()
        if pressure()!="normal":raise RuntimeError("Normal memory pressure required")
        changed=True
        atomic(provider,(ROOT/"agents/perception/mlx_provider.py").read_bytes())
        atomic(marker,json.dumps({"site_packages":str(SITE),"checkpoint":str(MODEL),"qualification":str(RECEIPT)}).encode())
        atomic(service,candidate.encode())
        restart()
        caps=ready(expected,True,timeout=240);assert caps["execution"]==receipt["execution"] and caps["image_batch_max"]==12 and caps["video"]
        sys.path.insert(0,str(SITE))
        frames=[fixture(i) for i in range(6)]
        def cosine(a,b):return sum(x*y for x,y in zip(a,b))
        def local_probe(path,body):
            import urllib.error
            for attempt in range(3):
                try:return local_encoder(path,body,timeout=30)
                except urllib.error.HTTPError as error:
                    print("Local probe",path,"HTTP",error.code,flush=True)
                    if error.code!=503 or attempt==2:raise
                    time.sleep(3)
        began=time.perf_counter()
        image_result=local_probe("/images",{"frames":frames})
        image_elapsed=time.perf_counter()-began
        query_result=local_probe("/query",{"query":"colored geometric rectangles"})
        assert image_result["space"]==query_result["space"]==expected
        assert image_result.get("execution")==query_result.get("execution")==receipt["execution"]
        assert len(image_result["vectors"])==6
        assert min(cosine(a,b) for a,b in zip(image_result["vectors"],oldref["vectors"]))>=.999
        assert cosine(query_result["vectors"][0],oldref["query"])>=.999
        print("Local MLX image/query verified; six-frame seconds",round(image_elapsed,3),flush=True)
        test=reference(frames)
        assert test["space"]==expected and len(test["vectors"])==6
        assert min(cosine(a,b) for a,b in zip(test["vectors"],oldref["vectors"]))>=.999
        assert cosine(test["query"],oldref["query"])>=.999
        print("Docker-route MLX encoder verified; six-frame seconds",round(test["seconds"],3),flush=True)
        sr=sequence_reference([fixture(i) for i in range(3)])
        assert sr["space"]=={**expected,"modality":"sampled_video_sequence","prompt_version":"ordered-three-frame-video-v1"}
        assert len(sr["vector"])==256 and abs(math.sqrt(sum(x*x for x in sr["vector"]))-1)<.001
        assert PLIST.read_bytes()==plist_bytes
        bridge_attempt=True
        subprocess.run(NEW+["up","-d","--no-deps","--no-build","--pull","never","blackbox-bridge"],cwd=ROOT,check=True,timeout=90,stdout=subprocess.DEVNULL)
        for _ in range(10):
            try:
                if api("/api/health") is not None:break
            except Exception:time.sleep(3)
        else:raise RuntimeError("Candidate bridge health unavailable")
        after=inspect()
        assert after["Image"]==candidate_id and env(after)==env(before) and mounts(after)==mounts(before) and others()==other
        current=snap();assert current["activated"]==start["activated"] and current["policy"]==start["policy"]
        assert all(current["counts"][k]>=v for k,v in retained["counts"].items())
        assert bridge("""import os,sqlite3,json,sys
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True)
print(json.dumps(all(d.execute('SELECT 1 FROM media_analysis WHERE key=?',(x,)).fetchone() for x in json.load(sys.stdin))))""",retained["queued"])
        resume();success=True
        print("Cutover verified",after["Image"],current["counts"],"retained",len(retained["queued"]),flush=True)
    finally:
        if not success:
            try:
                if bridge_attempt:drain(180)
                if changed:
                    atomic(service,original)
                    marker.unlink(missing_ok=True);provider.unlink(missing_ok=True)
                    restart();ready(expected,False)
                    print("Original encoder restored",flush=True)
                if bridge_attempt:
                    subprocess.run(BASE+["up","-d","--no-deps","--no-build","--pull","never","blackbox-bridge"],cwd=ROOT,check=True,timeout=90,stdout=subprocess.DEVNULL)
            finally:
                if paused:resume();print("Production admission restored",flush=True)
if __name__=="__main__":main()
