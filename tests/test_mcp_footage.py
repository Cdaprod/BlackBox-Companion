"""MCP discovery, shared scope and local preview transport for the footage browser."""
import asyncio
import base64
import secrets
import os
from contextlib import asynccontextmanager
import time

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bridge import companion
from bridge.browser_previews import BrowserPreviews, Chunk
from bridge.mcp_footage import CHUNK, MAX_BYTES, MEDIA_META, MAX_SESSIONS, FootageBrowser, Preview, URI, register
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from test_native_agents import native, reference


def shared_asset(native):
    agent = native.pair("Mac")["agent_id"]
    asset = native.discover(agent, reference())["assets"][0]["asset_id"]
    native.retrieval.set_scope(asset, "personal")
    with native.r.db() as db:
        db.execute("UPDATE media_agents SET last_seen=? WHERE id=?", (time.time(), agent))
    native.browser_previews = BrowserPreviews(native.r, native)
    native.browser_previews.workers[agent] = time.monotonic()
    return asset, agent


def test_web_source_availability_uses_authorized_local_probe(native, monkeypatch):
    asset, _ = shared_asset(native)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    browser = FootageBrowser(lambda: native.r)
    monkeypatch.setattr(companion, "footage_browser", browser)
    calls = []
    def probe(asset_id, revision):
        calls.append((asset_id, revision))
        return "local"
    monkeypatch.setattr(native.browser_previews, "probe", probe)
    def auth(req):
        if req.headers.get("x-owner") != "yes":raise HTTPException(401)
    app = FastAPI()
    companion.install(app, auth)
    client = TestClient(app)
    body = {"asset_id": asset, "revision": native.r.get(asset)["revision"]}
    assert client.post("/api/media/source-availability", json=body).status_code == 401
    response = client.post("/api/media/source-availability", headers={"x-owner":"yes"}, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["availability"]["source"] == "local"
    assert calls == [(asset, body["revision"])]
    native.retrieval.set_scope(asset, "private")
    assert client.post("/api/media/source-availability", headers={"x-owner":"yes"}, json=body).status_code == 404
    assert len(calls) == 1


def test_read_tunnel_discovery_and_search(native, monkeypatch):
    asset, agent = shared_asset(native)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    def search(query, limit, **kwargs):
        assert kwargs == {"audience": "personal_mcp", "media_type": "video"}
        return {"ranking": "rank fusion", "matches": [
            {"asset_id": asset, "revision": "r1", "observation": {
                "value": "A workshop", "start_seconds": 2, "end_seconds": 5}},
            {"asset_id": asset, "revision": "r1", "observation": {"value": "duplicate"}},
        ]}
    monkeypatch.setattr(native, "search", search)
    server = FastMCP("Test BlackBox", stateless_http=True, json_response=True, streamable_http_path="/",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
            allowed_hosts=["localhost:*"], allowed_origins=[]))
    browser = register(server, lambda: native.r)
    @asynccontextmanager
    async def life(app):
        async with server.session_manager.run():
            yield
    app = FastAPI(lifespan=life)
    def auth(req):
        if req.headers.get("x-test-role") != "shared":
            raise HTTPException(401)
    app.mount("/mcp-read", companion.AuthenticatedMCP(server.streamable_http_app(), auth))
    headers = {"x-test-role": "shared", "Accept": "application/json, text/event-stream"}
    with TestClient(app, base_url="http://localhost:8795") as client:
        def rpc(method, params=None):
            return client.post("/mcp-read/", headers=headers,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
        assert client.post("/mcp-read/", json={"jsonrpc":"2.0","id":1,"method":"tools/list"}).status_code == 401
        tools = {t["name"]: t for t in rpc("tools/list").json()["result"]["tools"]}
        assert tools["search_footage"]["_meta"]["ui"]["resourceUri"] == URI
        assert tools["footage_preview_chunk"]["_meta"]["ui"]["visibility"] == ["app"]
        resource = rpc("resources/read", {"uri": URI}).json()["result"]["contents"][0]
        assert resource["mimeType"] == "text/html;profile=mcp-app"
        assert "ui/initialize" in resource["text"] and "<video" not in resource["text"]  # created by JS
        result = rpc("tools/call", {"name": "search_footage", "arguments": {"query": "workshop"}}).json()["result"]
        assert not result.get("isError")
        hits = result["structuredContent"]["results"]
        assert len(hits) == 1 and hits[0]["start_seconds"] == 2
        assert "locator" not in hits[0]
        key = "test-preview"
        raw = b"video fixture" * (CHUNK // 10)
        browser.sessions[key] = Preview(asset, "r1", 0, 2, time.monotonic()+60, 2, data=raw, state="ready")
        response = rpc("tools/call", {"name": "footage_preview_chunk",
            "arguments": {"session_id": key, "offset": 0}})
        assert len(response.content) < 263000
        chunk = response.json()["result"]
        assert chunk["structuredContent"] == {"offset": 0, "size": len(raw)}
        assert base64.b64decode(chunk["_meta"][MEDIA_META]["data"]) == raw[:CHUNK]
        assert all("data" not in c for c in chunk["content"])
        assert len(chunk["_meta"][MEDIA_META]["data"]) <= 262144
        browser.close(key)
        native.retrieval.set_scope(asset, "private")
        result = rpc("tools/call", {"name": "search_footage", "arguments": {"query": "workshop"}}).json()["result"]
        assert result["structuredContent"]["results"] == []


def test_photo_preview_uses_scoped_cloud_grant_and_rechecks_scope(native):
    from bridge.acquisition_policy import AcquisitionPolicy
    asset, agent = shared_asset(native)
    native.acquisition = AcquisitionPolicy(native)
    browser = FootageBrowser(lambda: native.r)
    broker = native.browser_previews
    async def run():
        preview = await browser.open(asset, "r1", 2)
        key = preview["session_id"]
        job = broker.claim(agent)["job"]
        assert job and not job["network_allowed"]
        admitted = broker.network_required(agent, job["session_id"])
        assert admitted["state"] == "queued" and admitted["network_allowed"]
        assert browser.status(key)["phase"] == "retrieving_cloud"
        cloud = broker.claim(agent)["job"]
        assert cloud["network_allowed"] and cloud["acquisition"]["network_allowed"]
        grant = cloud["acquisition"]["id"]
        assert native.acquisition.active(agent, grant)
        assert not native.acquisition.active("other-agent", grant)
        native.acquisition.finish(agent, grant, 1024, "active")
        broker.phase(agent, cloud["session_id"], "preparing_preview", source_bytes=1024)
        assert browser.status(key)["phase"] == "preparing_preview"
        browser.close(key)
        assert not native.acquisition.active(agent, grant)
        preview = await browser.open(asset, "r1", 2)
        key = preview["session_id"]
        job = broker.claim(agent)["job"]
        data = bytes.fromhex("000000186674797069736f6d") + b"x" * (CHUNK + 10)
        for offset in range(0, len(data), 512 * 1024):
            raw = data[offset:offset + 512 * 1024]
            broker.receive(agent, job["session_id"], Chunk(offset=offset,
                data=base64.b64encode(raw).decode(), final=offset + len(raw) == len(data)))
        assert browser.status(key)["size"] == len(data)
        assert browser.chunk(key, 0)[1] == data[:CHUNK]
        with pytest.raises(ValueError):
            browser.chunk(key, 1)
        native.retrieval.set_scope(asset, "private")
        with pytest.raises(ValueError):
            browser.chunk(key, 0)
        browser.close(key)
        with pytest.raises(ValueError):
            await browser.open(asset, "r1", 0)
    asyncio.run(run())


def test_interactive_cloud_is_scoped_and_revocable(native):
    from bridge.acquisition_policy import AcquisitionPolicy, Update
    from bridge.browser_previews import OpenPreview
    from bridge.transcription import NativeAudio
    asset, agent = shared_asset(native)
    native.audio = NativeAudio(native)
    native.acquisition = AcquisitionPolicy(native)
    broker = native.browser_previews
    policy = native.acquisition
    request = OpenPreview(asset_id=asset, revision="r1", start=0.0)
    # Local-only/background requests cannot request a cloud grant.
    local = broker.open(request, local_only=True)["session_id"]
    broker.claim(agent)
    assert broker.network_required(agent, local)["failure_reason"] == "source_network_required"
    broker.remove(local)
    with native.r.db() as db:
        assert policy.reserve(db, agent, asset, "r1", "preview") is None
    key = broker.open(request, interactive=True)["session_id"]
    broker.claim(agent)
    assert broker.network_required(agent, key)["state"] == "queued"
    job = broker.claim(agent)["job"]
    grant = job["acquisition"]["id"]
    native.retrieval.set_scope(asset, "private")
    with pytest.raises(HTTPException):
        broker.get(key)
    assert not policy.active(agent, grant)
    native.retrieval.set_scope(asset, "personal")
    current = policy.status()
    policy.configure(Update(**{**current['policy'], 'paused': True}, expected_epoch=current['epoch'],
                            confirmed=True, provenance='Synthetic pause'))
    key = broker.open(request, interactive=True)["session_id"]
    broker.claim(agent)
    assert broker.network_required(agent, key)["failure_reason"] == "policy_paused"
    broker.remove(key)


def test_interactive_preview_cancel_expiry_and_budget(native):
    from bridge.acquisition_policy import AcquisitionPolicy
    from bridge.browser_previews import OpenPreview
    asset, agent = shared_asset(native)
    native.acquisition = AcquisitionPolicy(native)
    broker = native.browser_previews
    request = OpenPreview(asset_id=asset, revision="r1", start=0.0)
    key = broker.open(request, interactive=True)["session_id"]
    broker.claim(agent)
    broker.network_required(agent, key)
    grant = broker.claim(agent)["job"]["acquisition"]["id"]
    broker.remove(key)
    assert not native.acquisition.active(agent, grant)
    with native.r.db() as db:
        assert native.acquisition.reserve(db, agent, asset, "r1", "interactive_preview") is None
        db.execute("UPDATE acquisition_leases SET expires=0 WHERE id=?", (grant,))
    key = broker.open(request, interactive=True)["session_id"]
    broker.claim(agent)
    assert broker.network_required(agent, key)["state"] == "queued"
    broker.claim(agent)
    broker.fail(agent, key, "budget")
    browser = FootageBrowser(lambda: native.r)
    from bridge.mcp_footage import Preview
    browser.sessions["test"] = Preview(asset, "r1", 0, 5, time.monotonic()+60, 10, photo=key)
    assert browser.status("test")["unavailable_reason"] == "source_budget"
    broker.sessions[key].expiry = time.monotonic()-1
    with pytest.raises(HTTPException):
        broker.get(key)
    browser.close("test")

def test_filesystem_preview_decodes_and_rechecks_revision(native, monkeypatch, tmp_path):
    import json
    import shutil
    import subprocess
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe required")
    path = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12",
                    "-t", "2", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", str(path)],
                   check=True, timeout=30)
    monkeypatch.setenv("MEDIA_SOURCE_ROOTS", json.dumps({"share": str(tmp_path)}))
    monkeypatch.setattr(native.r, "native", native, raising=False)
    item = native.r.register("share", "clip.mp4")
    native.retrieval.set_scope(item["asset_id"], "personal")
    native.browser_previews = BrowserPreviews(native.r, native)
    browser = FootageBrowser(lambda: native.r)
    async def run():
        p = await browser.open(item["asset_id"], item["revision"], 0, "standard")
        key = p["session_id"]
        deadline=time.monotonic()+30
        while (state:=browser.status(key))["state"]!="ready" and time.monotonic()<deadline:
            assert state["state"]!="unavailable",state
            await asyncio.sleep(.05)
        assert state["state"] == "ready"
        data = b"".join(browser.chunk(key, i)[1]
                        for i in range(0, state["size"], CHUNK))
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
                                "-of", "json", "-i", "pipe:0"], input=data, capture_output=True, check=True)
        assert json.loads(probe.stdout)["streams"][0]["codec_name"] == "h264"
        native.retrieval.set_scope(item["asset_id"], "private")
        with pytest.raises(ValueError):
            browser.chunk(key, 0)
        browser.close(key)
    asyncio.run(run())

