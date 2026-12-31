"""Playback preparation never acquires a source on a cache-only miss."""
import asyncio
from pathlib import Path

import pytest

from bridge.mcp_footage import FootageBrowser
from test_mcp_footage import shared_asset
from test_native_agents import native


def test_cache_only_miss_cannot_acquire(native, monkeypatch):
    asset, _ = shared_asset(native)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    monkeypatch.setattr(native.browser_previews, "cached_window", lambda *args: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("cache-only request attempted source acquisition")

    monkeypatch.setattr(native.browser_previews, "source", forbidden)
    browser = FootageBrowser(lambda: native.r)
    with pytest.raises(ValueError, match="not cached"):
        asyncio.run(browser.open(asset, "r1", profile="standard", cache_only=True))
    assert not browser.sessions
    assert browser.opening == 0


def test_widget_resource_revision_identifies_template():
    import hashlib
    from bridge.mcp_footage import render_footage_widget

    template = (Path(__file__).resolve().parents[1] / "bridge/footage_browser.html").read_text()
    revision = hashlib.sha256(template.encode()).hexdigest()[:12]
    rendered = render_footage_widget()
    assert "__BLACKBOX_WIDGET_REVISION__" not in rendered
    assert revision in rendered


def test_embedded_playback_core_matches_shared_source():
    root = Path(__file__).resolve().parents[1]
    core = (root / "bridge/playback_core.js").read_text().strip()
    for name in ("blackbox-portable-dashboard.html", "bridge/footage_browser.html"):
        html = (root / name).read_text()
        embedded = html.split("/* PLAYBACK_CORE_BEGIN */\n", 1)[1].split("\n/* PLAYBACK_CORE_END */", 1)[0]
        assert embedded == core


def test_cached_mcp_open_rechecks_access_without_acquisition(native, monkeypatch):
    from bridge.media_representations import representation_key

    asset, _ = shared_asset(native)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    broker = native.browser_previews
    duration = broker.source(asset, "r1", online=False)[2]
    end = min(duration, 20)
    key = representation_key(asset, "r1", 0, end, "standard")
    assert broker.cache.put(key, b"derived fixture", duration, end)

    def forbidden(*args, **kwargs):
        raise AssertionError("cache-only open attempted source acquisition")

    monkeypatch.setattr(broker, "open", forbidden)
    browser = FootageBrowser(lambda: native.r)

    async def run():
        opened = await browser.open(asset, "r1", profile="standard", cache_only=True)
        assert opened["state"] == "ready"
        assert browser.chunk(opened["session_id"], 0)[1] == b"derived fixture"
        native.retrieval.set_scope(asset, "private")
        with pytest.raises(ValueError, match="unavailable"):
            browser.chunk(opened["session_id"], 0)
        browser.close(opened["session_id"])

    asyncio.run(run())


def test_readiness_does_not_probe_source(native, monkeypatch):
    asset, _ = shared_asset(native)
    broker = native.browser_previews

    def forbidden(*args, **kwargs):
        raise AssertionError("readiness must not probe a source")

    monkeypatch.setattr(broker, "source", forbidden)
    revision = native.r.get(asset)["revision"]
    readiness = broker.availability(asset, revision)["readiness"]
    assert readiness["schema_version"] == 1
    assert readiness["source_revision"] == revision
    assert readiness["playback"] == "UNKNOWN"
    assert readiness["representation"] is None


def test_prefetch_metrics_are_validated_and_aggregated():
    from bridge.qoe import Event, aggregate, reduce_events

    event = Event.model_validate({
        "session_id": "a" * 32, "trace_id": "a" * 32, "span_id": "b" * 16,
        "sequence": 0, "platform": "web", "asset_id": "c" * 64,
        "kind": "resources", "monotonic_ms": 1,
        "prefetch_hit": True, "prefetch_bytes": 100, "prefetch_waste_bytes": 25,
    })
    event.validate_semantics()
    row = reduce_events([event.model_dump()])
    metrics = aggregate([row])
    assert metrics["prefetch_samples"] == 1
    assert metrics["prefetch_hit_rate"] == 1
    assert metrics["prefetch_bytes"] == 100
    assert metrics["prefetch_waste_bytes"] == 25
    assert aggregate([{}])["prefetch_hit_rate"] is None


def test_mcp_widget_reuses_prefetch_without_second_transfer(tmp_path):
    import base64
    import os
    import shutil
    import subprocess
    from playwright.sync_api import sync_playwright

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    path = tmp_path / "fixture.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=160x90:r=15:d=2", "-c:v", "libx264", "-pix_fmt",
                    "yuv420p", "-movflags", "+faststart", str(path)], check=True)
    media = base64.b64encode(path.read_bytes()).decode()
    root = Path(__file__).resolve().parents[1]
    html = (root / "bridge/footage_browser.html").read_text()
    html = html.replace("<head>", """<head><meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; media-src data:">""")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
        try:
            page = browser.new_page(viewport={"width": 900, "height": 760})
            page.set_content("<html><body></body></html>")
            page.evaluate("""({html,media})=>{
              const frame=document.createElement('iframe');
              frame.sandbox='allow-scripts';frame.style='width:700px;height:700px;border:0';
              window.calls=[];
              window.addEventListener('message',e=>{
                if(e.source!==frame.contentWindow||e.data?.jsonrpc!=='2.0')return;
                const m=e.data,reply=result=>e.source.postMessage({jsonrpc:'2.0',id:m.id,result},'*');
                if(m.method==='ui/initialize')reply({hostContext:{displayMode:'inline',theme:'dark',availableDisplayModes:['inline','fullscreen']}});
                else if(m.method==='ui/notifications/initialized')e.source.postMessage({jsonrpc:'2.0',
                  method:'ui/notifications/tool-result',params:{structuredContent:{query:'fixture',
                    results:[{asset_id:'a'.repeat(64),revision:'r1',filename:'Fixture',
                      start_seconds:0,duration_seconds:2,availability:{preview:'server_cached'}}]}}},'*');
                else if(m.method==='tools/call'){
                  const n=m.params.name,a=m.params.arguments;window.calls.push({name:n,args:a});
                  if(n==='footage_preview_chunk'){
                    reply({structuredContent:{offset:a.offset,size:atob(media).length},content:[],
                      _meta:{'blackbox/media':{kind:'video/mp4',data:media}}});return
                  }
                  const data=n==='footage_preview_open'?{session_id:'fixture',state:'ready',
                    size:atob(media).length,start_seconds:0,end_seconds:2,duration_seconds:2}:
                    n==='footage_poster'?{state:'missing'}:{};
                  reply({structuredContent:data,content:[]})
                }
              });
              frame.srcdoc=html;document.body.append(frame)
            }""", {"html": html, "media": media})
            page.wait_for_function("window.calls.some(c=>c.name==='footage_preview_close')", timeout=10000)
            frame = page.frame_locator("iframe")
            frame.get_by_role("button", name="▶ Play").click()
            video = frame.locator("video")
            video.wait_for()
            video.evaluate("""v=>new Promise((resolve,reject)=>{
              const t=setTimeout(()=>reject(Error('no presented frame')),10000);
              v.requestVideoFrameCallback(()=>{clearTimeout(t);resolve(true)});
              v.play().catch(()=>{});
            })""")
            calls = page.evaluate("window.calls")
            opens = [c for c in calls if c["name"] == "footage_preview_open"]
            assert len(opens) == 1 and opens[0]["args"]["cache_only"] is True
            assert sum(c["name"] == "footage_preview_chunk" for c in calls) == 1
            assert any(c["name"] == "footage_availability" for c in calls)
        finally:
            browser.close()
