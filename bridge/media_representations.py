"""Bounded video representations shared by the local browser and MCP surfaces.

Source authorization is checked by callers on every open/read. Only derived
previews are cached; original media is never retained.
"""
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict

CHUNK = 196608
MAX_BYTES = 8 * 1024 * 1024
PROXY_WINDOW = 20  # Shared window for Companion and MCP cache identities.
ENCODER_VERSION = "h264-proxy-v1"
# edge, fps, video target/max kbps, audio kbps, maximum output bytes
PROFILES = {
    "economy": (360, 24, 224, 252, 48, 1024 * 1024),
    "standard": (480, 24, 448, 520, 64, 2 * 1024 * 1024),
    "expanded": (960, 30, 1400, 1700, 96, MAX_BYTES),
}
DISK_RESERVE = 128 * 1024 * 1024

def representation_key(asset, revision, start, end, profile):
    if profile not in PROFILES:
        raise ValueError("Unknown representation profile")
    return (asset, revision, float(start), float(end), profile, ENCODER_VERSION)

class ProxyFailure(ValueError):
    pass

class PreviewCache:
    """Bounded anonymous files, pinned during reads and verified on acquisition."""
    def __init__(self, budget=64*1024*1024, ttl=300, clock=time.monotonic):
        self.budget, self.ttl, self.clock = budget, ttl, clock
        self.entries = OrderedDict()
        self.lock = threading.RLock()
        self.bytes = 0
        self._timer = None

    def _drop(self, key):
        entry = self.entries.pop(key)
        self.bytes -= entry["size"]
        entry["file"].close()

    def _prune(self):
        now = self.clock()
        for key, entry in list(self.entries.items()):
            if (entry["until"] <= now or entry.get("invalid")) and not entry["pins"]:
                self._drop(key)

    def _schedule_expiry(self):
        # One timer per cache. Pinned entries are collected on release.
        if self._timer is not None or not self.entries:
            return
        now = self.clock()
        deadlines = [e["until"] for e in self.entries.values() if e["until"] > now]
        if not deadlines:
            return
        self._timer = threading.Timer(max(.01, min(deadlines)-now), self._expire)
        self._timer.daemon = True
        self._timer.start()

    def _expire(self):
        with self.lock:
            self._timer = None
            self._prune()
            self._schedule_expiry()

    def acquire(self, key):
        with self.lock:
            self._prune()
            e = self.entries.get(key)
            if not e or e.get("invalid") or e["until"] <= self.clock():
                return None
            e["file"].seek(0)
            digest = hashlib.sha256(e["file"].read(e["size"])).digest()
            if digest != e["digest"]:
                e["invalid"] = True
                if not e["pins"]:
                    self._drop(key)
                return None
            e["pins"] += 1
            self.entries.move_to_end(key)
            return (e["size"], e["duration"], e["end"])

    def window(self, asset, revision, start, end, profile):
        """Find a matching window using cached duration, without opening the source."""
        with self.lock:
            self._prune()
            for key, entry in list(self.entries.items()):
                if (len(key) != 6 or key[:3] != (asset, revision, float(start))
                        or key[4:] != (profile, ENCODER_VERSION)):
                    continue
                expected = min(entry['duration'], start+PROXY_WINDOW,
                               end if end is not None else entry['duration'])
                if key[3] != expected:
                    continue
                hit = self.acquire(key)
                if hit:
                    return key, hit, entry.get('source_stamp')
        return None

    def put(self, key, data, duration, end, source_stamp=None, regeneration_ms=None):
        if not data or len(data) > MAX_BYTES or len(data) > self.budget:
            return False
        with self.lock:
            self._prune()
            if key in self.entries:
                return False
            # Plan eviction before touching entries. Keep measured expensive
            # representations per byte; equal scores use LRU.
            need = self.bytes + len(data) - self.budget
            victims = []
            if need > 0:
                candidates = [(k,e) for k,e in self.entries.items() if not e["pins"]]
                candidates.sort(key=lambda pair: pair[1].get("regeneration_ms", 1) / pair[1]["size"])
                for k,e in candidates:
                    victims.append(k)
                    need -= e["size"]
                    if need <= 0:
                        break
                if need > 0:
                    return False
            try:
                if shutil.disk_usage(tempfile.gettempdir()).free < len(data)+DISK_RESERVE:
                    return False
                f = tempfile.TemporaryFile()
                try:
                    f.write(data)
                    f.flush()
                except OSError:
                    f.close()
                    raise
            except OSError:
                return False
            for victim in victims:
                self._drop(victim)
            cost = regeneration_ms if isinstance(regeneration_ms,(int,float)) and math.isfinite(regeneration_ms) and regeneration_ms > 0 else 1
            self.entries[key] = {"file":f,"size":len(data),"duration":duration,"source_stamp":source_stamp,"regeneration_ms":cost,
                                 "end":end,"until":self.clock()+self.ttl,"pins":0,
                                 "digest":hashlib.sha256(data).digest()}
            self.bytes += len(data)
            self._schedule_expiry()
            return True

    def read_range(self, key, start, length):
        with self.lock:
            e = self.entries.get(key)
            if not e or e.get("invalid") or not e["pins"] or not 0 <= start < e["size"] or length<=0:
                raise ValueError("Cached preview expired")
            e["file"].seek(start)
            return e["file"].read(min(length,e["size"]-start)), e["size"]

    def read(self, key, offset):
        return self.read_range(key, offset, CHUNK)

    def release(self, key):
        with self.lock:
            e = self.entries.get(key)
            if e:
                e["pins"] = max(0, e["pins"]-1)
                self._prune()

    def close(self):
        with self.lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            for key in list(self.entries):
                self._drop(key)