def test_search_uses_existing_vectors_and_shared_scope(native):
    import json
    asset, agent = shared_asset(native)
    other = reference().model_dump()
    other["assets"][0].update(local_identifier="private-local", cloud_identifier="private-cloud",
                              filename="private.mov")
    from bridge.native_agents import Discovery
    private = native.discover(agent, Discovery.model_validate(other))["assets"][0]["asset_id"]
    native.retrieval.set_scope(private, "private")
    space = json.dumps({"model":"all-minilm:22m", "digest":"text1", "modality":"text",
                        "dimensions":2, "normalization":"l2", "version":1}, sort_keys=True)
    for aid, identity in [(asset, "test-shared-vector"), (private, "test-private-vector")]:
        native.retrieval.upsert_many(space, [{"id":identity, "asset_id":aid, "revision":"r1",
            "level":"L1", "provider":"apple_photos", "vector":[1.,0.],
            "payload":{"value":"Workshop equipment", "start_seconds":2, "end_seconds":5}}])
    native.retrieval.governor.last_background = time.monotonic() - 3
    native.retrieval.reconcile()
    native.r.native = native
    async def run():
        browser = FootageBrowser(lambda: native.r)
        result = await browser.search("unrelated phrase")
        assert [hit["asset_id"] for hit in result["results"]] == [asset]
        assert result["degraded_reason"] is None
    asyncio.run(run())

