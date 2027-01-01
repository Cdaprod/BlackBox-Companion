"""Bounded video representations shared by the local browser and MCP surfaces.

Source authorization is checked by callers on every open/read. Only derived
previews are cached; original media is never retained.
"""
import hashlib
import json
import math
import os
import re
import stat
import struct
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
try:
    from .scratch_space import scratch_directory
except ImportError:
    from scratch_space import scratch_directory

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
MAX_CACHE_ENTRIES = 128
CACHE_HEADER_RESERVE = 4100

def representation_key(asset, revision, start, end, profile):
    if profile not in PROFILES:
        raise ValueError("Unknown representation profile")
    return (asset, revision, float(start), float(end), profile, ENCODER_VERSION)

FRAGMENT_VERSION = "h264-proxy-fmp4-v1"


def fragment_key(asset, revision, start, end, profile="standard"):
    return (*representation_key(asset, revision, start, end, profile)[:-1], FRAGMENT_VERSION)


def fragment_mime(data):
    """Read the AVC configuration emitted by our encoder, not a guessed codec."""
    if b"moof" not in data or b"moov" not in data:
        raise ValueError("invalid_fragment")
    i = data.find(b"avcC")
    if i < 0 or len(data) < i+8 or data[i+4] != 1:
        raise ValueError("invalid_fragment")
    codec = "avc1." + data[i+5:i+8].hex()
    audio = ",mp4a.40.2" if b"mp4a" in data else ""
    return 'video/mp4; codecs="' + codec + audio + '"'


class ProxyFailure(ValueError):
    pass

