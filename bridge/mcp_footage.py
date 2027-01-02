"""Read-only MCP Apps surface for shared footage. No public media URLs or source paths."""
import asyncio
from collections import OrderedDict
import threading
import base64
import hashlib
from dataclasses import dataclass
import math
import secrets
import time
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from mcp.types import CallToolResult, TextContent, ToolAnnotations
try:
    from .browser_previews import OpenPreview
    from .media_representations import PreviewCache, ProxyFailure, representation_key, fragment_mime, PROFILES, PROXY_WINDOW
except ImportError:
    from browser_previews import OpenPreview
    from media_representations import PreviewCache, ProxyFailure, representation_key, PROFILES, PROXY_WINDOW

LEGACY_URI = "ui://blackbox/footage-browser.html"
RECOVERY_URI = "ui://blackbox/footage-browser-recovery-1.html"
PREVIOUS_URI = "ui://blackbox/footage-browser-proxy-2.html"
QOE_URI = "ui://blackbox/footage-browser-qoe-1.html"
PLAYBACK_URI = "ui://blackbox/footage-browser-playback-1.html"
URI = "ui://blackbox/footage-browser-windows-1.html"
CACHE_URI = "ui://blackbox/footage-browser-cache-3.html"
CHUNK = 196608  # 256 KiB encoded; divisible by three
MAX_BYTES = 8 * 1024 * 1024
MAX_SESSIONS = 2
PREVIEW_BUDGET = MAX_SESSIONS * MAX_BYTES
POSTER_BYTES = 256 * 1024
MEDIA_META = "blackbox/media"
WINDOW = PROXY_WINDOW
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
    cache_key: tuple | None = None
    created: float = 0
    marks: dict | None = None
    profile: str | None = None
    failure_reason: str = ""
    qoe_id: str | None = None
    qoe_reported: bool = False
    fragmented: bool = False