def test_preview_reservations_and_photo_byte_limit(native):
    asset, agent = shared_asset(native)
    browser = FootageBrowser(lambda: native.r)
    broker = native.browser_previews
    async def run():
        keys = [(await browser.open(asset, "r1", 0))["session_id"] for _ in range(MAX_SESSIONS)]
        with pytest.raises(ValueError, match="capacity"):
            await browser.open(asset, "r1", 0)
        job = broker.claim(agent)["job"]
        session = broker.sessions[job["session_id"]]
        assert session.max_bytes == MAX_BYTES and not job["network_allowed"]
        session.data.extend(b"x" * (MAX_BYTES-1))
        with pytest.raises(HTTPException) as exc:
            broker.receive(agent, session.key, Chunk(offset=MAX_BYTES-1,
                data=base64.b64encode(b"xx").decode(), final=False))
        assert exc.value.status_code == 413 and session.key not in broker.sessions
        for key in keys:
            browser.close(key)
        assert not browser.sessions
    asyncio.run(run())


def test_owner_access_without_positive_scope_and_explicit_denial(native, monkeypatch):
    import json
    from bridge.native_agents import Discovery
    agent = native.pair("Mac")["agent_id"]
    owner = native.discover(agent, reference())["assets"][0]["asset_id"]
    other = reference().model_dump()
    other["assets"][0].update(local_identifier="denied", cloud_identifier="denied", filename="denied.mov")
    denied = native.discover(agent, Discovery.model_validate(other))["assets"][0]["asset_id"]
    native.retrieval.set_scope(denied, "private")
    monkeypatch.setattr(companion, "assets", native.r)
    monkeypatch.setattr(companion, "native", native)
    assert native.retrieval.can_access(owner, "personal_mcp")
    assert not native.retrieval.can_access(denied, "personal_mcp")
    assert not native.retrieval.can_access("missing", "personal_mcp")
    assert [a["asset_id"] for a in companion.read_assets()["assets"]] == [owner]
    with pytest.raises(ValueError, match="private"):
        companion.read_segment(denied)
    space = json.dumps({"model":"all-minilm:22m","digest":"text1","modality":"text",
                        "dimensions":2,"normalization":"l2","version":1}, sort_keys=True)
    for asset, identity in [(owner, "owner-vector"), (denied, "denied-vector")]:
        native.retrieval.upsert_many(space, [{"id":identity,"asset_id":asset,"revision":"r1",
            "level":"L1","provider":"apple_photos","vector":[1.,0.],
            "payload":{"value":"Workshop equipment","start_seconds":2,"end_seconds":5}}])
    native.retrieval.governor.last_background = time.monotonic() - 3
    native.retrieval.reconcile()
    assert {r["asset_id"] for r in native.search("workshop", audience="personal_mcp")["matches"]} == {owner}
    browser = FootageBrowser(lambda: native.r)
    assert browser.authorized(owner)["asset_id"] == owner
    with pytest.raises(ValueError):
        browser.authorized(denied)
    # A denial also invalidates an already prepared preview on the next read.
    key = "prepared"
    browser.sessions[key] = Preview(owner, "r1", 0, 2, time.monotonic()+60, 2, data=b"fixture", state="ready")
    native.retrieval.set_scope(owner, "private")
    with pytest.raises(ValueError):
        browser.chunk(key, 0)
    browser.close(key)
    assert native.retrieval.scope(owner)["publishing_allowed"] is False