class PreviewCache:
    """Bounded anonymous files, pinned during reads and verified on acquisition."""
    def __init__(self, budget=64*1024*1024, ttl=300, clock=time.monotonic, directory=None):
        self.budget, self.ttl, self.clock = budget, ttl, clock
        self.entries = OrderedDict()
        self.lock = threading.RLock()
        self.bytes = 0
        self._timer = None
        self.directory = None
        if directory is not None:
            try:
                directory=Path(directory)
                directory.mkdir(mode=0o700,parents=True,exist_ok=True)
                info=directory.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
                    raise OSError("Preview directory must be private")
                self.directory=directory
                self._restore()
            except OSError:
                # Playback remains available with the bounded temporary cache.
                self.directory=None

    @staticmethod
    def _name(key):
        return hashlib.sha256(json.dumps(key,separators=(',',':')).encode()).hexdigest()+".proxy"

    def _restore(self):
        # One self-contained file per representation; incomplete publications
        # never have a .proxy name. Only our private files are eligible.
        paths=sorted(self.directory.glob("*.proxy"),key=lambda p:p.name)
        for path in paths:
            if not re.fullmatch(r"[0-9a-f]{64}\.proxy",path.name):continue
            f=None
            try:
                fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
                f=os.fdopen(fd,"rb")
                info=os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
                    f.close();continue
                header=f.read(4)
                if len(header)!=4:raise ValueError()
                length=struct.unpack(">I",header)[0]
                if not 0<length<=4096:raise ValueError()
                meta=json.loads(f.read(length))
                key=tuple(meta["key"]); offset=4+length; size=info.st_size-offset
                if (len(key)!=6 or not isinstance(key[0],str) or not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{64})",key[0])
                    or key[4] not in PROFILES or key[5]!=ENCODER_VERSION or self._name(key)!=path.name
                    or not 24<size<=min(MAX_BYTES,self.budget) or not math.isfinite(meta["expires"])
                    or meta["expires"]<=time.time() or not math.isfinite(meta["duration"])
                    or not 0<=key[2]<key[3]<=meta["duration"]+0.001):
                    raise ValueError()
                cost=meta.get("regeneration_ms",1)
                if (type(cost) not in (int,float) or not math.isfinite(cost) or cost<=0
                    or meta.get("source_availability","unknown") not in ("local","cloud","unknown","acquired","unavailable")):
                    raise ValueError()
                digest=bytes.fromhex(meta["digest"])
                if hashlib.sha256(f.read(size)).digest()!=digest:raise ValueError()
                self.entries[key]={"file":f,"offset":offset,"path":path,"size":size,
                    "duration":meta["duration"],"end":key[3],"source_stamp":meta.get("source_stamp"),
                    "regeneration_ms":meta.get("regeneration_ms",1),"digest":digest,
                    "weight":size+CACHE_HEADER_RESERVE,"hits":0,"last_used":self.clock(),
                    "source_availability":meta.get("source_availability","unknown"),
                    "until":self.clock()+min(self.ttl,meta["expires"]-time.time()),"pins":0}
                self.bytes+=size+CACHE_HEADER_RESERVE
                while self.bytes>self.budget or len(self.entries)>MAX_CACHE_ENTRIES:
                    victim=min(self.entries,key=lambda k:self.entries[k]["until"])
                    self._drop(victim)
            except (OSError,ValueError,KeyError,TypeError,OverflowError):
                if f:f.close()
                # Never follow links or delete files owned by another user.
                try:
                    info=path.lstat()
                    if stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid():path.unlink()
                except OSError:pass
        self._schedule_expiry()

    def _persist(self,key,data,duration,end,source_stamp,cost,source_availability):
        meta={"key":key,"duration":duration,"source_stamp":source_stamp,"regeneration_ms":cost,
              "digest":hashlib.sha256(data).hexdigest(),"expires":time.time()+self.ttl,
              "source_availability":source_availability}
        header=json.dumps(meta,separators=(',',':')).encode()
        if len(header)>4096:raise ValueError("Invalid preview metadata")
        path=self.directory/self._name(key)
        tmp=None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory,prefix=".writing-",delete=False) as f:
                tmp=Path(f.name)
                f.write(struct.pack(">I",len(header)));f.write(header);f.write(data);f.flush()
            os.replace(tmp,path)
            return path.open("rb"),4+len(header),path
        finally:
            if tmp is not None:
                try:tmp.unlink(missing_ok=True)
                except OSError:pass

    def _drop(self, key):
        entry = self.entries.pop(key)
        self.bytes -= entry.get("weight",entry["size"])
        entry["file"].close()
        if entry.get("path"):
            try:entry["path"].unlink(missing_ok=True)
            except OSError:pass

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
            e["file"].seek(e.get("offset",0))
            digest = hashlib.sha256(e["file"].read(e["size"])).digest()
            if digest != e["digest"]:
                e["invalid"] = True
                if not e["pins"]:
                    self._drop(key)
                return None
            e["pins"] += 1
            e["hits"]=min(100000,e.get("hits",0)+1)
            e["last_used"]=self.clock()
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

    def put(self, key, data, duration, end, source_stamp=None, regeneration_ms=None, source_availability="unknown"):
        if source_availability not in ("local","cloud","unknown","acquired","unavailable"):
            raise ValueError("Invalid source availability")
        if not data:return False
        weight=len(data)+(CACHE_HEADER_RESERVE if self.directory else 0)
        if not data or len(data) > MAX_BYTES or weight > self.budget:
            return False
        with self.lock:
            self._prune()
            if key in self.entries:
                return False
            # Plan eviction before touching entries. Keep measured expensive
            # representations per byte; equal scores use LRU.
            need = self.bytes + weight - self.budget
            victims = []
            if need > 0 or len(self.entries)>=MAX_CACHE_ENTRIES:
                candidates = [(k,e) for k,e in self.entries.items() if not e["pins"]]
                now=self.clock()
                def retention(pair):
                    e=pair[1]
                    age=max(0,now-e.get("last_used",now))
                    recency=1/(1+age/max(1,self.ttl/4))
                    frequency=1+math.log1p(e.get("hits",0))
                    # Preserve representations whose sources are costly to reacquire.
                    source_cost=2 if e.get("source_availability") in ("cloud","acquired") else 1
                    return e.get("regeneration_ms",1)*source_cost*frequency*recency/e["size"]
                candidates.sort(key=retention)
                for k,e in candidates:
                    victims.append(k)
                    need -= e.get("weight",e["size"])
                    if need <= 0 and len(self.entries)-len(victims)<MAX_CACHE_ENTRIES:
                        break
                if need > 0 or len(self.entries)-len(victims)>=MAX_CACHE_ENTRIES:
                    return False
            cost = regeneration_ms if isinstance(regeneration_ms,(int,float)) and math.isfinite(regeneration_ms) and regeneration_ms > 0 else 1
            path=None;offset=0
            try:
                if shutil.disk_usage(self.directory or tempfile.gettempdir()).free < len(data)+DISK_RESERVE+4096:
                    return False
                if self.directory:
                    f,offset,path=self._persist(key,data,duration,end,source_stamp,cost,source_availability)
                else:
                    f = tempfile.TemporaryFile()
                    try:
                        f.write(data)
                        f.flush()
                    except OSError:
                        f.close()
                        raise
            except (OSError,ValueError):
                return False
            for victim in victims:
                self._drop(victim)
            self.entries[key] = {"file":f,"offset":offset,"path":path,"size":len(data),"duration":duration,"source_stamp":source_stamp,"regeneration_ms":cost,
                                 "end":end,"until":self.clock()+self.ttl,"pins":0,"weight":weight,
                                 "hits":0,"last_used":self.clock(),"source_availability":source_availability,
                                 "digest":hashlib.sha256(data).digest()}
            self.bytes += weight
            self._schedule_expiry()
            return True

    def read_range(self, key, start, length):
        with self.lock:
            e = self.entries.get(key)
            if not e or e.get("invalid") or not e["pins"] or not 0 <= start < e["size"] or length<=0:
                raise ValueError("Cached preview expired")
            e["file"].seek(e.get("offset",0)+start)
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
            for key,entry in list(self.entries.items()):
                if self.directory:
                    entry["file"].close()
                    self.entries.pop(key)
                else:self._drop(key)
            self.bytes=0

