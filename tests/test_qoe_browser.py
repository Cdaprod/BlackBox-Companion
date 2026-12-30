"""Exercise the shared adapter with a real decoded video in Chromium."""
import os
import subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright
from bridge.qoe import Event, reduce_events

ROOT=Path(__file__).resolve().parents[1]

def test_video_lifecycle_and_cached_replay(tmp_path):
    video=tmp_path/'fixture.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=160x90:r=15:d=2',
                    '-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',str(video)],check=True)
    adapter=(ROOT/'bridge/qoe_browser.js').read_text()
    html="""<video id="v" muted playsinline src="/video"></video><script>""" + adapter + """
    window.events=[];
    window.q=BlackBoxQoE.begin({asset:'a'.repeat(64),platform:'mcp',send:batch=>events.push(...batch)});
    q.bind(document.querySelector('video'),new AbortController().signal);
    </script>"""
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page()
        def route(r):
            if r.request.url.endswith('/video'):
                return r.fulfill(body=video.read_bytes(),content_type='video/mp4')
            return r.fulfill(body=html,content_type='text/html')
        page.route('https://qoe.test/**',route)
        page.goto('https://qoe.test/')
        page.evaluate("document.querySelector('video').play()")
        page.wait_for_function("events.some(e=>e.kind==='first_frame')",timeout=10000)
        page.evaluate("document.querySelector('video').currentTime=1")
        page.wait_for_function("document.querySelector('video').ended",timeout=10000)
        page.wait_for_function("events.some(e=>e.kind==='terminal')")
        page.evaluate("document.querySelector('video').currentTime=0; document.querySelector('video').play()")
        page.wait_for_function("events.some(e=>e.kind==='replay')",timeout=10000)
        events=page.evaluate('events')
        denied=page.evaluate("()=>{const out=[];const q=BlackBoxQoE.begin({asset:'b'.repeat(64),platform:'mcp',send:batch=>out.push(...batch)});q.fail('daily_budget');return new Promise(resolve=>setTimeout(()=>resolve(out),20))}")
        assert any(e.get('outcome')=='denied' and e.get('error')=='admission_denied' for e in denied)
        browser.close()
    validated=[Event.model_validate(e) for e in events]
    for e in validated:e.validate_semantics()
    row=reduce_events([e.model_dump() for e in validated])
    assert row['started'] and row['completed'] and row['ttff_ms']>=0
    assert row['replay_ms']>=0