def test_read_connection_revocation_rejects_subsequent_requests(monkeypatch):
    @asynccontextmanager
    async def life(app):
        async with server.session_manager.run():
            yield
    server = FastMCP("Owner", stateless_http=True, json_response=True, streamable_http_path="/",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
            allowed_hosts=["localhost:*"], allowed_origins=[]))
    @server.tool()
    def owner_data() -> dict:
        return {"ok": True}
    app = FastAPI(lifespan=life)
    app.mount("/mcp-read", companion.AuthenticatedMCP(server.streamable_http_app(), companion.require_read_token))
    monkeypatch.setenv("MCP_READ_TOKEN", secrets.token_hex(16))
    headers = {"Accept": "application/json, text/event-stream"}
    headers["Authorization"] = f"Bearer {os.environ['MCP_READ_TOKEN']}"
    body = {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"owner_data","arguments":{}}}
    with TestClient(app, base_url="http://localhost:8795") as client:
        assert client.post("/mcp-read/", headers=headers, json=body).status_code == 200
        assert client.post("/mcp-read/", json=body).status_code == 401
        monkeypatch.setenv("MCP_READ_TOKEN", "")
        assert client.post("/mcp-read/", headers=headers, json=body).status_code == 401
        monkeypatch.setenv("MCP_READ_TOKEN", "b" * 32)
        assert client.post("/mcp-read/", headers=headers, json=body).status_code == 401

