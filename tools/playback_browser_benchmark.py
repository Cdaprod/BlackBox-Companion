"""Measure presented frames with the candidate web coordinator and a controlled transport.

Synthetic media and simulated HTTP latency only; this is not a production or iOS benchmark.
Requires ffmpeg and Playwright Chromium. Output is JSON on stdout.
"""
import argparse
import json
import os
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def distribution(values):
    ordered = sorted(values)
    return {"n": len(values), "p50_ms": statistics.median(ordered),
            "p95_ms": ordered[max(0, (95 * len(ordered) + 99) // 100 - 1)],
            "p99_ms": ordered[max(0, (99 * len(ordered) + 99) // 100 - 1)]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=12)
    args = parser.parse_args()
    if not 1 <= args.samples <= 100:
        parser.error("samples must be between 1 and 100")
    html = (ROOT / "blackbox-portable-dashboard.html").read_text()
    core = (ROOT / "bridge/playback_core.js").read_text()
    functions = html[html.index("function nativeBrowserPreview("):html.index("function observePreviewTiming(")]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fixture.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=160x90:r=15:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-movflags", "+faststart", str(path)], check=True)
        media = path.read_bytes()
        if len(media) > 512 * 1024:
            raise RuntimeError("fixture exceeds speculative budget")
        setup = """
        const companionAuthorized=true;
        async function requestBridge(path,opts={}){
          if(opts.method==='DELETE')return {};
          await new Promise(r=>setTimeout(r,10));
          const b=JSON.parse(opts.body);
          const id='a'.repeat(48);
          return {session_id:id,asset_id:b.asset_id,revision:b.revision,start:0,end:2,
            source_duration:2,network_allowed:false,original_export:false,state:'ready',
            durable_full:true,durable_duration:2,preview_bytes:SIZE,
            url:'/api/media/browser-previews/'+id+'/video'};
        }
        """.replace("SIZE", str(len(media)))
        page_html = "<!doctype html><body><script>" + core + "\n" + setup + functions + "</script></body>"
        result = {"scope": "Chromium; synthetic H.264; simulated 10 ms authorization and 60 ms media response",
                  "media_bytes": len(media), "cold": [], "prefetched": [], "media_requests": {}}
        counts = {"cold": 0, "prefetched": 0}
        mode = ["cold"]
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"), headless=True)
            for i in range(args.samples):
                for kind in (("cold", "prefetched") if i % 2 == 0 else ("prefetched", "cold")):
                    mode[0] = kind
                    page = browser.new_page()
                    def route(r):
                        if r.request.url.endswith("/video"):
                            counts[mode[0]] += 1
                            time.sleep(.060)
                            r.fulfill(body=media, content_type="video/mp4")
                        else:
                            r.fulfill(body=page_html, content_type="text/html")
                    page.route("https://playback.test/**", route)
                    page.goto("https://playback.test/")
                    elapsed = page.evaluate("""async kind=>{
                      const asset={asset_id:'a'.repeat(64),revision:'r1'},key=webPlaybackKey(asset);
                      if(kind==='prefetched'){
                        webPlayback.update([{key,ready:true,likelihood:1,savings:200,bytes:32768,
                          prepare:ctx=>prepareWebPlayback(asset,ctx)}]);
                        webPlayback.pump();
                        const f=webPlayback.flights.get(key);
                        if(!f||!await f.promise)throw Error('preparation failed');
                      }
                      const began=performance.now(),t=openPreparedWeb(asset,0,null,null);
                      const stream=await t.ready;if(!stream)throw Error('resolution failed');
                      const video=document.createElement('video');video.muted=true;video.playsInline=true;
                      document.body.append(video);
                      const frame=new Promise((resolve,reject)=>{
                        if(!video.requestVideoFrameCallback){reject(Error('frame callback unavailable'));return}
                        const timer=setTimeout(()=>reject(Error('frame timeout')),10000);
                        video.requestVideoFrameCallback(()=>{clearTimeout(timer);resolve(performance.now()-began)});
                      });
                      video.src=stream.url;await video.play();
                      try{return await frame}finally{video.pause();video.removeAttribute('src');video.load();video.remove();t.close();webPlayback.reset()}
                    }""", kind)
                    result[kind].append(round(elapsed, 3))
                    page.close()
            # Rapidly supersede 100 real coordinator intents in one browser.
            page = browser.new_page()
            page.route("https://playback.test/**", lambda r: r.fulfill(body=page_html, content_type="text/html"))
            page.goto("https://playback.test/")
            result["rapid_selection"] = page.evaluate("""async ()=>{
              const pending=[];let previous=null;
              for(let i=0;i<100;i++){
                previous?.close();
                const asset={asset_id:i.toString(16).padStart(64,'0'),revision:'r1'};
                previous=openPreparedWeb(asset,0,null,null);pending.push(previous.ready);
              }
              const resolved=await Promise.all(pending);
              const state=webPlayback.snapshot();previous.close();webPlayback.reset();
              return {selections:100,obsolete_resolved:resolved.slice(0,-1).filter(Boolean).length,
                last_resolved:!!resolved[99],remaining_entries:webPlayback.snapshot().entries,
                max_observed_entries:state.entries};
            }""")
            assert result["rapid_selection"]["obsolete_resolved"] == 0
            assert result["rapid_selection"]["last_resolved"]
            page.close()
            browser.close()
        result["media_requests"] = counts
        result["distributions"] = {k: distribution(result[k]) for k in counts}
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
