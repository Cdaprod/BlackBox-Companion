"""Exercise the MCP window player in Chromium with synthetic or authorized media.

Real mode reads only verified durable derivatives and checks current access in
the existing bridge. It never acquires originals. Neither mode qualifies
ChatGPT or iOS presentation.
"""
import argparse
import base64
import hashlib
import math
import os
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright
from bridge.media_representations import ProxyEncoder, fragment_mime

ROOT = Path(__file__).resolve().parents[1]



def authorized_indices(candidates, docker, container):
    """Ask the existing access policy about each current revision."""
    check = """
import contextlib, json, sqlite3, sys
from retrieval import Retrieval
class Catalog:
    @contextlib.contextmanager
    def db(self):
        db=sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro',uri=True)
        try: yield db
        finally: db.close()
catalog=Catalog()
access=Retrieval.__new__(Retrieval)
access.r=catalog
accepted=[]
for i,(asset,revision) in enumerate(json.load(sys.stdin)):
    with catalog.db() as db:
        row=db.execute('SELECT revision FROM media_assets WHERE id=?',(asset,)).fetchone()
    if row and row[0]==revision and access.can_access(asset,'personal_mcp'):
        accepted.append(i)
print(json.dumps(accepted))
"""
    result = subprocess.run([docker, "exec", "-i", container, "python", "-c", check],
                            input=json.dumps(candidates), text=True, capture_output=True,
                            timeout=30, check=True)
    return json.loads(result.stdout)