@pytest.mark.parametrize("width", [900, 390])
def test_widget_sandbox_playback_and_release(tmp_path, width):
    import base64
    import shutil
    import subprocess
    from pathlib import Path
    playwright = pytest.importorskip("playwright.sync_api")
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    clip = tmp_path / "preview.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12",
                    "-t", "3", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(clip)], check=True, timeout=30)
    media = base64.b64encode(clip.read_bytes()).decode()
    csp = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; media-src data:">"""
    html = (Path(__file__).resolve().parents[1] / "bridge/footage_browser.html").read_text()
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except playwright.Error:
            pytest.skip("Playwright Chromium is not installed or cannot launch")
        try:
            page = browser.new_page(viewport={"width": width, "height": 760})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_content("<html><body></body></html>")
            page.evaluate("""({html,media})=>{
              const size=atob(media).length, frame=document.createElement('iframe');
              window.calls=[];window.sizes=[];window.teardowns=[];frame.setAttribute('sandbox','allow-scripts');
              frame.style='width:100%;height:700px;border:0';
              window.addEventListener('message',e=>{
                if(e.source!==frame.contentWindow||e.data?.jsonrpc!=='2.0')return;
                const m=e.data,reply=result=>e.source.postMessage({jsonrpc:'2.0',id:m.id,result},'*');
                if(m.id===99999){window.teardowns.push(m);return}
                if(m.method==='ui/notifications/size-changed'){window.sizes.push(m.params);return}
                if(m.method==='ui/request-display-mode'){reply({mode:m.params.mode});return}
                if(m.method==='ui/initialize')reply({hostContext:{displayMode:'inline',theme:'dark',availableDisplayModes:['inline','fullscreen']}});
                else if(m.method==='ui/notifications/initialized')e.source.postMessage({jsonrpc:'2.0',
                  method:'ui/notifications/tool-result',params:{structuredContent:{query:'workshop',
                  results:[{asset_id:'fixture',revision:'r1',filename:'Workshop clip',start_seconds:0},
                  {asset_id:'other',revision:'r1',filename:'Second clip',start_seconds:0}]}}},'*');
                else if(m.method==='tools/call'){
                  const n=m.params.name,a=m.params.arguments;window.calls.push(n);let data={};
                  if(n==='footage_poster')data={state:'missing'};
                  if(n==='footage_preview_open')data={session_id:'fixture',state:'ready',size,
                    start_seconds:0,end_seconds:3,duration_seconds:3};
                  if(n==='footage_preview_open'&&window.deferOpen){window.finishOpen=()=>reply({structuredContent:data,content:[]});return}
                  if(n==='footage_preview_chunk'){
                    const bytes=atob(media).slice(a.offset,a.offset+196608);
                    reply({structuredContent:{offset:a.offset,size},content:[],
                      _meta:{'blackbox/media':{kind:'video/mp4',data:btoa(bytes)}}});return;
                  }
                  reply({structuredContent:data,content:[]});
                }
              });
              frame.srcdoc=html;document.body.append(frame);
            }""", {"html": html.replace("<head>", "<head>"+csp), "media": media})
            frame = page.frame_locator("iframe")
            play = frame.get_by_role("button", name="▶ Play")
            play.wait_for()
            assert "footage_preview_open" not in page.evaluate("window.calls")
            page.wait_for_function("window.sizes.length > 0")
            assert frame.locator("#grid .tile").count() == 2
            if width == 390:
                assert frame.locator("body").evaluate("b=>b.getBoundingClientRect().height") <= 340
            frame.get_by_role("button", name="Select Second clip").click()
            assert frame.locator("#featured").get_by_text("Second clip").count() == 1
            frame.get_by_role("button", name="Select Workshop clip").click()
            play.click()
            video = frame.locator("video")
            video.wait_for()
            video.evaluate("v=>{window.previewRef=v;v.pause()}")
            frame.get_by_role("button", name="Expand browser").click()
            assert video.evaluate("v=>v===window.previewRef")
            frame.get_by_role("button", name="Return to chat").click()
            assert video.evaluate("v=>v===window.previewRef")
            video.evaluate("(v)=>{v.pause();v.currentTime=1.5}")
            page.wait_for_timeout(500)
            assert video.evaluate("(v)=>v.readyState>=2 && v.videoWidth===320 && Math.abs(v.currentTime-1.5)<0.2")
            video.evaluate("(v)=>{v.currentTime=v.duration-0.02;v.play()}")
            frame.get_by_role("button", name="Replay", exact=True).wait_for()
            assert video.count() == 1 and not errors
            opens = page.evaluate("window.calls.filter(x=>x==='footage_preview_open').length")
            frame.get_by_role("button", name="Replay", exact=True).click()
            assert page.evaluate("window.calls.filter(x=>x==='footage_preview_open').length") == opens
            video.evaluate("v=>v.pause()")
            frame.get_by_role("button", name="Select Second clip").click()
            frame.get_by_role("button", name="Select Workshop clip").click()
            frame.get_by_role("button", name="▶ Play").click()
            video.wait_for()
            assert page.evaluate("window.calls.filter(x=>x==='footage_preview_open').length") == opens
            assert page.evaluate("window.calls.includes('footage_availability')")
            video.evaluate("v=>v.pause()")
            frame.locator("body").evaluate("""b=>{Object.defineProperty(window,'visualViewport',
              {value:{height:100,addEventListener(){}},configurable:true});window.dispatchEvent(new Event('resize'))}""")
            assert frame.locator("html").get_attribute("data-tight") == "true"
            assert frame.locator("#stage").evaluate("e=>e.getBoundingClientRect().height") <= 110
            page.evaluate("window.deferOpen=true")
            frame.get_by_role("button", name="Select Second clip").click()
            frame.get_by_role("button", name="▶ Play").click()
            page.wait_for_function("typeof window.finishOpen==='function'")
            frame.get_by_role("button", name="Select Workshop clip").click()
            page.evaluate("window.finishOpen()")
            page.wait_for_function("window.calls.includes('footage_preview_close')")
            assert video.count() == 0 and frame.locator("#filename").inner_text() == "Workshop clip"
            page.evaluate("""()=>document.querySelector('iframe').contentWindow.postMessage({jsonrpc:'2.0',
                id:99999,method:'ui/resource-teardown',params:{reason:'test'}},'*')""")
            page.wait_for_function("window.teardowns.length===1")
            assert page.evaluate("window.teardowns[0].result !== undefined")
        finally:
            browser.close()

