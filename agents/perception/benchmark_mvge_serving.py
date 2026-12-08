"""Synthetic-only HTTP regression for the qualified MLX service.

Reproduce the real server thread boundary without replacing a running service.
Production admission is restored in a finally block. No personal media is read.
"""
import base64,io,json,os,sys,time,threading,urllib.request
from concurrent.futures import ThreadPoolExecutor
from benchmark_mvge import ROOT,SITE,MODEL,api,active,pressure,fixture

def probe():
    sys.path.insert(0,str(SITE));os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
    from mlx_provider import MLXGemmaProvider
    from qualify_mvge import RECEIPT
    from PIL import Image
    from service import make_server
    frames=[fixture(i) for i in range(6)]
    images=[Image.open(io.BytesIO(base64.b64decode(x))).convert("RGB") for x in frames]
    provider=MLXGemmaProvider(checkpoint=MODEL,qualification=RECEIPT)
    print("Candidate initialized; pressure",pressure(),flush=True)
    if pressure()!="normal":raise RuntimeError("Memory pressure changed")
    for name,fn in (
        ("main",lambda:provider.images(images[:1])),
        ("thread",lambda:executor.submit(provider.images,images[:1]).result(timeout=40)),
    ):
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                t=time.perf_counter();v=fn()
                print(name,"success",len(v),round(time.perf_counter()-t,3),flush=True)
        except Exception as e:
            # Only this synthetic test exposes error details; no media or credentials.
            print(name,"failure",type(e).__name__,str(e)[:400],flush=True)
    credential="synthetic-mvge-http-fixture-"+"x"*32
    server=make_server(provider,credential,0)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        base="http://127.0.0.1:"+str(server.server_port)
        for path,body in (("/images",{"frames":frames}),("/query",{"query":"colored rectangles"})):
            req=urllib.request.Request(base+path,data=json.dumps(body).encode(),headers={"Authorization":"Bearer "+credential,"Content-Type":"application/json"})
            t=time.perf_counter()
            try:
                with urllib.request.urlopen(req,timeout=90) as response:value=json.load(response)
                print("HTTP",path,"success",len(value["vectors"]),round(time.perf_counter()-t,3),flush=True)
            except Exception as e:print("HTTP",path,"failure",type(e).__name__,str(e)[:200],flush=True)
    finally:server.shutdown();server.server_close();thread.join(3)

