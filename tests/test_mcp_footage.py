"""MCP discovery, shared scope and local preview transport for the footage browser."""
import asyncio
import base64
from contextlib import asynccontextmanager
import time

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bridge import companion
from bridge.browser_previews import BrowserPreviews, Chunk
from bridge.mcp_footage import CHUNK, FootageBrowser, URI, register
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
    register(server, lambda: native.r)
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
        native.retrieval.set_scope(asset, "private")
        result = rpc("tools/call", {"name": "search_footage", "arguments": {"query": "workshop"}}).json()["result"]
        assert result["structuredContent"]["results"] == []


def test_photo_preview_is_local_only_and_rechecks_scope(native):
    asset, agent = shared_asset(native)
    browser = FootageBrowser(lambda: native.r)
    broker = native.browser_previews
    async def run():
        preview = await browser.open(asset, "r1", 2)
        key = preview["session_id"]
        job = broker.claim(agent)["job"]
        assert job and not job["network_allowed"]
        denied = broker.network_required(agent, job["session_id"])
        assert denied["state"] == "unavailable"
        assert browser.status(key)["state"] == "unavailable"
        browser.close(key)
        preview = await browser.open(asset, "r1", 2)
        key = preview["session_id"]
        job = broker.claim(agent)["job"]
        data = bytes.fromhex("000000186674797069736f6d") + b"x" * (CHUNK + 10)
        for offset in range(0, len(data), 512 * 1024):
            raw = data[offset:offset + 512 * 1024]
            broker.receive(agent, job["session_id"], Chunk(offset=offset,
                data=base64.b64encode(raw).decode(), final=offset + len(raw) == len(data)))
        assert browser.status(key)["size"] == len(data)
        assert base64.b64decode(browser.chunk(key, 0)["data"]) == data[:CHUNK]
        with pytest.raises(ValueError):
            browser.chunk(key, 1)
        native.retrieval.set_scope(asset, "private")
        with pytest.raises(ValueError):
            browser.chunk(key, 0)
        browser.close(key)
        with pytest.raises(ValueError):
            await browser.open(asset, "r1", 0)
    asyncio.run(run())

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
    browser = FootageBrowser(lambda: native.r)
    async def run():
        p = await browser.open(item["asset_id"], item["revision"], 0)
        key = p["session_id"]
        await browser.sessions[key].task
        state = browser.status(key)
        assert state["state"] == "ready"
        data = b"".join(base64.b64decode(browser.chunk(key, i)["data"])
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