def test_preview_cache_limits_expiry_pins_and_lru():
    from bridge.mcp_footage import PreviewCache
    now = [0.0]
    cache = PreviewCache(budget=12, ttl=10, clock=lambda: now[0])
    assert cache.put(("a",), b"aaaaaa", 5, 5)
    assert cache.acquire(("a",)) == (6, 5, 5)
    assert cache.put(("b",), b"bbbbbb", 5, 5)
    assert cache.put(("c",), b"cccccc", 5, 5)
    assert cache.acquire(("b",)) is None
    assert cache.read(("a",), 0) == (b"aaaaaa", 6)
    now[0] = 11
    assert cache.acquire(("a",)) is None
    assert cache.read(("a",), 0)[0] == b"aaaaaa"
    cache.release(("a",))
    assert cache.bytes == 0
    assert cache.put(("b",),b"video",1,1)
    assert cache.acquire(("b",))
    cache.entries[("b",)]["file"].seek(0)
    cache.entries[("b",)]["file"].write(b"other")
    assert cache.acquire(("b",)) is None
    with pytest.raises(ValueError):cache.read_range(("b",),0,5)
    cache.release(("b",))
    assert ("b",) not in cache.entries
    cache.close()


def test_preview_phase_is_scoped_and_monotonic(native):
    from bridge.acquisition_policy import AcquisitionPolicy
    from bridge.browser_previews import OpenPreview
    asset, agent = shared_asset(native)
    native.acquisition = AcquisitionPolicy(native)
    broker = native.browser_previews
    key = broker.open(OpenPreview(asset_id=asset, revision="r1", start=0.0), interactive=True)["session_id"]
    broker.claim(agent)
    with pytest.raises(HTTPException):
        broker.phase("other", key, "resolving_source")
    with pytest.raises(HTTPException):
        broker.phase(agent, key, "retrieving_cloud", 1)
    broker.network_required(agent, key)
    broker.claim(agent)
    broker.phase(agent, key, "retrieving_cloud", 1024)
    broker.phase(agent, key, "preparing_preview", 2048)
    broker.phase(agent, key, "retrieving_cloud", 512)
    assert broker.get(key).phase == "preparing_preview"
    assert broker.get(key).source_bytes == 2048
    with pytest.raises(HTTPException):
        broker.phase(agent, key, "preparing_preview", 2**40)
    broker.remove(key)

def test_availability_probe_is_local_only_scoped_and_prioritized(native):
    from bridge.browser_previews import OpenPreview
    asset, agent = shared_asset(native)
    broker = native.browser_previews
    assert broker.claim(agent)["job"] is None
    assert broker.probe(asset, "r1") == "queued"
    preview = broker.open(OpenPreview(asset_id=asset, revision="r1", start=0.0), local_only=True)["session_id"]
    assert not broker.claim(agent)["job"].get("probe_only", False)
    broker.remove(preview)
    probe = broker.claim(agent)["job"]
    assert probe["probe_only"] and "network_allowed" not in probe
    with pytest.raises(HTTPException):
        broker.probe_receipt("other", probe["session_id"], "local")
    broker.probe_receipt(agent, probe["session_id"], "cloud")
    assert broker.probe(asset, "r1") == "cloud"
    native.retrieval.set_scope(asset, "private")
    assert broker.probe(asset, "r1") == "unknown"
    with pytest.raises(HTTPException):
        broker.probe_receipt(agent, probe["session_id"], "local")
    broker.revoke(agent)
    assert not broker.probes