def staged_probe():
    """Exercise the exact legacy interpreter handoff into the isolated MLX venv."""
    import tempfile,shutil,subprocess,plistlib,socket
    from pathlib import Path
    from qualify_mvge import RECEIPT
    from commission_mvge import PLIST
    sys.path.insert(0,str(SITE))
    installed=plistlib.loads(PLIST.read_bytes())
    legacy=installed["ProgramArguments"][0]
    with tempfile.TemporaryDirectory(prefix="mvge-serving-",dir=ROOT/".runtime") as raw:
        root=Path(raw)
        for name in ("service.py","embedding_provider.py","mlx_provider.py"):
            shutil.copyfile(ROOT/"agents/perception"/name,root/name)
        service=root/"service.py"
        source=service.read_text().replace("ENABLE_SAMPLED_VIDEO = False","ENABLE_SAMPLED_VIDEO = True")
        # This copied service accepts only generated fixtures. Reveal the full
        # exception here, never in the installed private-media service.
        source=source.replace("logging.error('Encoder inference failure: %s',type(error).__name__)",
            "logging.exception('Synthetic encoder inference failure')")
        if "--warm" in sys.argv:
            source=source.replace("state.ready(load_provider(args.device))",
                "provider=load_provider(args.device)\\n                from PIL import Image\\n                provider.image(Image.new('RGB',(640,360),'gray'))\\n                provider.query('synthetic warmup')\\n                state.ready(provider)".replace("\\n","\n"))
        service.write_text(source)
        credential="synthetic-staging-"+os.urandom(24).hex()
        config=root/"config.json";config.write_text(json.dumps({"token":credential}));os.chmod(config,0o600)
        marker=root/"mlx-runtime.json"
        marker.write_text(json.dumps({"site_packages":str(SITE),"checkpoint":str(MODEL),"qualification":str(RECEIPT)}))
        with socket.socket() as s:
            s.bind(("127.0.0.1",0));port=s.getsockname()[1]
        env=dict(os.environ,**installed.get("EnvironmentVariables",{}))
        base="http://127.0.0.1:"+str(port)
        def request(path,body=None,timeout=10):
            req=urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),
                headers={"Authorization":"Bearer "+credential,"Content-Type":"application/json"})
            try:
                with urllib.request.urlopen(req,timeout=timeout) as response:return json.load(response)
            except urllib.error.HTTPError as e:
                value=json.loads(e.read(4096));print("Staged HTTP",path,e.code,value.get("error",value.get("state")),flush=True);raise
        began=time.perf_counter()
        with (root/"service.log").open("w+") as log:
            proc=subprocess.Popen([legacy,str(service),"--config",str(config),"--port",str(port),"--device","mps"],env=env,stdout=log,stderr=log)
            try:
                deadline=time.monotonic()+90
                while time.monotonic()<deadline:
                    if proc.poll() is not None:raise RuntimeError("Staged service exited")
                    try:h=request("/health")
                    except (OSError,urllib.error.URLError):time.sleep(1);continue
                    if h["state"]=="failed":raise RuntimeError("Staged initialization failed: "+str(h.get("error_type")))
                    if h["state"]=="ready":break
                    time.sleep(1)
                else:raise RuntimeError("Staged readiness deadline")
                print("Isolated service startup seconds",round(time.perf_counter()-began,3),flush=True)
                caps=request("/capabilities")
                receipt=json.loads(RECEIPT.read_text())
                assert caps["execution"]==receipt["execution"] and caps["image_batch_max"]==12
                assert request("/space")==receipt["canonical_space"]
                frames=[fixture(i) for i in range(6)]
                oldref=json.loads((ROOT/".runtime/mvge-mlx-benchmark/synthetic-reference.json").read_text())
                t=time.perf_counter();visual=request("/images",{"frames":frames},timeout=45);elapsed=time.perf_counter()-t
                assert len(visual["vectors"])==6 and visual["execution"]==receipt["execution"]
                cos=min(sum(x*y for x,y in zip(a,b)) for a,b in zip(visual["vectors"],oldref["vectors"]))
                assert cos>=.999
                t=time.perf_counter();q=request("/query",{"query":"colored geometric rectangles"});query=time.perf_counter()-t
                assert sum(x*y for x,y in zip(q["vectors"][0],oldref["query"]))>=.999
                seq=request("/video-sequence",{"frames":frames[:3],"timestamps":[1.,2.,3.]},timeout=30)
                assert len(seq["vectors"][0])==256 and seq["execution"]==receipt["execution"]
                assert pressure()=="normal"
                print(json.dumps({"state":"passed","six_frame_http_seconds":elapsed,"query_seconds":query,
                    "min_cosine":cos,"visual_vectors_per_hour":round(21600/elapsed),"pressure":pressure()}),flush=True)
            finally:
                proc.terminate()
                try:proc.wait(timeout=10)
                except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=5)
                log.seek(0)
                # Synthetic-only status diagnostics, never print credentials.
                lines=log.read().splitlines()
                print("Staged service statuses",[line for line in lines if line.startswith(("Encoder ","ERROR:root:"))][-10:],flush=True)
                if any("Synthetic encoder inference failure" in line for line in lines):
                    print("Synthetic traceback", "\n".join(lines[-45:]),flush=True)

def main():
    status=api("/api/media/index/performance")
    if status.get("maintenance") is not False:raise RuntimeError("Maintenance already active")
    paused=False
    try:
        paused=True;assert api("/api/media/index/maintenance?enabled=true",True)["maintenance"]
        deadline=time.monotonic()+180
        while True:
            count=active()
            gate=api("/api/media/index/maintenance?enabled=true",True)
            print("Drain",count,gate["active_batches"],gate["keyword_busy"],flush=True)
            if count==0 and not gate["active_batches"] and not gate["keyword_busy"]:break
            if time.monotonic()>deadline:raise RuntimeError("Drain deadline")
            time.sleep(5)
        if pressure()!="normal":raise RuntimeError("Normal memory pressure required")
        staged_probe() if "--staged" in sys.argv else probe()
    finally:
        if paused:
            for _ in range(3):
                try:
                    if not api("/api/media/index/maintenance?enabled=false",True)["maintenance"]:
                        print("Production admission restored",flush=True);break
                except Exception:time.sleep(3)
            else:raise RuntimeError("Admission restoration unverified")
if __name__=="__main__":main()