class ProxyEncoder:
    """One encoder at a time across all surfaces; cancellation stops its process."""
    def __init__(self):
        self.slot = threading.BoundedSemaphore(1)

    def encode(self, source, profile, start, duration, cancel, timing=None):
        if profile not in PROFILES or not 0 < duration <= 30.001 or start < 0:
            raise ProxyFailure("invalid_profile")
        edge,fps,video,peak,audio,limit = PROFILES[profile]
        began=time.monotonic()
        def mark(name, start):
            if timing:timing(name,round((time.monotonic()-start)*1000,1))
        deadline = began+60
        while not self.slot.acquire(timeout=.1):
            if cancel.is_set() or time.monotonic()>=deadline:
                raise ProxyFailure("cancelled" if cancel.is_set() else "encoder_busy")
        try:
            mark('encoder_queue_ms',began)
            if cancel.is_set():
                raise ProxyFailure("cancelled")
            raw = source if isinstance(source,bytes) else None
            source_fd = source if type(source) is int else None
            if shutil.disk_usage(tempfile.gettempdir()).free < DISK_RESERVE+limit+(len(raw) if raw else 0):
                raise ProxyFailure("filesystem_reserve")
            with tempfile.TemporaryDirectory(prefix="companion-proxy-") as folder:
                root=Path(folder)
                if raw is not None:
                    staging=time.monotonic()
                    inp=root/"input.mp4";inp.write_bytes(raw);seek=[]
                    mark('temporary_staging_ms',staging)
                else:
                    inp=Path(f"/dev/fd/{source_fd}") if source_fd is not None else Path(source)
                    seek=["-ss",str(start)]
                out=root/"proxy.mp4"
                scale=f"scale=w='min({edge},iw)':h='min({edge},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"
                args=["ffmpeg","-nostdin","-v","error","-threads","1","-filter_threads","1",
                      *seek,"-protocol_whitelist","file,pipe","-i",str(inp),"-t",str(duration),
                      "-map","0:v:0","-map","0:a:0?","-sn","-dn","-vf",scale,
                      "-c:v","libx264","-threads","2","-preset","veryfast",
                      "-b:v",f"{video}k","-maxrate",f"{peak}k","-bufsize",f"{peak*2}k",
                      "-fpsmax",str(fps),"-pix_fmt","yuv420p","-c:a","aac","-b:a",f"{audio}k",
                      "-movflags","+faststart","-fs",str(limit),str(out)]
                try:
                    spawning=time.monotonic()
                    proc=subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                          pass_fds=() if source_fd is None else (source_fd,))
                    mark('ffmpeg_start_ms',spawning)
                except OSError as exc:
                    raise ProxyFailure("encoder_unavailable") from exc
                try:
                    encoding=time.monotonic()
                    # Wake on process exit instead of adding up to 50 ms to
                    # every short encode. The single encoder slot bounds waiters.
                    finished=threading.Event()
                    def reap():
                        try:proc.wait()
                        finally:finished.set()
                    waiter=threading.Thread(target=reap,daemon=True)
                    waiter.start()
                    while not finished.wait(.05):
                        if cancel.is_set() or time.monotonic()>=deadline:
                            raise ProxyFailure("cancelled" if cancel.is_set() else "encoder_timeout")
                    if cancel.is_set():
                        raise ProxyFailure("cancelled")
                    if proc.returncode:
                        raise ProxyFailure("encoder_failed")
                    mark('proxy_encoding_ms',encoding)
                finally:
                    if proc.poll() is None:
                        proc.kill();proc.wait()
                if not out.exists() or not 24 < out.stat().st_size < limit:
                    raise ProxyFailure("preview_size_limit")
                try:
                    validating=time.monotonic()
                    probe=subprocess.run(["ffprobe","-v","error","-show_streams","-show_format","-of","json",str(out)],
                        capture_output=True,check=True,timeout=10)
                    info=json.loads(probe.stdout)
                    video_stream=next(s for s in info["streams"] if s["codec_type"]=="video")
                    actual=float(info["format"]["duration"])
                    if (video_stream.get("codec_name")!="h264" or video_stream.get("pix_fmt")!="yuv420p"
                        or max(video_stream["width"],video_stream["height"])>edge
                        or actual < duration-.3):
                        raise ValueError("Invalid output")
                    mark('proxy_validation_ms',validating)
                except (OSError,ValueError,KeyError,StopIteration,subprocess.SubprocessError) as exc:
                    raise ProxyFailure("invalid_proxy") from exc
                return out.read_bytes()
        finally:
            self.slot.release()