def test_proxy_profiles_encode_and_validate(tmp_path):
    import json, shutil, subprocess, threading
    from bridge.media_representations import ProxyEncoder, PROFILES, ProxyFailure, representation_key
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe required")
    source=tmp_path/"source.mp4"
    subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=640x360:rate=60",
        "-f","lavfi","-i","sine=frequency=440","-t","1.5","-c:v","libx264","-threads","1",
        "-pix_fmt","yuv420p","-c:a","aac",str(source)],check=True,timeout=30)
    encoder=ProxyEncoder()
    for profile,(edge,fps,_,_,_,limit) in PROFILES.items():
        data=encoder.encode(source,profile,0.1,1.2,threading.Event())
        assert len(data)<limit and data.index(b"moov")<data.index(b"mdat")
        target=tmp_path/(profile+".mp4");target.write_bytes(data)
        info=json.loads(subprocess.check_output(["ffprobe","-v","error","-show_streams","-of","json",str(target)]))
        video=next(s for s in info["streams"] if s["codec_type"]=="video")
        num,den=map(int,video["avg_frame_rate"].split("/"))
        assert max(video["width"],video["height"])<=edge
        assert num/den<=fps+0.1 and video["codec_name"]=="h264" and video["pix_fmt"]=="yuv420p"
        assert any(s["codec_name"]=="aac" for s in info["streams"])
    cancel=threading.Event();cancel.set()
    with pytest.raises(ProxyFailure,match="cancelled"):
        encoder.encode(source,"standard",0,1,cancel)
    assert representation_key("a","r",0,1,"standard")!=representation_key("a","r",0,1,"economy")


def test_proxy_single_flight_shared_cache_and_revocation(native,monkeypatch):
    import threading
    from bridge.browser_previews import OpenPreview,Chunk
    asset,agent=shared_asset(native)
    broker=native.browser_previews
    entered=threading.Event();proceed=threading.Event();calls=[]
    def encode(raw,profile,start,duration,cancel,timing=None):
        calls.append(profile);entered.set()
        assert proceed.wait(5)
        return b"\x00\x00\x00\x18ftyp"+b"proxy"*50
    monkeypatch.setattr(broker.encoder,"encode",encode)
    request=OpenPreview(asset_id=asset,revision="r1",start=0.0,end=5.0,profile="standard")
    one=broker.open(request,interactive=True)["session_id"]
    two=broker.open(request,interactive=True)["session_id"]
    job=broker.claim(agent)["job"]
    assert job["session_id"]==one and broker.claim(agent)["job"] is None
    raw=b"\x00\x00\x00\x18ftyp"+b"source"*30
    broker.receive(agent,one,Chunk(offset=0,data=base64.b64encode(raw).decode(),final=True))
    assert entered.wait(5);proceed.set()
    deadline=time.monotonic()+5
    while broker.get(two).state!="ready" and time.monotonic()<deadline:time.sleep(.01)
    assert broker.get(one).state==broker.get(two).state=="ready" and calls==["standard"]
    assert broker.read(broker.get(two),0,1000)[0].endswith(b"proxy")
    broker.remove(one);broker.remove(two)
    three=broker.open(request,interactive=True)["session_id"]
    assert broker.get(three).state=="ready" and broker.claim(agent)["job"] is None
    with native.r.db() as db:
        db.execute("UPDATE media_agents SET last_seen=0 WHERE id=?",(agent,))
    assert broker.get(three).state=="ready"  # Cached bytes do not need a live worker.
    native.retrieval.set_scope(asset,"private")
    with pytest.raises(HTTPException):broker.get(three)
    broker.remove(three)


def test_representation_cache_rejects_corrupt_content():
    from bridge.media_representations import PreviewCache
    cache=PreviewCache()
    assert cache.put(("a",),b"video",1,1)
    cache.entries[("a",)]["file"].seek(0)
    cache.entries[("a",)]["file"].write(b"other")
    assert cache.acquire(("a",)) is None and cache.bytes==0
    cache.close()


def test_native_proxy_failure_keeps_measured_admission(native):
    from bridge.browser_previews import OpenPreview, FailureDetails
    asset,agent=shared_asset(native)
    broker=native.browser_previews
    key=broker.open(OpenPreview(asset_id=asset,revision="r1",start=0.0,profile="standard"),interactive=True)["session_id"]
    assert broker.claim(agent)["job"]["representation_profile"]=="standard"
    details=FailureDetails(source_limit_bytes=100,observed_source_bytes=101).model_dump(exclude_none=True)
    result=broker.fail(agent,key,"source_size_limit",details)
    assert result["failure_reason"]=="source_size_limit" and result["admission"]==details
    broker.remove(key)