class FootageBrowser:
    def __init__(self, runtime):
        self.runtime = runtime
        self.sessions = {}
        self.encoders = asyncio.Semaphore(1)
        self.poster_slots = asyncio.Semaphore(2)
        self.search_slots = asyncio.Semaphore(2)
        self.availability_slots = asyncio.Semaphore(2)
        self.opening = 0
        self.file_flights = {}
        self.observations = OrderedDict()
        self.traces = OrderedDict()
        self.poster_cache = OrderedDict()
        self.poster_bytes = 0

    @property
    def cache(self):
        return self.runtime().native.browser_previews.cache

    @staticmethod
    def preview_key(asset, revision, start, end=None, profile=None):
        if profile:return representation_key(asset,revision,start,end,profile)
        return (asset, revision, float(start), WINDOW, "h264-720p-v1")

    def observe(self, asset, revision, state):
        self.runtime().native.browser_previews.observe(asset,revision,state)
        key = (asset, revision)
        self.observations[key] = (state, time.time())
        self.observations.move_to_end(key)
        while len(self.observations) > 2048:
            self.observations.popitem(last=False)

    def availability(self, asset, revision, start):
        return self.runtime().native.browser_previews.availability(asset,revision,start)

    async def check_availability(self, asset, revision, check_local=False, start=0):
        if not math.isfinite(start) or start<0:raise ValueError("Invalid preview start")
        item = self.authorized(asset, revision)
        state = None
        if check_local:
            r = self.runtime()
            if item["source"] == "apple_photos":
                state = r.native.browser_previews.probe(asset, revision)
            else:
                try:
                    def inspect_file():
                        path = r.path(item["source"], item["locator"])
                        if not path.is_file():return False
                        if item["source"] == "productions":
                            # Locality is a filesystem observation. The source
                            # digest is validated when opening a new representation.
                            return True
                        current, _ = r.revision(path)
                        return current == revision
                    if self.availability_slots.locked():
                        state = "capacity"
                    else:
                        async with self.availability_slots:
                            state = "local" if await asyncio.to_thread(inspect_file) else "unknown"
                except FileNotFoundError:
                    state = "unavailable"
                except (ValueError, OSError):
                    state = "unknown"
            if state in ("local","cloud","unknown","unavailable"):
                prior = self.observations.get((asset,revision))
                if not prior or prior[0]!=state or time.time()-prior[1]>=300:
                    self.observe(asset, revision, state)
        return {"state":state,"availability":self.availability(asset, revision, start)}

    def trace(self, p, event, **values):
        if p.marks is None:
            p.marks = {}
        if event not in p.marks:
            p.marks[event] = round((time.monotonic()-p.created)*1000, 1)
        p.marks.update(values)

    def metrics(self, key, event, elapsed_ms, byte_count, chunk_count, chunk_latencies_ms=None, assembly_ms=0):
        trace = self.traces.get(key)
        if not trace or time.monotonic()-trace["created"] > 600:
            raise ValueError("Trace expired")
        self.authorized(trace["asset"], trace["revision"])
        if event not in ("transfer","metadata","canplay","first_frame","ended","replay"):
            raise ValueError("Invalid event")
        if not (0 <= elapsed_ms <= 600000 and 0 <= byte_count <= MAX_BYTES and 0 <= chunk_count <= 43):
            raise ValueError("Invalid metrics")
        latencies = chunk_latencies_ms or []
        if (len(latencies)>43 or any(not math.isfinite(x) or not 0<=x<=90000 for x in latencies)
                or not math.isfinite(assembly_ms) or not 0<=assembly_ms<=90000):
            raise ValueError("Invalid timing metrics")
        trace["client"][event] = {"elapsed_ms":elapsed_ms,"bytes":byte_count,"chunks":chunk_count,
                                   "chunk_latencies_ms":latencies,"assembly_ms":assembly_ms}
        return {"recorded":True,"server":trace["server"],"client":trace["client"]}

    def record_trace(self, key, p):
        if key in self.traces:
            self.traces[key]["server"].update(p.marks or {})
            return
        self.traces[key] = {"asset":p.asset,"revision":p.revision,"created":p.created,
                            "server":dict(p.marks or {}),"client":{}}
        while len(self.traces)>128:
            self.traces.popitem(last=False)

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
        # Preserve semantic rank and use observed words to resolve nearby ranks.
        import re
        terms = set(re.findall(r"\w+", query.casefold())) - {
            "the", "a", "an", "of", "in", "and", "video", "videos", "footage", "find", "show"}
        candidates = []
        for rank, hit in enumerate(reply.get("matches", [])):
            aid, rev = hit["asset_id"], hit["revision"]
            try:
                asset = self.authorized(aid, rev)
            except (ValueError, KeyError):
                continue
            obs = hit.get("observation") or {}
            start, end = obs.get("start_seconds", 0), obs.get("end_seconds", 0)
            if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in (start, end)):
                continue
            words = set(re.findall(r"\w+", str(obs.get("value", "")).casefold()))
            overlap = len(terms & words)/len(terms) if terms else 0
            score = (1+0.12*overlap)/(61+rank)
            result = {"asset_id":aid,"revision":rev,"filename":asset["filename"],
                      "description":str(obs.get("value", ""))[:600],
                      "start_seconds":max(0,start),"end_seconds":max(start,end),
                      "duration_seconds":hit.get("duration"),"geometry":hit.get("geometry") or {},
                      "availability":self.availability(aid,rev,max(0,start))}
            candidates.append((score, rank, result))
        results, seen = [], set()
        for _, _, result in sorted(candidates, key=lambda row:(-row[0],row[1])):
            if result["asset_id"] in seen:
                continue
            seen.add(result["asset_id"])
            result["rank"] = len(results)+1
            results.append(result)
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
        if p.cache_key:
            self.cache.release(p.cache_key)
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

    async def encode_profile(self,p,path):
        r=self.runtime()
        key=self.preview_key(p.asset,p.revision,p.start,p.end,p.profile)
        flight=self.file_flights.get(key)
        if flight is None:
            cancel=threading.Event()
            task=asyncio.create_task(asyncio.to_thread(r.native.browser_previews.encoder.encode,
                path,p.profile,p.start,p.end-p.start,cancel))
            flight=[task,cancel,0];self.file_flights[key]=flight
        flight[2]+=1
        try:
            data=await asyncio.shield(flight[0])
            self.authorized(p.asset,p.revision)
            current,_=await asyncio.to_thread(r.resolve,p.asset)
            if current["revision"]!=p.revision:raise ValueError("Source changed")
            p.data=data;p.state="ready"
        except asyncio.CancelledError:
            raise
        except ProxyFailure as exc:
            p.state="unavailable";p.failure_reason=str(exc)
        except (ValueError,OSError,TimeoutError):
            p.state="unavailable";p.failure_reason="encoder_failed"
        finally:
            flight[2]-=1
            if not flight[2]:
                flight[1].set()
                if self.file_flights.get(key) is flight:self.file_flights.pop(key,None)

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

    async def open(self, asset, revision, start=0, profile=None, qoe_id=None, cache_only=False):
        self.prune()
        if ((len(self.sessions) + self.opening + 1) * MAX_BYTES > PREVIEW_BUDGET):
            raise ValueError("Preview capacity reached; close another preview")
        self.opening += 1
        try:
            return await self._open(asset, revision, start, profile, qoe_id, cache_only)
        finally:
            self.opening -= 1

    async def open_window(self, asset, revision, position, background=False):
        """Open a five-second fragment from durable bytes only; never acquire Photos."""
        self.prune()
        if not math.isfinite(position) or position < 0:
            raise ValueError("Invalid window position")
        if (len(self.sessions) + self.opening + 1) * MAX_BYTES > PREVIEW_BUDGET:
            raise ValueError("Preview capacity reached")
        self.opening += 1
        try:
            self.authorized(asset, revision)
            broker = self.runtime().native.browser_previews
            durable = await asyncio.to_thread(broker.durable.lookup, asset, revision) if broker.durable else None
            if not durable:
                raise ValueError("Durable representation unavailable")
            duration = float(durable[1]["source_duration"])
            start = math.floor(position / 5) * 5.0
            if not 0 <= start < duration:
                raise ValueError("Invalid window position")
            end = min(start + 5, duration)
            try:
                view = await asyncio.to_thread(broker.open,
                    OpenPreview(asset_id=asset, revision=revision, start=start, end=end, profile="standard"),
                    interactive=True, max_bytes=MAX_BYTES, durable_window=True, background=background)
            except HTTPException as exc:
                raise ValueError("Durable window unavailable") from exc
            try:
                self.authorized(asset, revision)
            except ValueError:
                broker.remove(view["session_id"])
                raise
            key = secrets.token_urlsafe(32)
            p = Preview(asset, revision, start, end, time.monotonic()+TTL, duration,
                        photo=view["session_id"], created=time.monotonic(), profile="standard", fragmented=True)
            self.sessions[key] = p
            asyncio.get_running_loop().call_later(TTL, self.close, key)
            return self.status(key)
        finally:
            self.opening -= 1

    async def _open(self, asset, revision, start, profile=None, qoe_id=None, cache_only=False):
        began=time.monotonic()
        item=self.authorized(asset,revision)
        authorization_ms=round((time.monotonic()-began)*1000,1)
        if not math.isfinite(start) or start<0 or (profile is not None and profile not in PROFILES):
            raise ValueError("Invalid preview request")
        r=self.runtime();key=secrets.token_urlsafe(32);path=None
        t=time.monotonic()
        cached=r.native.browser_previews.cached_window(item,revision,start,None,profile)
        cache_lookup_ms=round((time.monotonic()-t)*1000,1)
        if cached:
            ck,hit=cached;_,duration,end=hit
            p=Preview(asset,revision,start,end,time.monotonic()+TTL,duration,
                      state='ready',cache_key=ck,created=t,
                      marks={'authorization_ms':authorization_ms,'cache_lookup_ms':cache_lookup_ms},profile=profile)
            self.trace(p,'cache_hit_ms',preview_bytes=hit[0])
            p.qoe_id=qoe_id;self.sessions[key]=p;self.record_trace(key,p)
            asyncio.get_running_loop().call_later(TTL,self.close,key)
            return self.status(key)
        if cache_only:
            # A short complete durable file is already MCP compatible. This path
            # must not invoke an encoder, PhotoKit, or source admission.
            if item['source']!='apple_photos' or profile!='standard' or start!=0:
                raise ValueError("Preview is not cached")
            store=r.native.browser_previews.durable
            durable=store.lookup(asset,revision) if store else None
            if (not durable or durable[1]['source_duration']>PROXY_WINDOW
                    or durable[1]['size']>MAX_BYTES):
                raise ValueError("Preview is not cached")
            try:
                view=await asyncio.to_thread(r.native.browser_previews.open,
                    OpenPreview(asset_id=asset,revision=revision,start=0.,profile=profile,cache_only=True),
                    interactive=True,max_bytes=MAX_BYTES)
            except HTTPException as exc:
                raise ValueError("Preview is not cached") from exc
            if not view.get('durable_full'):
                r.native.browser_previews.remove(view['session_id'])
                raise ValueError("Preview is not cached")
            try:self.authorized(asset,revision)
            except ValueError:
                r.native.browser_previews.remove(view['session_id']);raise
            p=Preview(asset,revision,0.,view['end'],time.monotonic()+TTL,view['source_duration'],
                      photo=view['session_id'],state='ready',created=t,
                      marks={'authorization_ms':authorization_ms,'cache_lookup_ms':cache_lookup_ms,
                             'source_acquisition_avoided_ms':0},profile=profile)
            p.qoe_id=qoe_id;self.sessions[key]=p;self.record_trace(key,p)
            asyncio.get_running_loop().call_later(TTL,self.close,key)
            return self.status(key)
        # The shared broker owns file validation, duration probing and generation.
        # Resolving here as well hashes production originals twice on a cold open.
        if item['source']!='apple_photos' and profile:
            try:
                view=await asyncio.to_thread(r.native.browser_previews.open_file,
                    OpenPreview(asset_id=asset,revision=revision,start=float(start),profile=profile),
                    interactive=True)
            except HTTPException as exc:
                raise ValueError('Source unavailable or preview capacity reached') from exc
            try:self.authorized(asset,revision)
            except ValueError:
                r.native.browser_previews.remove(view['session_id']);raise
            p=Preview(asset,revision,start,view['end'],time.monotonic()+TTL,view['source_duration'],
                      photo=view['session_id'],created=t,
                      marks={'authorization_ms':authorization_ms,'cache_lookup_ms':cache_lookup_ms},profile=profile)
            self.trace(p,'opened_ms',source_open_ms=round((time.monotonic()-t)*1000,1))
            p.qoe_id=qoe_id;self.sessions[key]=p;self.record_trace(key,p)
            asyncio.get_running_loop().call_later(TTL,self.close,key)
            return self.status(key)
        if item["source"]=="apple_photos":
            source=r.native.browser_previews.source(asset,revision,online=False)
            if not source:raise ValueError("Source unavailable")
            duration=source[2]
        else:
            current,path=await asyncio.to_thread(r.resolve,asset)
            if current["revision"]!=revision:raise ValueError("Source changed")
            import json
            async with self.encoders:
                probe=await r.pipe(["ffprobe","-v","error","-protocol_whitelist","file,pipe",
                    "-show_entries","format=duration","-of","json",str(path)],4096,timeout=10)
            duration=float(json.loads(probe)["format"]["duration"])
        if not isinstance(duration,(int,float)) or not math.isfinite(duration) or not 0<=start<duration:
            raise ValueError("Invalid preview interval")
        self.authorized(asset,revision)
        end=min(duration,start+WINDOW)
        cache_key=self.preview_key(asset,revision,start,end,profile)
        cached=self.cache.acquire(cache_key)
        p=Preview(asset,revision,start,end,time.monotonic()+TTL,duration,
                  created=time.monotonic(),marks={'authorization_ms':authorization_ms,
                  'cache_lookup_ms':cache_lookup_ms},profile=profile)
        if cached:
            p.state="ready";p.cache_key=cache_key
            self.trace(p,"cache_hit_ms",preview_bytes=cached[0])
        else:
            self.trace(p,"opened_ms")
            if item["source"]=="apple_photos":
                try:
                    view=r.native.browser_previews.open(OpenPreview(asset_id=asset,revision=revision,
                        start=float(start),end=float(end),profile=profile),local_only=True,
                        max_bytes=24*1024*1024 if profile else MAX_BYTES)
                except HTTPException as exc:
                    raise ValueError("Source unavailable or preview capacity reached") from exc
                p.photo=view["session_id"]
            else:
                p.task=asyncio.create_task(self.encode(p))
        p.qoe_id=qoe_id;self.sessions[key] = p
        self.record_trace(key, p)
        asyncio.get_running_loop().call_later(TTL, self.close, key)
        return self.status(key)

    def status(self, key):
        p = self.get(key)
        size, state, reason, phase = len(p.data or b""), p.state, p.failure_reason or None, "preparing_preview"
        admission = None
        cached = bool(p.cache_key)
        durable = False
        if p.cache_key:
            with self.cache.lock:
                size = self.cache.entries[p.cache_key]["size"]
        elif p.photo:
            broker = self.runtime().native.browser_previews
            try:
                with broker.lock:
                    s = broker.get(p.photo)
                    if p.marks is None:p.marks={}
                    p.marks.update({**s.phase_times,**s.timings_ms})
                    state = s.state
                    size = broker.size(s) if state == "ready" else 0
                    phase = getattr(s, "phase", "resolving_source")
                    for stage, ms in getattr(s, "phase_times", {}).items():
                        p.marks["native_"+stage+"_ms"] = ms
                    source_bytes = getattr(s, "source_bytes", 0)
                    if source_bytes:p.marks['source_acquired_bytes']=source_bytes
                    preview_size = getattr(s, "preview_size", 0)
                    if s.acquisition and phase == "resolving_source":
                        phase = "retrieving_cloud"
                    if phase == "retrieving_cloud" and s.acquisition:
                        prior = self.observations.get((p.asset, p.revision))
                        if not prior or prior[0] != "cloud" or time.time()-prior[1] > 300:
                            self.observe(p.asset, p.revision, "cloud")
                    elif phase == "preparing_preview" and not s.acquisition and not s.from_cached_source and s.state!='waiting_indexed' and not s.cache_key:
                        self.observe(p.asset, p.revision, "local")
                    self.trace(p, phase)
                    if state == "ready":
                        durable = bool(s.full_durable and s.durable_path)
                        if durable:
                            cached=True;p.state="ready"
                        elif not s.cache_key:self.observe(p.asset, p.revision, "cloud" if s.acquisition else "local")
                        self.trace(p, "preview_ready_ms", preview_bytes=size)
                        if durable or s.cache_key:
                            cached=True;p.state="ready"
                        else:
                            cache_key=self.preview_key(p.asset,p.revision,p.start,p.end,p.profile)
                            if self.cache.put(cache_key,bytes(s.data),p.duration,p.end) and self.cache.acquire(cache_key):
                                p.cache_key=cache_key;broker.remove(p.photo);p.photo=None;p.state="ready";cached=True
                        self.record_trace(key, p)
                    if state == "unavailable":
                        admission = s.admission
                        reason = {"source_network_required":"local_source_requires_network",
                                  "source_locality_unverified":"source_locality_unverified",
                                  "unavailable":"local_source_unavailable",
                                  "export":"native_export_failed",
                                  "cloud_admission_denied":"cloud_admission_denied",
                                  "policy_paused":"policy_paused", "concurrency_limit":"concurrency_limit",
                                  "hourly_limit":"hourly_limit", "temporary_budget":"temporary_budget",
                                  "daily_budget":"daily_budget", "source_or_scope_denied":"source_or_scope_denied",
                                  "networkpolicy":"network_policy", "budget":"source_budget",
                                  "source_size_limit":"source_size_limit","filesystem_reserve":"filesystem_reserve",
                                  "preview_size_limit":"preview_size_limit","encoder_failed":"encoder_failed",
                                  "encoder_timeout":"encoder_timeout","cache_capacity":"cache_capacity",
                                  "encoder_busy":"encoder_busy","encoder_unavailable":"encoder_unavailable","invalid_proxy":"invalid_proxy",
                                  "cancelled":"cancelled", "write":"storage_unavailable"}.get(s.failure_reason,"local_source_unavailable")
            except HTTPException:
                state, reason = "unavailable", "local_source_unavailable"
        elif state == "ready" and p.data is not None:
            self.observe(p.asset, p.revision, "local")
            self.trace(p, "preview_ready_ms", preview_bytes=size)
            cache_key = self.preview_key(p.asset, p.revision, p.start,p.end,p.profile)
            if self.cache.put(cache_key, p.data, p.duration, p.end) and self.cache.acquire(cache_key):
                p.cache_key, p.data = cache_key, None;cached=True
            self.record_trace(key, p)
        if state in ("network_required", "policy_deferred", "unavailable", "source_or_manifest_changed"):
            state = "unavailable"
        if key in self.traces:
            self.traces[key]["server"].update(p.marks or {})
        if p.qoe_id and not p.qoe_reported and state in ('ready','unavailable'):
            p.qoe_reported=True
            store=getattr(self.runtime(),'qoe',None)
            if store:
                try:from .qoe_routes import server_stages
                except ImportError:from qoe_routes import server_stages
                try:
                    source=self.availability(p.asset,p.revision,p.start)['source']
                    server_stages(store,p.qoe_id,p.asset,p.marks or {},p.profile or 'standard',
                                  'server' if 'cache_hit_ms' in (p.marks or {}) else 'miss',source)
                except Exception:pass
        mime = "video/mp4"
        if p.fragmented and state == "ready":
            try:
                broker = self.runtime().native.browser_previews
                sample, _ = broker.read(broker.get(p.photo), 0, min(size, 65536))
                mime = fragment_mime(sample)
            except (ValueError, HTTPException, OSError):
                state, reason = "unavailable", "invalid_fragment"
        return {"session_id": key, "state": state, "size": size, "mime_type": mime,
                "fragmented": p.fragmented,
                "source_bytes": locals().get("source_bytes", 0), "preview_size": locals().get("preview_size", 0),
                "cache_state": "durable" if durable else "server_cached" if cached or p.cache_key else "uncached",
                "unavailable_reason": reason, "unavailable_details": admission, "phase": phase, "start_seconds": p.start,
                "end_seconds": p.end, "duration_seconds": p.duration}

    def chunk(self, key, offset):
        p = self.get(key)
        if offset < 0 or offset % CHUNK:
            raise ValueError("Invalid preview offset")
        if p.cache_key:
            data, size = self.cache.read(p.cache_key, offset)
        elif p.photo:
            broker = self.runtime().native.browser_previews
            with broker.lock:
                try:
                    s = broker.get(p.photo)
                except HTTPException as exc:
                    raise ValueError("Preview unavailable") from exc
                if s.state != "ready":
                    raise ValueError("Preview not ready")
                data, size = broker.read(s,offset,CHUNK)
        else:
            if p.state != "ready" or p.data is None:
                raise ValueError("Preview not ready")
            data, size = p.data[offset:offset+CHUNK], len(p.data)
        if not data or size > MAX_BYTES:
            raise ValueError("Invalid preview range")
        self.trace(p, "first_chunk_ms", preview_bytes=size)
        if key in self.traces:
            self.traces[key]["server"].update(p.marks or {})
        return {"offset": offset, "size": size}, data

    async def poster(self, asset, revision):
        self.authorized(asset, revision)
        key = (asset, revision)
        cached = self.poster_cache.get(key)
        if cached and time.monotonic()-cached[0] < 900:
            self.poster_cache.move_to_end(key)
            return {"state":"ready"}, cached[1]
        if cached:
            self.poster_bytes -= len(self.poster_cache.pop(key)[1])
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
        if data:
            old = self.poster_cache.pop(key, None)
            if old:
                self.poster_bytes -= len(old[1])
            self.poster_cache[key] = (time.monotonic(), data)
            self.poster_bytes += len(data)
            while self.poster_bytes > 12*1024*1024 or len(self.poster_cache)>256:
                _, old = self.poster_cache.popitem(last=False)
                self.poster_bytes -= len(old[1])
        return {"state": state}, data

