"""Read-only MCP Apps surface for shared footage. No public media URLs or source paths."""
import asyncio
import base64
from dataclasses import dataclass
import math
import secrets
import time
from pathlib import Path

from fastapi import HTTPException
from mcp.types import CallToolResult, TextContent, ToolAnnotations
try:
    from .browser_previews import OpenPreview
except ImportError:
    from browser_previews import OpenPreview

URI = "ui://blackbox/footage-browser.html"
CHUNK = 196608  # 256 KiB encoded; divisible by three
MAX_BYTES = 8 * 1024 * 1024
MAX_SESSIONS = 2
PREVIEW_BUDGET = MAX_SESSIONS * MAX_BYTES
POSTER_BYTES = 256 * 1024
MEDIA_META = "blackbox/media"
WINDOW = 20
TTL = 180

@dataclass
class Preview:
    asset: str
    revision: str
    start: float
    end: float
    expires: float
    duration: float
    photo: str | None = None
    task: object = None
    data: bytes | None = None
    state: str = "queued"

class FootageBrowser:
    def __init__(self, runtime):
        self.runtime = runtime
        self.sessions = {}
        self.encoders = asyncio.Semaphore(1)
        self.poster_slots = asyncio.Semaphore(2)
        self.search_slots = asyncio.Semaphore(2)
        self.opening = 0

    def authorized(self, asset, revision=None):
        r = self.runtime()
        if not r.native.retrieval.can_access(asset, "personal_mcp"):
            raise ValueError("Shared footage unavailable")
        item = r.get(asset)
        if revision is not None and item["revision"] != revision:
            raise ValueError("Footage revision changed")
        return item

    async def search(self, query, limit=12):
        if not query.strip() or len(query) > 1000 or not 1 <= limit <= 30:
            raise ValueError("Invalid search")
        r = self.runtime()
        if self.search_slots.locked():
            raise ValueError("Search capacity reached")
        async with self.search_slots:
            reply = await asyncio.to_thread(r.native.search, query, min(50, limit * 4),
                                             audience="personal_mcp", media_type="video")
        results, seen = [], set()
        for hit in reply.get("matches", []):
            aid, rev = hit["asset_id"], hit["revision"]
            if aid in seen:
                continue
            try:
                asset = self.authorized(aid, rev)
            except (ValueError, KeyError):
                continue
            obs = hit.get("observation") or {}
            start = obs.get("start_seconds", 0)
            end = obs.get("end_seconds", start)
            if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in (start, end)):
                continue
            seen.add(aid)
            results.append({"asset_id": aid, "revision": rev, "filename": asset["filename"],
                            "description": str(obs.get("value", ""))[:600],
                            "start_seconds": max(0, start), "end_seconds": max(start, end),
                            "duration_seconds": hit.get("duration"),
                            "rank": len(results) + 1})
            if len(results) == limit:
                break
        return {"query": query, "results": results, "ranking": reply.get("ranking"),
                "degraded_reason": reply.get("degraded_reason")}

    def close(self, key):
        p = self.sessions.pop(key, None)
        if not p:
            return
        if p.task and not p.task.done():
            p.task.cancel()
        if p.photo:
            self.runtime().native.browser_previews.remove(p.photo)
        p.data = None

    def prune(self):
        for key, p in list(self.sessions.items()):
            if time.monotonic() >= p.expires:
                self.close(key)

    def get(self, key):
        self.prune()
        p = self.sessions.get(key)
        if not p:
            raise ValueError("Preview expired or unavailable")
        self.authorized(p.asset, p.revision)
        return p

    async def encode(self, p):
        r = self.runtime()
        try:
            async with self.encoders:
                self.authorized(p.asset, p.revision)
                item, path = await asyncio.to_thread(r.resolve, p.asset)
                if item["revision"] != p.revision:
                    raise ValueError("Source changed")
                # Local registered files only. Limit output and duration, and keep it in memory.
                data = await r.pipe(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
                    "-ss", str(p.start), "-protocol_whitelist", "file,pipe", "-i", str(path), "-t", str(p.end-p.start),
                    "-map", "0:v:0", "-map", "0:a:0?", "-vf",
                    "scale=\u0027min(960,iw)\u0027:\u0027min(540,ih)\u0027:force_original_aspect_ratio=decrease:force_divisible_by=2",
                    "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-crf", "25",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                    "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"],
                    MAX_BYTES, timeout=60)
                self.authorized(p.asset, p.revision)
                await asyncio.to_thread(r.resolve, p.asset)
                self.authorized(p.asset, p.revision)
                if len(data) < 24 or data[4:8] != b"ftyp":
                    raise ValueError("Invalid preview")
                p.data, p.state = data, "ready"
        except asyncio.CancelledError:
            raise
        except (ValueError, OSError, TimeoutError):
            p.state = "unavailable"

    async def open(self, asset, revision, start=0):
        self.prune()
        if ((len(self.sessions) + self.opening + 1) * MAX_BYTES > PREVIEW_BUDGET):
            raise ValueError("Preview capacity reached; close another preview")
        self.opening += 1
        try:
            return await self._open(asset, revision, start)
        finally:
            self.opening -= 1

    async def _open(self, asset, revision, start):
        item = self.authorized(asset, revision)
        if not math.isfinite(start) or start < 0:
            raise ValueError("Invalid preview start")
        r = self.runtime()

        key = secrets.token_urlsafe(32)
        if item["source"] == "apple_photos":
            # The broker independently validates the native duration and revision.
            source = r.native.browser_previews.source(asset, revision)
            if not source:
                raise ValueError("Local source unavailable")
            duration = source[2]
        else:
            current, path = await asyncio.to_thread(r.resolve, asset)
            if current["revision"] != revision:
                raise ValueError("Source changed")
            import json
            async with self.encoders:
                probe = await r.pipe(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                    "-show_entries", "format=duration", "-of", "json", str(path)], 4096, timeout=10)
            duration = float(json.loads(probe)["format"]["duration"])
        if not isinstance(duration, (int, float)) or not math.isfinite(duration) or not 0 <= start < duration:
            raise ValueError("Invalid preview interval")
        self.authorized(asset, revision)  # Recheck after source probing.
        end = min(duration, start + WINDOW)
        p = Preview(asset, revision, start, end, time.monotonic()+TTL, duration)
        if item["source"] == "apple_photos":
            try:
                view = r.native.browser_previews.open(OpenPreview(asset_id=asset, revision=revision,
                    start=float(start), end=float(end)), interactive=True, max_bytes=MAX_BYTES)
            except HTTPException as exc:
                raise ValueError("Local preview unavailable") from exc
            p.photo = view["session_id"]
        else:
            p.task = asyncio.create_task(self.encode(p))
        self.sessions[key] = p
        asyncio.get_running_loop().call_later(TTL, self.close, key)
        return self.status(key)

    def status(self, key):
        p = self.get(key)
        size = len(p.data or b"")
        state = p.state
        reason = None
        phase = "preparing_preview"
        if p.photo:
            broker = self.runtime().native.browser_previews
            try:
                with broker.lock:
                    s = broker.get(p.photo)
                    state = s.state
                    size = len(s.data) if state == "ready" else 0
                    phase = "resolving_source"
                    if s.acquisition:
                        with broker.r.db() as db:
                            receipt = db.execute("SELECT actual FROM acquisition_leases WHERE id=?", (s.acquisition["id"],)).fetchone()
                        phase = "preparing_preview" if receipt and receipt[0] > 0 else "retrieving_cloud"
                    if state == "unavailable":
                        reason = {"source_network_required":"local_source_requires_network",
                                  "cloud_admission_denied":"cloud_admission_denied",
                                  "networkpolicy":"network_policy", "budget":"source_budget",
                                  "cancelled":"cancelled", "write":"storage_unavailable"}.get(s.failure_reason,"local_source_unavailable")
            except HTTPException:
                state = "unavailable"
                reason = "local_source_unavailable"
        if state in ("network_required", "policy_deferred", "unavailable", "source_or_manifest_changed"):
            state = "unavailable"
        return {"session_id": key, "state": state, "size": size, "mime_type": "video/mp4",
                "unavailable_reason": reason, "phase": phase,
                "start_seconds": p.start, "end_seconds": p.end, "duration_seconds": p.duration}

    def chunk(self, key, offset):
        p = self.get(key)
        if offset < 0 or offset % CHUNK:
            raise ValueError("Invalid preview offset")
        if p.photo:
            broker = self.runtime().native.browser_previews
            with broker.lock:
                try:
                    s = broker.get(p.photo)
                except HTTPException as exc:
                    raise ValueError("Preview unavailable") from exc
                if s.state != "ready":
                    raise ValueError("Preview not ready")
                data = bytes(s.data[offset:offset+CHUNK])
                size = len(s.data)
        else:
            if p.state != "ready" or p.data is None:
                raise ValueError("Preview not ready")
            data, size = p.data[offset:offset+CHUNK], len(p.data)
        if not data or size > MAX_BYTES:
            raise ValueError("Invalid preview range")
        return {"offset": offset, "size": size}, data

    async def poster(self, asset, revision):
        self.authorized(asset, revision)
        if self.poster_slots.locked():
            return {"state": "capacity"}, None
        async with self.poster_slots:
            data, state = await self.runtime().presentation.get(asset, revision)
        self.authorized(asset, revision)
        if data and len(data) > POSTER_BYTES:
            from io import BytesIO
            from PIL import Image
            with Image.open(BytesIO(data)) as image:
                image.thumbnail((512, 512))
                out = BytesIO()
                image.convert("RGB").save(out, "JPEG", quality=70, optimize=True)
                data = out.getvalue()
            if len(data) > POSTER_BYTES:
                data, state = None, "unavailable"
        return {"state": state}, data

