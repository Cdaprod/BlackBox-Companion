"""Exercise the actual MCP window player in Chromium with synthetic fMP4 windows.

No PhotoKit, network or production media is used. Requires Playwright Chromium
and ffmpeg. This is not a ChatGPT or iOS qualification.
"""
import base64
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright
from bridge.media_representations import ProxyEncoder, fragment_mime

ROOT = Path(__file__).resolve().parents[1]


def main():
    html = (ROOT / "bridge/footage_browser.html").read_text()
    core = html[html.index("class DurableWindowPlayer"):html.index("async function play(item,start")]
    with tempfile.TemporaryDirectory() as tmp:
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
            page.evaluate("""w => {window.fixtures=w; window.failures=[]; window.calls=[]}""", windows)
            page.add_script_tag(content="""
              var video=document.querySelector('video'),playback=1;
              async function closeSession(){}
              async function call(name,args){
                if(name==='footage_window_open'){
                  const start=Math.floor(args.position/5)*5, w=fixtures[start];
                  if(!w)throw Error('bad position');
                  calls.push(start);
                  return {session_id:String(start),state:'ready',fragmented:true,
                    start_seconds:start,end_seconds:start+5,duration_seconds:15,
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
            page.evaluate("video.currentTime=11")
            wait_for("video.currentTime > 12 || failures.length", 15000)
            print("forward seek", flush=True)
            wait_for("video.ended || failures.length", 12000)
            page.evaluate("() => {video.currentTime=1; void video.play().catch(e=>failures.push(String(e)))}")
            wait_for("video.currentTime > 1.5 || failures.length", 15000)
            result = page.evaluate("""() => ({time:video.currentTime,frames:framesSeen,
                failures,calls,buffered:video.buffered.length})""")
            assert not result["failures"] and result["frames"] > 0, result
            assert 0 in result["calls"] and 5 in result["calls"] and 10 in result["calls"], result
            result["elapsed_ms"] = round((time.perf_counter()-start)*1000, 2)
            result["scope"] = "Chromium synthetic presented frames; simulated MCP transport"
            page.evaluate("wp.dispose()")
            browser.close()
            print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