def media_result(summary, kind, data):
    """Keep media out of both model-facing text and structuredContent."""
    meta = None
    if data:
        meta = {MEDIA_META: {"kind": kind, "data": base64.b64encode(data).decode("ascii")}}
    return CallToolResult(content=[TextContent(type="text", text="Preview transport response")],
                          structuredContent=summary, _meta=meta)

def render_footage_widget():
    """Identify the exact template before replacing its revision marker."""
    template=Path(__file__).with_name("footage_browser.html").read_text(encoding="utf-8")
    revision=hashlib.sha256(template.encode("utf-8")).hexdigest()[:12]
    return template.replace("__BLACKBOX_WIDGET_REVISION__",revision)


def register(server, runtime):
    browser = FootageBrowser(runtime)
    app_only = {"ui": {"visibility": ["app"]}}
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @server.resource(URI, name="BlackBox footage browser", mime_type="text/html;profile=mcp-app",
                     meta={"ui": {"prefersBorder": True}})
    def footage_ui() -> str:
        return render_footage_widget()

    @server.resource(PLAYBACK_URI, name="BlackBox footage browser compatibility", mime_type="text/html;profile=mcp-app",
                     meta={"ui":{"prefersBorder":True}})
    def playback_footage_ui() -> str:
        return footage_ui()

    @server.resource(QOE_URI, name="BlackBox footage browser compatibility", mime_type="text/html;profile=mcp-app",
                     meta={"ui":{"prefersBorder":True}})
    def qoe_footage_ui() -> str:
        return footage_ui()

    @server.resource(CACHE_URI, name="BlackBox footage browser compatibility", mime_type="text/html;profile=mcp-app",
                     meta={"ui":{"prefersBorder":True}})
    def cache_footage_ui() -> str:
        return footage_ui()

    @server.resource(RECOVERY_URI, name="BlackBox footage browser recovery", mime_type="text/html;profile=mcp-app",
                     meta={"ui": {"prefersBorder": True}})
    def recovery_footage_ui() -> str:
        return footage_ui()

    @server.resource(PREVIOUS_URI, name="BlackBox footage browser previous", mime_type="text/html;profile=mcp-app",
                     meta={"ui": {"prefersBorder": True}})
    def previous_footage_ui() -> str:
        return footage_ui()

    # Keep old descriptors usable while clients refresh their cached tool metadata.
    @server.resource(LEGACY_URI, name="BlackBox footage browser compatibility", mime_type="text/html;profile=mcp-app",
                     meta={"ui": {"prefersBorder": True}})
    def legacy_footage_ui() -> str:
        return footage_ui()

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

    @server.tool(name="footage_availability", meta=app_only, annotations=read)
    async def footage_availability(asset_id: str, revision: str, check_local: bool = False, start: float = 0) -> dict[str, object]:
        """Recheck access or request a network-disabled local representation check."""
        return await browser.check_availability(asset_id, revision, check_local, start)

    @server.tool(name="footage_preparation_status", meta=app_only, annotations=read)
    async def footage_preparation_status(asset_id: str, revision: str) -> dict[str, object]:
        """Read persistent preparation status without acquiring source media."""
        browser.authorized(asset_id, revision)
        service = getattr(browser.runtime().native, 'playback_preparation', None)
        if not service:raise ValueError('Preparation service unavailable')
        return service.status(asset_id, revision)

    @server.tool(name="footage_prepare", meta=app_only,
                 annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
                 )
    async def footage_prepare(asset_id: str, revision: str, check_local: bool = False) -> dict[str, object]:
        """Save explicit playback intent; existing acquisition policy remains authoritative."""
        browser.authorized(asset_id, revision)
        service = getattr(browser.runtime().native, 'playback_preparation', None)
        if not service:raise ValueError('Preparation service unavailable')
        try:
            from .playback_preparation import PreparationRequest
        except ImportError:
            from playback_preparation import PreparationRequest
        return service.request(PreparationRequest(asset_id=asset_id, revision=revision, check_local=check_local))

    @server.tool(name="footage_preview_open", meta=app_only, annotations=read)
    async def footage_preview_open(asset_id: str, revision: str, start: float = 0,
                                   profile: Literal["economy","standard","expanded"] = "standard",
                                   qoe_session_id: str | None = None, cache_only: bool = False) -> dict[str, object]:
        """Open an authorized bounded video representation."""
        if qoe_session_id is not None and (len(qoe_session_id)!=32 or any(c not in '0123456789abcdef' for c in qoe_session_id)):
            raise ValueError('Invalid QoE session')
        return await browser.open(asset_id, revision, start, profile, qoe_session_id, cache_only)

    @server.tool(name="footage_window_open", meta=app_only, annotations=read)
    async def footage_window_open(asset_id: str, revision: str, position: float = 0,
                                  background: bool = False) -> dict[str, object]:
        """Open an independently decodable window from an authorized durable representation."""
        return await browser.open_window(asset_id, revision, position, background)

    @server.tool(name="footage_preview_status", meta=app_only, annotations=read)
    async def footage_preview_status(session_id: str) -> dict[str, object]:
        """Read the state of an open footage preview."""
        return browser.status(session_id)

    @server.tool(name="footage_preview_chunk", meta=app_only, annotations=read)
    async def footage_preview_chunk(session_id: str, offset: int) -> CallToolResult:
        """Read a bounded chunk of an authorized preview for the player."""
        summary, data = browser.chunk(session_id, offset)
        return media_result(summary, "video/mp4", data)

    @server.tool(name="footage_preview_metrics", meta=app_only, annotations=read)
    async def footage_preview_metrics(session_id: str, event: str, elapsed_ms: float,
                                      byte_count: int = 0, chunk_count: int = 0,
                                      chunk_latencies_ms: list[float] | None = None, assembly_ms: float = 0) -> dict[str, object]:
        """Record bounded player timing evidence for an authorized preview."""
        return browser.metrics(session_id, event, elapsed_ms, byte_count, chunk_count, chunk_latencies_ms, assembly_ms)

    @server.tool(name="footage_qoe", meta=app_only, annotations=read)
    async def footage_qoe(asset_id: str, revision: str, events: list[dict]) -> dict[str, object]:
        """Submit bounded, best effort playback diagnostics for authorized footage."""
        browser.authorized(asset_id,revision)
        try:
            from .qoe import Event
        except ImportError:from qoe import Event
        if len(events)>64:raise ValueError('Too many events')
        parsed=[Event.model_validate(e) for e in events]
        if any(e.asset_id!=asset_id or e.platform!='mcp' or e.clock_domain!='client' for e in parsed):
            raise ValueError('Invalid playback evidence')
        store=getattr(browser.runtime(),'qoe',None)
        return {'accepted':bool(store and store.submit(parsed))}

    @server.tool(name="footage_preview_close", meta=app_only, annotations=read)
    async def footage_preview_close(session_id: str) -> dict[str, object]:
        """Release a footage preview."""
        browser.close(session_id)
        return {"closed": True}

    return browser