def media_result(summary, kind, data):
    """Keep media out of both model-facing text and structuredContent."""
    meta = None
    if data:
        meta = {MEDIA_META: {"kind": kind, "data": base64.b64encode(data).decode("ascii")}}
    return CallToolResult(content=[TextContent(type="text", text="Preview transport response")],
                          structuredContent=summary, _meta=meta)

def register(server, runtime):
    browser = FootageBrowser(runtime)
    app_only = {"ui": {"visibility": ["app"]}}
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @server.resource(URI, name="BlackBox footage browser", mime_type="text/html;profile=mcp-app",
                     meta={"ui": {"prefersBorder": True}})
    def footage_ui() -> str:
        return Path(__file__).with_name("footage_browser.html").read_text(encoding="utf-8")

    @server.tool(name="search_footage", meta={"ui": {"resourceUri": URI}}, annotations=read)
    async def search_footage(query: str, limit: int = 12) -> dict[str, object]:
        """Search owner-authorized video evidence; browse locally available previews."""
        return await browser.search(query, limit)

    @server.tool(name="footage_search_page", meta=app_only, annotations=read)
    async def footage_search_page(query: str, limit: int = 12) -> dict[str, object]:
        """Search owner-authorized footage from the browser."""
        return await browser.search(query, limit)

    @server.tool(name="footage_poster", meta=app_only, annotations=read)
    async def footage_poster(asset_id: str, revision: str) -> CallToolResult:
        """Load an authorized footage poster."""
        summary, data = await browser.poster(asset_id, revision)
        return media_result(summary, "image/jpeg", data)

    @server.tool(name="footage_preview_open", meta=app_only, annotations=read)
    async def footage_preview_open(asset_id: str, revision: str, start: float = 0) -> dict[str, object]:
        """Open an authorized bounded local preview."""
        return await browser.open(asset_id, revision, start)

    @server.tool(name="footage_preview_status", meta=app_only, annotations=read)
    async def footage_preview_status(session_id: str) -> dict[str, object]:
        """Read the state of an open footage preview."""
        return browser.status(session_id)

    @server.tool(name="footage_preview_chunk", meta=app_only, annotations=read)
    async def footage_preview_chunk(session_id: str, offset: int) -> CallToolResult:
        """Read a bounded chunk of an authorized preview for the player."""
        summary, data = browser.chunk(session_id, offset)
        return media_result(summary, "video/mp4", data)

    @server.tool(name="footage_preview_close", meta=app_only, annotations=read)
    async def footage_preview_close(session_id: str) -> dict[str, object]:
        """Release a footage preview."""
        browser.close(session_id)
        return {"closed": True}

    return browser