class ProxyEncoder:
    """One encoder at a time across all surfaces; cancellation stops its process."""
    def __init__(self):
        self.slot = threading.BoundedSemaphore(1)

    def _copy_startup(self, inp, out, profile, duration, cancel, deadline, fd, remote):
        """Remux a compatible keyframe-aligned prefix; otherwise use the encoder."""
        from fractions import Fraction
        edge, fps, _, _, _, limit = PROFILES[profile]
        inherited=() if fd is None else (fd,)
        whitelist="http,tcp" if remote else "file,pipe"
        def remaining():
            if cancel.is_set():
                raise ProxyFailure("cancelled")
            left=deadline-time.monotonic()
            if left <= 0:
                raise ProxyFailure("encoder_timeout")
            return min(left, 5)
        try:
            probe=subprocess.run(["ffprobe","-v","error","-protocol_whitelist",whitelist,
                "-select_streams","v:0","-read_intervals","%+#1","-show_packets",
                "-show_streams","-of","json",str(inp)],capture_output=True,check=True,
                timeout=remaining(),pass_fds=inherited)
            info=json.loads(probe.stdout)
            v=info["streams"][0]
            if (v.get("codec_name")!="h264" or v.get("pix_fmt")!="yuv420p"
                or v.get("profile") not in ("Main","Baseline","Constrained Baseline")
                or not 0 < int(v.get("level",0)) <= 31
                or max(int(v["width"]),int(v["height"])) > edge
                or Fraction(v.get("avg_frame_rate","0")) > fps
                or "K" not in info["packets"][0].get("flags","")):
                return None
            # Check audio separately: selecting video above hides other streams.
            all_streams=subprocess.run(["ffprobe","-v","error","-protocol_whitelist",whitelist,
                "-show_streams","-of","json",str(inp)],capture_output=True,check=True,
                timeout=remaining(),pass_fds=inherited)
            for stream in json.loads(all_streams.stdout)["streams"]:
                if stream["codec_type"]=="audio" and (stream.get("codec_name")!="aac"
                        or stream.get("profile")!="LC"):
                    return None
            subprocess.run(["ffmpeg","-nostdin","-v","error","-protocol_whitelist",whitelist,
                "-i",str(inp),"-t",str(duration),"-map","0:v:0","-map","0:a:0?",
                "-c","copy","-movflags","+empty_moov+default_base_moof+frag_keyframe",
                "-fs",str(limit),str(out)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                check=True,timeout=remaining(),pass_fds=inherited)
            if not 24 < out.stat().st_size < limit:
                raise ValueError("size")
            check=subprocess.run(["ffprobe","-v","error","-show_streams","-show_format",
                "-of","json",str(out)],capture_output=True,check=True,timeout=remaining())
            data=json.loads(check.stdout)
            actual=float(data["format"]["duration"])
            if not duration-.3 <= actual <= duration+.3:
                raise ValueError("duration")
            subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(out),"-frames:v","1",
                "-f","null","-"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                check=True,timeout=remaining())
            return out.read_bytes()
        except (OSError,ValueError,KeyError,IndexError,ZeroDivisionError,subprocess.SubprocessError):
            out.unlink(missing_ok=True)
            return None

    def encode(self, source, profile, start, duration, cancel, timing=None, *, background=False, fragmented=False, remote_url=None, canonical=False):
        if profile not in PROFILES or not 0 < duration <= 30.001 or start < 0:
            raise ProxyFailure("invalid_profile")
        edge,fps,video,peak,audio,limit = PROFILES[profile]
        began=time.monotonic()
        def mark(name, start):
            if timing:timing(name,round((time.monotonic()-start)*1000,1))
        deadline = began+(12 if background else 60)
        if background:
            if not self.slot.acquire(blocking=False):raise ProxyFailure("encoder_busy")
        else:
            while not self.slot.acquire(timeout=.1):
                if cancel.is_set() or time.monotonic()>=deadline:
                    raise ProxyFailure("cancelled" if cancel.is_set() else "encoder_busy")
        try:
            mark('encoder_queue_ms',began)
            if cancel.is_set():
                raise ProxyFailure("cancelled")
            raw = source if isinstance(source,bytes) else None
            source_fd = source if type(source) is int else None
            with scratch_directory(limit+(len(raw) if raw else 0)) as folder:
                root=Path(folder)
                if remote_url is not None:
                    if not re.fullmatch(r"http://127\.0\.0\.1:\d+/[A-Za-z0-9_-]+",remote_url):
                        raise ProxyFailure("invalid_remote_gateway")
                    inp=remote_url;seek=["-ss",str(start)]
                elif raw is not None:
                    staging=time.monotonic()
                    inp=root/"input.mp4";inp.write_bytes(raw);seek=["-ss",str(start)] if start else []
                    mark('temporary_staging_ms',staging)
                else:
                    inp=Path(f"/dev/fd/{source_fd}") if source_fd is not None else Path(source)
                    seek=["-ss",str(start)]
                out=root/"proxy.mp4"
                # Repackage only a keyframe-aligned canonical startup when its
                # streams already meet the fragmented playback profile.
                # Other windows retain the existing encoder and validation.
                if canonical and fragmented and start == 0 and (source_fd is not None or remote_url):
                    copied=self._copy_startup(inp, out, profile, duration, cancel, deadline,
                                              source_fd, bool(remote_url))
                    if copied is not None:
                        mark("canonical_remux_ms",began)
                        return copied
                scale=f"scale=w='min({edge},iw)':h='min({edge},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"
                args=["ffmpeg","-nostdin","-v","error","-threads","1","-filter_threads","1",
                      *seek,"-protocol_whitelist","http,tcp" if remote_url else "file,pipe","-i",str(inp),"-t",str(duration),
                      "-map","0:v:0","-map","0:a:0?","-sn","-dn","-vf",scale,
                      "-c:v","libx264","-threads","2","-preset","veryfast",
                      "-b:v",f"{video}k","-maxrate",f"{peak}k","-bufsize",f"{peak*2}k",
                      "-fpsmax",str(fps),"-pix_fmt","yuv420p","-c:a","aac","-b:a",f"{audio}k",
                      "-movflags",("+empty_moov+default_base_moof+frag_keyframe" if fragmented else "+faststart"),
                      "-fs",str(limit),str(out)]
                if fragmented:
                    args[args.index("-movflags"):args.index("-movflags")] = [
                        "-profile:v","main","-level:v","3.1","-profile:a","aac_low"]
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