@pytest.mark.parametrize("release", ["cancelled", "expired"])
@pytest.mark.parametrize("measurement,observed,charged", [
    ("pre_transfer", 0, 0),
    ("partial", 1234, 1234),
    ("unknown", 1234, None),
])
def test_cancelled_preview_reconciles_late_source_receipt(native, measurement, observed, charged, release):
    from bridge.acquisition_policy import AcquisitionPolicy
    from bridge.browser_previews import OpenPreview
    asset, agent = shared_asset(native)
    policy = native.acquisition = AcquisitionPolicy(native)
    broker = native.browser_previews
    key = broker.open(OpenPreview(asset_id=asset, revision="r1", start=0.0),
                      interactive=True)["session_id"]
    broker.claim(agent)
    broker.network_required(agent, key)
    grant = broker.claim(agent)["job"]["acquisition"]
    if release == "expired":
        with native.r.db() as db:
            db.execute("UPDATE acquisition_leases SET state='expired',expires=0 WHERE id=?", (grant["id"],))
    broker.remove(key)
    assert not policy.active(agent, grant["id"])
    with pytest.raises(ValueError):
        policy.finish("other-agent", grant["id"], observed, "cancelled", measurement)
    policy.finish(agent, grant["id"], observed, "cancelled", measurement)
    expected = grant["max_source_bytes"] if charged is None else charged
    assert policy.status()["daily_accounted_source_bytes"] == expected
    policy.finish(agent, grant["id"], observed, "cancelled", measurement)
    assert policy.status()["daily_accounted_source_bytes"] == expected
    conflicting = policy.finish(agent, grant["id"], 0, "cancelled", "unknown")
    if measurement != "unknown":
        assert not conflicting["recorded"]
    assert policy.status()["daily_accounted_source_bytes"] == expected
    assert not policy.active(agent, grant["id"])


@pytest.mark.parametrize("receipt", [True, False])
def test_cloud_preview_reopen_reuses_source_charge(native, monkeypatch, receipt):
    from bridge.acquisition_policy import AcquisitionPolicy
    from bridge.browser_previews import OpenPreview, Chunk
    asset, agent = shared_asset(native)
    policy = native.acquisition = AcquisitionPolicy(native)
    broker = native.browser_previews
    monkeypatch.setattr(broker.encoder, "encode",
                        lambda *args, **kwargs: b"\x00\x00\x00\x18ftyp" + b"proxy" * 50)
    request = OpenPreview(asset_id=asset, revision="r1", start=0.0, end=5.0, profile="standard")
    key = broker.open(request, interactive=True)["session_id"]
    broker.claim(agent)
    broker.network_required(agent, key)
    grant = broker.claim(agent)["job"]["acquisition"]
    if receipt:
        policy.finish(agent, grant["id"], 4096, "active")
    broker.phase(agent, key, "preparing_preview", source_bytes=4096 if receipt else 0)
    raw = b"\x00\x00\x00\x18ftyp" + b"source" * 30
    broker.receive(agent, key, Chunk(offset=0, data=base64.b64encode(raw).decode(), final=True))
    deadline = time.monotonic() + 5
    while broker.get(key).state != "ready" and time.monotonic() < deadline:
        time.sleep(.01)
    assert broker.get(key).state == "ready"
    broker.remove(key)
    for _ in range(3):
        reopened = broker.open(request, interactive=True)["session_id"]
        assert broker.get(reopened).state == "ready"
        assert broker.read(broker.get(reopened), 0, 1000)[0].endswith(b"proxy" * 50)
        assert broker.claim(agent)["job"] is None
        broker.remove(reopened)
    assert policy.status()["daily_accounted_source_bytes"] == (4096 if receipt else grant["max_source_bytes"])
    with native.r.db() as db:
        assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 1



def test_unmeasured_preview_bytes_are_not_source_receipts(native):
    from bridge.acquisition_policy import AcquisitionPolicy
    from bridge.browser_previews import OpenPreview, Chunk
    asset, agent = shared_asset(native)
    policy = native.acquisition = AcquisitionPolicy(native)
    broker = native.browser_previews
    key = broker.open(OpenPreview(asset_id=asset, revision="r1", start=0.0),
                      interactive=True)["session_id"]
    broker.claim(agent)
    broker.network_required(agent, key)
    grant = broker.claim(agent)["job"]["acquisition"]
    raw = bytes.fromhex("0000001866747970") + b"preview" * 20
    broker.receive(agent, key, Chunk(offset=0, data=base64.b64encode(raw).decode(), final=True))
    broker.remove(key)
    assert policy.status()["daily_accounted_source_bytes"] == grant["max_source_bytes"]
