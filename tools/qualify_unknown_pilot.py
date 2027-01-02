"""Persistent representative ACQUISITION-02 qualification.

Host mode runs bounded authenticated probes and actual Chrome presentation checks.
It never grants acquisition. Case identities remain in memory on the host.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.parse


DOCKER = "/Applications/Docker.app/Contents/Resources/bin/docker"
CONTAINER = "blackbox-companion-blackbox-bridge-1"
BASE = "http://127.0.0.1:8795"


def bridge(source, mode, receipts=None):
    if receipts is not None:
        source = source.replace("# RECEIPTS_MARKER", "RECEIPTS = " + repr(receipts))
    result = subprocess.run([DOCKER, "exec", "-i", CONTAINER, "python", "-", mode],
                            input=source.encode(), capture_output=True, timeout=7200)
    if result.returncode:
        raise RuntimeError("Bridge probe failed")
    return json.loads(result.stdout)


def browser_measure(cases, token):
    from playwright.sync_api import sync_playwright
    result = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True,
                                     args=["--disable-background-networking"])
        for case in cases:
            context = browser.new_context()
            def route(r):
                if not r.request.url.startswith(BASE + "/"):
                    r.abort()
                    return
                headers = dict(r.request.headers)
                headers["authorization"] = "Bearer " + token
                r.continue_(headers=headers)
            context.route("**/*", route)
            page = context.new_page()
            page.goto(BASE + "/api/health", wait_until="domcontentloaded")
            page.set_content('<button id="play">Play</button><video muted playsinline preload="none"></video>')
            url = BASE + "/api/media/durable/" + case["asset"] + "/video?" + urllib.parse.urlencode(
                {"revision":case["revision"]})
            page.evaluate("""url => {
              const v=document.querySelector('video');
              const frame=(target=null)=>new Promise((resolve,reject)=>{
                const timer=setTimeout(()=>reject(Error('frame timeout')),30000);
                const onFrame=(now,m)=>{
                  if(target!==null && Math.abs(m.mediaTime-target)>0.75) {
                    v.requestVideoFrameCallback(onFrame);return;
                  }
                  clearTimeout(timer);resolve({now,frames:m.presentedFrames,mediaTime:m.mediaTime});
                };
                v.requestVideoFrameCallback(onFrame);
              });
              window.probe={};
              document.querySelector('button').onclick=async()=>{
                try {
                  const start=performance.now(), f=frame();
                  v.src=url;await v.play();const first=await f;
                  window.probe.first=first.now-start;window.probe.frames=first.frames;
                  v.pause();
                  const target=v.duration/2, seekStart=performance.now(), sf=frame(target);
                  v.currentTime=target;await v.play();const seek=await sf;
                  window.probe.seek=seek.now-seekStart;v.pause();
                  const replayStart=performance.now(), rf=frame(0);
                  v.currentTime=0;await v.play();const replay=await rf;
                  window.probe.replay=replay.now-replayStart;v.pause();window.probe.done=true;
                }catch(e){window.probe.failed=true;}
              };
            }""", url)
            page.click("#play")
            page.wait_for_function("window.probe.done || window.probe.failed", timeout=100000)
            p = page.evaluate("window.probe")
            context.close()
            if not p.get("done") or p.get("frames", 0) < 1:
                raise RuntimeError("Browser presentation failed")
            result.append({"case_id":case["case_id"],"digest":case["digest"],
                           "first_ms":max(.001,p["first"]),"seek_ms":max(.001,p["seek"]),
                           "replay_ms":max(.001,p["replay"]),"presented_frames":p["frames"],
                           "measurement":"browser_presented_frame","continuous_decode":True,
                           "source_leases_before":case["leases_before"]})
        browser.close()
    return result


def host():
    managed = "--managed" in sys.argv
    state_dir = Path(sys.argv[2]).resolve()
    if not state_dir.is_dir() or state_dir.stat().st_mode & 0o077:
        raise SystemExit("Private state directory required")
    state = {"state":"probe_failed"}
    try:
        source = Path(__file__).read_text()
        data = bridge(source, "--collect")
        if data.get("cases"):
            token = subprocess.check_output([DOCKER,"exec",CONTAINER,"python","-c",
                "import os;print(os.environ['BRIDGE_TOKEN'])"],text=True).strip()
            receipts = browser_measure(data["cases"],token)
            reply = bridge(source,"--record",receipts)
            state = {"state":"qualified","stage":reply["stage"],"gates":reply["gates"],
                     "enabled":reply["enabled"]}
        else:
            state = {"state":"waiting","gates":data["gates"],"enabled":data["enabled"],
                     "reason":data.get("reason"),"bands":data["bands"]}
    except Exception:
        # A transient service or browser failure cannot advance a gate. Retry on
        # the next launchd interval; stop after three consecutive failures.
        try:
            prior=json.loads((state_dir/"qualifier-state.json").read_text())
            failures=prior.get("consecutive_failures",0) if prior.get("state")=="probe_failed" else 0
        except (OSError,ValueError):
            failures=0
        state["consecutive_failures"]=min(3,failures+1)
    tmp=state_dir/"qualifier-state.tmp"
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w") as f:json.dump(state,f)
    tmp.replace(state_dir/"qualifier-state.json")
    print(json.dumps(state))
    if managed and ((state["state"]=="probe_failed" and state.get("consecutive_failures",0)>=3)
                    or (state["state"]!="probe_failed" and not state.get("enabled",False))):
        label="gui/"+str(os.getuid())+"/com.blackbox.unknown-pilot-qualification"
        subprocess.run(["/bin/launchctl","disable",label],capture_output=True)
        subprocess.run(["/bin/launchctl","bootout",label],capture_output=True)
    return 1 if state["state"]=="probe_failed" else 0


def api(path, body=None, headers=None):
    import urllib.request
    h=dict(headers or {})
    data=None
    if body is not None:
        h["Content-Type"]="application/json";data=json.dumps(body).encode()
    req=urllib.request.Request(BASE+path,data=data,headers=h)
    req.add_unredirected_header("Authorization","Bearer "+os.environ["BRIDGE_TOKEN"])
    return urllib.request.urlopen(req,timeout=90)


def db():
    import sqlite3
    return sqlite3.connect("file:"+os.environ["INVENTORY_DB"]+"?mode=ro",uri=True,timeout=10)


def leases(asset,revision):
    with db() as d:
        return d.execute("SELECT count(*) FROM acquisition_leases WHERE asset=? AND revision=?",
                         (asset,revision)).fetchone()[0]


def collect():
    import hashlib
    import tempfile
    import shutil
    import unknown_pilot_qualification as q
    from durable_representations import identity, MAX_ITEM
    with api("/api/media/durable/cloud-status") as r:
        pilot=json.load(r)["unknown_size_pilot"]
    gates=pilot["qualified_gates"]
    with db() as d:
        rows=q.representative_rows(d)
    stage=3 if gates==[1] and len(rows)>=3 else 10 if gates==[1,3] and len(rows)>=10 else None
    if not stage or (not pilot["enabled"] and pilot["stop_reason"]!="awaiting_final_qualification"):
        print(json.dumps({"gates":gates,"enabled":pilot["enabled"],"bands":{b:sum(r[5]==b for r in rows) for b in q.BANDS},
                          "reason":pilot.get("stop_reason")}))
        return
    selected=rows[:stage]
    if len({r[5] for r in selected}) < (3 if stage==3 else 5):
        raise ValueError("Duration coverage incomplete")
    cases=[]
    for lease,asset,revision,token,duration,band,obs in selected:
        folder=Path(os.environ["BLACKBOX_DURABLE_DIR"])/identity(asset,revision)
        m=json.loads((folder/"manifest.json").read_bytes())
        marker=json.loads((folder/"desktop.json").read_bytes())
        if (m["asset"]!=asset or m["revision"]!=revision or m["cloud_job"]!=token
            or marker["digest"]!=m["digest"] or marker["size"]!=m["size"]
            or (folder/"video.mp4").exists()):
            raise ValueError("Invalid desktop publication")
        size=m["size"]
        if not 24<size<=MAX_ITEM or shutil.disk_usage("/tmp").free<MAX_ITEM+512*1024**2:
            raise ValueError("Insufficient scratch capacity")
        before=leases(asset,revision)
        route="/api/media/durable/"+asset+"/video?"+urllib.parse.urlencode({"revision":revision})
        n=min(1024,size)
        with api(route,headers={"Range":f"bytes=0-{n-1}"}) as r:
            if r.status!=206 or r.headers.get("Content-Range")!=f"bytes 0-{n-1}/{size}" or len(r.read(n+1))!=n:
                raise ValueError("Invalid range response")
        with tempfile.TemporaryDirectory(prefix="blackbox-acq02-",dir="/tmp") as tmp:
            path=Path(tmp)/"video.mp4";h=hashlib.sha256();total=0
            with api(route) as r,path.open("xb") as f:
                if r.status!=200:raise ValueError("Invalid response")
                while block:=r.read(1024*1024):
                    total+=len(block)
                    if total>size:raise ValueError("Oversized response")
                    h.update(block);f.write(block)
            if total!=size or h.hexdigest()!=m["digest"]:
                raise ValueError("Integrity mismatch")
            subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror","-threads","2","-i",str(path),
                            "-map","0:v:0","-map","0:a?","-threads","2","-f","null","-"],
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=300,check=True)
        if leases(asset,revision)!=before:
            raise ValueError("Source lease changed")
        cases.append({"case_id":q.case_id(lease),"asset":asset,"revision":revision,
                      "digest":m["digest"],"leases_before":before})
    print(json.dumps({"cases":cases,"stage":stage}))


def record():
    import unknown_pilot_qualification as q
    # RECEIPTS_MARKER
    receipts=RECEIPTS
    with api("/api/media/durable/cloud-status") as r:
        pilot=json.load(r)["unknown_size_pilot"]
    with db() as d:
        rows=q.representative_rows(d)
    stage=3 if pilot["qualified_gates"]==[1] else 10
    if len(receipts)!=stage:
        raise ValueError("Invalid gate size")
    lookup={q.case_id(r[0]):r for r in rows}
    for e in receipts:
        row=lookup[e["case_id"]]
        e["source_leases_after"]=leases(row[1],row[2])
    with api("/api/media/durable/cloud-unknown-qualify",{"stage":stage,"evidence":receipts}) as r:
        p=json.load(r)["unknown_size_pilot"]
    print(json.dumps({"stage":stage,"gates":p["qualified_gates"],"enabled":p["enabled"]}))


if __name__=="__main__":
    try:
        if "--host" in sys.argv:raise SystemExit(host())
        if "--collect" in sys.argv:collect()
        elif "--record" in sys.argv:record()
        else:raise SystemExit("Use --host, --collect or --record")
    except Exception as exc:
        # Never emit URLs, credentials, filenames or asset identifiers.
        print(json.dumps({"error_type":type(exc).__name__}))
        raise SystemExit(1)