def real_windows(root, docker, container):
    candidates = []
    with os.scandir(root) as entries:
        for _, entry in zip(range(1000), entries):
            if not entry.is_dir(follow_symlinks=False):
                continue
            try:
                folder = Path(entry.path)
                meta_path, video = folder / "manifest.json", folder / "video.mp4"
                if meta_path.is_symlink() or video.is_symlink():
                    continue
                meta = json.loads(meta_path.read_text())
                ident = hashlib.sha256(json.dumps(
                    [meta["asset"], meta["revision"], "standard", meta["encoder"]],
                    separators=(",", ":")).encode()).hexdigest()
                if (ident != entry.name or meta["encoder"] != "native-640x480-v1"
                        or video.stat().st_size != meta["size"] or meta["source_duration"] < 8):
                    continue
                candidates.append((meta, video))
            except (OSError, ValueError, KeyError, TypeError):
                continue
    if not candidates:
        raise ValueError("No eligible durable video")
    allowed = authorized_indices([(m["asset"], m["revision"]) for m, _ in candidates],
                                 docker, container)
    if not allowed:
        raise ValueError("No authorized durable video")
    meta, video = max((candidates[i] for i in allowed), key=lambda x: x[0]["source_duration"])
    duration = min(15.0, float(meta["source_duration"]))
    encoder, windows = ProxyEncoder(), {}
    fd = os.open(video, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        with os.fdopen(os.dup(fd), "rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != meta["digest"]:
            raise ValueError("Durable integrity check failed")
        for start in range(0, math.ceil(duration), 5):
            os.lseek(fd, 0, os.SEEK_SET)
            data = encoder.encode(fd, "standard", start, min(5, duration-start),
                                  threading.Event(), fragmented=True)
            windows[str(start)] = {"data": base64.b64encode(data).decode(),
                                   "size": len(data), "mime_type": fragment_mime(data)}
    finally:
        os.close(fd)
    return windows, duration


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-root", type=Path)
    parser.add_argument("--docker", default="docker")
    parser.add_argument("--container")
    args = parser.parse_args()
    if args.real_root and not args.container:
        parser.error("--real-root requires --container")
    html = (ROOT / "bridge/footage_browser.html").read_text()
    core = html[html.index("class DurableWindowPlayer"):html.index("async function play(item,start")]
    if args.real_root:
        windows, duration = real_windows(args.real_root, args.docker, args.container)
    else:
      with tempfile.TemporaryDirectory() as tmp:
        duration = 15.0
        source = Path(tmp) / "fixture.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=160x90:rate=12:duration=15", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=15", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(source)], check=True)
        encoder = ProxyEncoder()
        windows = {}
        for start in (0, 5, 10):
            data = encoder.encode(source, "standard", start, 5, threading.Event(), fragmented=True)
            windows[str(start)] = {"data": base64.b64encode(data).decode(),
                                   "size": len(data), "mime_type": fragment_mime(data)}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("<video id='v' muted playsinline></video>")
        page.evaluate("""([w,d]) => {window.fixtures=w;window.testDuration=d;window.failures=[];window.calls=[]}""", [windows,duration])
        page.add_script_tag(content="""
          var video=document.querySelector('video'),playback=1;
          async function closeSession(){}
          async function call(name,args){
            if(name==='footage_window_open'){
              const start=Math.floor(args.position/5)*5, w=fixtures[start];
              if(!w)throw Error('bad position');
              calls.push(start);
              return {session_id:String(start),state:'ready',fragmented:true,
                start_seconds:start,end_seconds:Math.min(start+5,testDuration),duration_seconds:testDuration,
                size:w.size,mime_type:w.mime_type}
            }
            if(name==='footage_preview_chunk'){
              const w=fixtures[args.session_id], bytes=atob(w.data);
              return {offset:args.offset,size:w.size,media:btoa(bytes.slice(args.offset,args.offset+196608))}
            }
            throw Error('unexpected tool')
          }
        """ + core + """
          window.begin=async()=>{
            video.playbackRate=4;
            window.framesSeen=0;
            const frame=()=>{framesSeen++;video.requestVideoFrameCallback(frame)};
            if(video.requestVideoFrameCallback)video.requestVideoFrameCallback(frame);
            window.wp=new DurableWindowPlayer(video,{},1,e=>failures.push(String(e)));
            await wp.start(0);await video.play()
          };
        """)
        def wait_for(expr, timeout):
            try:
                page.wait_for_function(expr, timeout=timeout)
            except Exception:
                print(json.dumps(page.evaluate("""() => ({time:video.currentTime,
                    ready:video.readyState,seeking:video.seeking,paused:video.paused,
                    ended:video.ended,error:video.error?.message,calls,failures,
                    ranges:Array.from({length:video.buffered.length},(_,i)=>
                      [video.buffered.start(i),video.buffered.end(i)]),
                    busy:wp.busy,epoch:wp.epoch,lookahead:wp.lookahead,
                    retries:[...wp.failures]})""")), flush=True)
                raise
        start = time.perf_counter()
        page.evaluate("() => {void begin().then(()=>window.started=true).catch(e=>failures.push(String(e)))}")
        wait_for("window.started || failures.length", 10000)
        print("started", flush=True)
        wait_for("video.currentTime > 5.5 || failures.length", 20000)
        print("crossed first boundary", flush=True)
        page.evaluate("video.currentTime=2")
        wait_for("video.currentTime > 2.5 || failures.length", 15000)
        print("backward seek", flush=True)
        target = min(11, duration - 0.8)
        page.evaluate("(t) => {video.currentTime=t}", target)
        wait_for(f"video.currentTime > {target + 0.3} || failures.length", 15000)
        print("forward seek", flush=True)
        wait_for("video.ended || failures.length", 12000)
        page.evaluate("() => {video.currentTime=1; void video.play().catch(e=>failures.push(String(e)))}")
        wait_for("video.currentTime > 1.5 || failures.length", 15000)
        result = page.evaluate("""() => ({time:video.currentTime,frames:framesSeen,
            failures,calls,buffered:video.buffered.length})""")
        assert not result["failures"] and result["frames"] > 0, result
        assert 0 in result["calls"] and 5 in result["calls"], result
        result["elapsed_ms"] = round((time.perf_counter()-start)*1000, 2)
        result["scope"] = ("Chromium real durable presented frames; simulated MCP transport"
                           if args.real_root else "Chromium synthetic presented frames; simulated MCP transport")
        page.evaluate("wp.dispose()")
        browser.close()
        print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
