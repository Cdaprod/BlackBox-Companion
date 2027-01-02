"""Private, revision-addressed browsing derivatives. No originals or automatic eviction."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
try:
    from .desktop_representations import DesktopRepresentation, resolve_desktop
except ImportError:
    from desktop_representations import DesktopRepresentation, resolve_desktop

CEILING = 20 * 1024**3
RESERVE = 5 * 1024**3
MAX_ITEM = 256 * 1024**2
CHUNK = 2 * 1024**2
PROFILE = "standard"
ENCODER = "native-640x480-v1"
PILOT_LIMIT = 3
LEASE_SECONDS = 900
IDENTITY = re.compile(r"^(?:[0-9a-f]{32}|[0-9a-f]{64})$")


def identity(asset, revision):
    return hashlib.sha256(json.dumps([asset, revision, PROFILE, ENCODER],
                                     separators=(",", ":")).encode()).hexdigest()


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)


def fast_start_boxes(path):
    """Check top-level MP4 boxes without reading the media payload."""
    try:
        total=Path(path).stat().st_size; boxes=[]
        with open(path,'rb') as f:
            while f.tell()+8<=total and len(boxes)<1000:
                pos=f.tell(); head=f.read(8); size=int.from_bytes(head[:4],'big'); kind=head[4:]
                header=8
                if size==1:
                    size=int.from_bytes(f.read(8),'big');header=16
                if size==0:size=total-pos
                if size<header or pos+size>total:return False
                boxes.append(kind);f.seek(pos+size)
        return bool(boxes and boxes[0]==b'ftyp' and b'moov' in boxes and b'mdat' in boxes
                    and boxes.index(b'moov')<boxes.index(b'mdat'))
    except (OSError,ValueError):return False


def inspect_video(path, duration):
    """Reject truncated, incompatible and non fast-start exports before publication."""
    try:
        with open(path,"rb") as f:
            if f.read(8)[4:]!=b"ftyp":raise ValueError("not an MP4")
        p = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist","file,pipe", "-show_streams", "-show_format",
                            "-of", "json", str(path)], capture_output=True, check=True, timeout=20)
        info = json.loads(p.stdout)
        video = next(s for s in info["streams"] if s["codec_type"] == "video")
        actual = float(video.get("duration") or info["format"]["duration"])
        if (video.get("codec_name") != "h264" or video.get("pix_fmt") != "yuv420p"
            or max(video["width"], video["height"]) > 640
            or not math.isfinite(actual) or abs(actual-duration) > max(0.5, duration*.001)):
            raise ValueError("incomplete or incompatible proxy")
        # Check top-level MP4 boxes without loading the media into memory.
        seen = []
        with open(path, "rb") as f:
            total = os.fstat(f.fileno()).st_size
            while f.tell()+8 <= total and len(seen)<100:
                pos=f.tell(); head=f.read(8); size=int.from_bytes(head[:4],"big"); kind=head[4:]
                if size==1: size=int.from_bytes(f.read(8),"big")
                if size==0: size=total-pos
                if size<8 or pos+size>total: raise ValueError("invalid MP4 box")
                seen.append(kind); f.seek(pos+size)
        if not seen or seen[0]!=b"ftyp" or b"moov" not in seen or b"mdat" not in seen or seen.index(b"moov")>seen.index(b"mdat"):
            raise ValueError("not a fast-start MP4")
        subprocess.run(["ffmpeg","-nostdin","-v","error","-protocol_whitelist","file,pipe","-i",str(path),"-frames:v","1",
                        "-f","null","-"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=15)
        return actual
    except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as exc:
        raise ValueError("invalid_durable_proxy") from exc


def normalize_full_range(path, duration):
    """Convert only otherwise eligible full-range 8-bit H.264 to the required range.

    Some native exports are tagged yuvj420p. Keep the published contract
    yuv420p, and validate the replacement before it can be published.
    """
    path=Path(path)
    try:
        p=subprocess.run(["ffprobe","-v","error","-protocol_whitelist","file,pipe",
                          "-show_streams","-of","json",str(path)],
                         capture_output=True,check=True,timeout=20)
        video=next(s for s in json.loads(p.stdout)["streams"] if s["codec_type"]=="video")
        if (video.get("codec_name")!="h264" or video.get("pix_fmt")!="yuvj420p"
            or max(video["width"],video["height"])>640):
            return False
        actual=float(video.get("duration") or 0)
        if not math.isfinite(actual) or abs(actual-duration)>max(0.5,duration*.001):
            return False
        out=path.with_name(".normalized.mp4")
        # Create our own private output; never replace a pre-existing scratch file.
        with open(out,"xb") as f:os.chmod(f.name,0o600)
        try:
            subprocess.run(["ffmpeg","-nostdin","-v","error","-y","-threads","2",
                            "-filter_threads","1","-protocol_whitelist","file,pipe",
                            "-i",str(path),"-map","0:v:0","-map","0:a?",
                            "-vf","scale=in_range=pc:out_range=tv,format=yuv420p",
                            "-c:v","libx264","-threads","2","-preset","veryfast",
                            "-crf","22","-pix_fmt","yuv420p","-color_range","tv",
                            "-c:a","copy","-movflags","+faststart","-fs",str(MAX_ITEM),str(out)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           check=True,timeout=600)
            if not 24<out.stat().st_size<MAX_ITEM:raise ValueError("normalized proxy exceeds limit")
            inspect_video(out,duration)
            os.replace(out,path)
            return True
        finally:
            out.unlink(missing_ok=True)
    except (OSError,KeyError,StopIteration,subprocess.SubprocessError) as exc:
        raise ValueError("invalid_durable_proxy") from exc


class DurableRepresentations:
    """Single bridge process owns publication; a private host bind provides persistence."""
    def __init__(self, runtime, root=None, ceiling=CEILING, reserve=RESERVE):
        self.r=runtime; self.root=Path(root) if root else None
        self.ceiling=ceiling; self.reserve=reserve
        self.lock=threading.RLock(); self.uploads={}; self.verified={}
        self.publication_lock=threading.Lock()
        self.agent_reports={}; self.report_lock=threading.Lock()
        if self.root:
            # Fail closed: never fall back into the hot cache or container filesystem.
            info=self.root.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
                raise RuntimeError("Durable store must be a private owned directory")
        with self.r.db() as db:
            try:from .materialization_intents import ensure_schema
            except ImportError:from materialization_intents import ensure_schema
            ensure_schema(db)
            db.execute('''CREATE TABLE IF NOT EXISTS playback_preparation_intents(
                asset TEXT NOT NULL, revision TEXT NOT NULL, requested REAL NOT NULL,
                local_check REAL, PRIMARY KEY(asset,revision))''')
            db.execute("""CREATE TABLE IF NOT EXISTS durable_pilot(
                asset TEXT NOT NULL, revision TEXT NOT NULL, state TEXT NOT NULL,
                agent TEXT, token TEXT, expires REAL, source_job TEXT, kind TEXT NOT NULL DEFAULT 'pilot', PRIMARY KEY(asset,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS durable_local_outcomes(
                token TEXT PRIMARY KEY, agent TEXT NOT NULL, asset TEXT NOT NULL,
                revision TEXT NOT NULL, reason TEXT NOT NULL, observed REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS durable_policy(
                id INTEGER PRIMARY KEY CHECK(id=1), discovery_cutoff INTEGER NOT NULL,
                forward_enabled INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS durable_local_scan(
                agent TEXT PRIMARY KEY, cursor INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_publications(
                asset TEXT NOT NULL, revision TEXT NOT NULL, job TEXT NOT NULL,
                state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                due REAL NOT NULL, owner TEXT, PRIMARY KEY(asset,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS durable_local_control(
                id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0)""")
            enabled=bool(self.root and os.getenv("BLACKBOX_LOCAL_MATERIALIZATION")=="1")
            prior=db.execute("SELECT enabled FROM durable_local_control WHERE id=1").fetchone()
            if enabled and prior and not prior[0]:
                db.execute("UPDATE durable_local_scan SET cursor=0")
            db.execute("INSERT OR REPLACE INTO durable_local_control VALUES(1,?)",(int(enabled),))
            db.execute("""CREATE TRIGGER IF NOT EXISTS durable_local_revision
                AFTER UPDATE OF revision ON media_assets
                WHEN OLD.revision!=NEW.revision AND NEW.source='apple_photos'
                AND (SELECT enabled FROM durable_local_control WHERE id=1)=1
                AND EXISTS (SELECT 1 FROM native_assets n WHERE n.asset_id=NEW.id
                    AND json_extract(n.payload,'$.media_type')='video')
                BEGIN
                  INSERT OR IGNORE INTO durable_pilot(asset,revision,state,kind)
                    VALUES(NEW.id,NEW.revision,'pending','local_queue');
                END""")
            # Inventory arriving behind the scan cursor is also eligible after
            # the native agent has registered the current video revision.
            for operation in ("INSERT","UPDATE OF payload"):
                name="insert" if operation=="INSERT" else "update"
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS durable_local_native_{name}
                    AFTER {operation} ON native_assets
                    WHEN (SELECT enabled FROM durable_local_control WHERE id=1)=1
                    AND json_extract(NEW.payload,'$.media_type')='video'
                    BEGIN
                      INSERT OR IGNORE INTO durable_pilot(asset,revision,state,kind)
                        SELECT a.id,a.revision,'pending','local_queue' FROM media_assets a
                        WHERE a.id=NEW.asset_id AND a.source='apple_photos'
                        AND a.revision=json_extract(NEW.payload,'$.revision');
                    END""")
            if self.root:
                db.execute("""INSERT OR IGNORE INTO durable_policy
                    SELECT 1,coalesce(max(rowid),0),0 FROM media_assets""")
                tokens=[row[0] for row in db.execute("SELECT token FROM durable_pilot WHERE state='claimed'")]
                for token in tokens:
                    if token and re.fullmatch(r"[0-9a-f]{48}",token):
                        path=self.root/(".work-"+token)
                        if path.is_dir() and not path.is_symlink():shutil.rmtree(path)
                db.execute("UPDATE durable_pilot SET state='interrupted',expires=NULL WHERE state='claimed'")
        try:from .cloud_materialization import CloudMaterialization
        except ImportError:from cloud_materialization import CloudMaterialization
        self.cloud=CloudMaterialization(self)

    async def run_publications(self):
        # The bridge resumes staged uploads even if no Photos agent is polling.
        import asyncio
        import sqlite3
        while True:
            try:
                self.schedule_publication()
                original=getattr(self,'original',None)
                if original:
                    original.schedule()
                    await asyncio.to_thread(original.dispatch)
            except (OSError,sqlite3.Error,HTTPException):pass
            await asyncio.sleep(15)

    def schedule_publication(self):
        """Run at most one resumable publication outside the request thread."""
        if not self.root or os.getenv("BLACKBOX_DESKTOP_PREFER")!="1":
            return
        if not self.publication_lock.acquire(blocking=False):
            return
        try:
            with self.r.db() as db:
                due=db.execute("""SELECT 1 FROM desktop_publications
                    WHERE state IN ('pending','working') AND due<=? LIMIT 1""",
                    (time.time(),)).fetchone()
            if not due:
                self.publication_lock.release()
                return
            def run():
                try:self.publish_one()
                finally:self.publication_lock.release()
            threading.Thread(target=run,daemon=True,name="desktop-publication").start()
        except Exception:
            self.publication_lock.release()
            raise

    def publish_one(self):
        try:
            from .desktop_representations import DesktopStore
        except ImportError:
            from desktop_representations import DesktopStore
        remote=DesktopStore.configured()
        if not remote:return
        owner=secrets.token_hex(16); now=time.time()
        with self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT asset,revision,job,attempts FROM desktop_publications
                WHERE state IN ('pending','working') AND due<=?
                AND NOT EXISTS(SELECT 1 FROM desktop_publications WHERE state='working' AND due>?)
                ORDER BY due LIMIT 1""",(now,now)).fetchone()
            if not row:return
            asset,revision,job,attempts=row
            db.execute("""UPDATE desktop_publications SET state='working',owner=?,due=?,attempts=attempts+1
                WHERE asset=? AND revision=?""",(owner,now+3600,asset,revision))
        try:
            folder=self.root/identity(asset,revision)
            manifest=folder/"manifest.json"; video=folder/"video.mp4"; marker=folder/"desktop.json"
            if any(p.is_symlink() for p in (folder,manifest,video,marker)):
                raise ValueError("Unsafe publication path")
            meta=json.loads(manifest.read_bytes())
            if (meta.get("asset")!=asset or meta.get("revision")!=revision
                or (job!="existing" and meta.get("publication_job")!=job) or not self.current(asset,revision)
                or not self.r.native.retrieval.can_access(asset,"personal_mcp")):
                raise ValueError("Publication source changed")
            expected={"store_id":remote.identity,"digest":meta["digest"],"size":meta["size"]}
            if marker.is_file():
                location=json.loads(marker.read_bytes())
                if location!=expected:raise ValueError("Desktop location changed")
            else:
                # The existing operator publisher counts both retained copies
                # against the durable ceiling. Include partial upload progress.
                capacity=remote.capacity()
                status=remote._json("/uploads/"+meta["digest"],write=True)
                offset=status.get("offset")
                if (type(offset) is not int or not 0<=offset<=meta["size"]
                    or type(capacity.get("used_bytes")) is not int
                    or type(capacity.get("available_bytes")) is not int):
                    raise ValueError("Invalid desktop capacity evidence")
                remaining=meta["size"]-offset
                usage=self.usage()
                if (remaining+4096>capacity["available_bytes"]
                    or usage["used_bytes"]+usage["reserved_bytes"]+capacity["used_bytes"]
                       +remaining+4096>self.ceiling):
                    raise ValueError("Durable publication capacity reached")
                location=remote.publish(video,meta["digest"],meta["size"])
                if location!=expected:raise ValueError("Invalid desktop location")
            digest=hashlib.sha256(); remaining=meta["size"]
            with remote.open_range(meta["digest"],remaining,0,remaining) as response:
                while remaining:
                    block=response.read(min(CHUNK,remaining))
                    if not block:raise OSError("Incomplete desktop verification")
                    digest.update(block);remaining-=len(block)
            if digest.hexdigest()!=meta["digest"]:
                raise ValueError("Desktop integrity mismatch")
            if not self.current(asset,revision) or not self.r.native.retrieval.can_access(asset,"personal_mcp"):
                raise ValueError("Publication source changed")
            temp=folder/(".desktop-"+owner)
            try:
                with open(temp,"x") as f:
                    os.chmod(temp,0o600);json.dump(location,f,separators=(",",":"));f.flush();os.fsync(f.fileno())
                os.replace(temp,marker);sync_dir(folder)
            finally:
                if temp.exists():temp.unlink()
            # Only this job's newly generated staging copy is eligible for
            # cleanup. Never remove a pre-existing representation or original.
            try:
                with video.open("rb") as f:
                    local=hashlib.sha256()
                    for block in iter(lambda:f.read(CHUNK),b""):local.update(block)
                    size=f.tell()
                if size!=meta["size"] or local.hexdigest()!=meta["digest"]:
                    raise ValueError("Local staging integrity mismatch")
                if job!="existing":video.unlink();sync_dir(folder)
            except FileNotFoundError:
                pass
            with self.r.db() as db:
                db.execute("""UPDATE desktop_publications SET state='verified',owner=NULL
                    WHERE asset=? AND revision=? AND owner=?""",(asset,revision,owner))
                db.execute("""UPDATE durable_pilot SET state='complete' WHERE asset=? AND revision=?
                    AND token=? AND state IN ('claimed','interrupted')""",(asset,revision,job))
        except (OSError,ValueError,KeyError,TypeError,HTTPException):
            with self.r.db() as db:
                db.execute("""UPDATE desktop_publications SET state='pending',owner=NULL,due=?
                    WHERE asset=? AND revision=? AND owner=?""",
                    (time.time()+min(3600,30*2**min(attempts,7)),asset,revision,owner))

    def reap(self):
        with self.lock:
            with self.r.db() as db:
                expired=[r[0] for r in db.execute("SELECT token FROM durable_pilot WHERE state='claimed' AND expires<=?",(time.time(),))]
                db.execute("UPDATE durable_pilot SET state='expired' WHERE state='claimed' AND expires<=?",(time.time(),))
            for token in expired:
                up=self.uploads.pop(token,None)
                if up:shutil.rmtree(up["stage"],ignore_errors=True)

    def agent_readiness(self, db, agent):
        # Scoped, read-only manifest evidence. Bound repeat scans for Studio refreshes.
        with self.report_lock:
            cached=self.agent_reports.get(agent)
            if cached and time.monotonic()-cached[0]<60:return cached[1]
        try:from .materialization_report import summarize
        except ImportError:from materialization_report import summarize
        report=summarize(db,self.root,None,None,owner=agent)
        reps=report["representations"]
        count=db.execute("""SELECT count(*) FROM cloud_materialization_jobs j
            JOIN media_assets a ON a.id=j.asset AND a.revision=j.revision
            WHERE j.owner=? AND j.state='verified' AND j.updated>?""",
            (agent,time.time()-86400)).fetchone()[0]
        result={"eligible":report["eligible_videos"],"complete":reps["full_duration"],
                "desktop":reps["desktop_published"],"directMcp":reps["direct_mcp_eligible"],
                "cloudVerified24h":count}
        with self.report_lock:
            self.agent_reports[agent]=(time.monotonic(),result)
        return result

    def usage(self):
        self.reap()
        if not self.root:return {"enabled":False}
        used=0
        for p in self.root.iterdir():
            if re.fullmatch(r"[0-9a-f]{64}",p.name) and p.is_dir() and not p.is_symlink():
                used+=sum(x.stat().st_size for x in p.iterdir() if x.is_file() and not x.is_symlink())
        original=getattr(self,"original",None)
        reserved=sum(x["limit"] for x in self.uploads.values())+(original.reserved() if original else 0)
        free=shutil.disk_usage(self.root).free
        return {"enabled":True,"used_bytes":used,"reserved_bytes":reserved,"ceiling_bytes":self.ceiling,
                "free_bytes":free,"reserve_bytes":self.reserve,
                "available_bytes":max(0,min(self.ceiling-used-reserved,free-self.reserve-reserved))}

    def current(self,asset,revision,agent=None):
        try:
            item=self.r.get(asset)
            if item["revision"]!=revision:return False
            if agent:
                with self.r.db() as db:
                    return bool(db.execute("""SELECT 1 FROM native_assets n JOIN media_agents g
                        ON g.id=n.agent_id AND g.revoked=0 WHERE n.asset_id=? AND n.agent_id=?
                        AND json_extract(n.payload,'$.revision')=? AND
                        json_extract(n.payload,'$.media_type')='video'""",(asset,agent,revision)).fetchone())
            return True
        except (ValueError,KeyError):return False

    def lookup(self,asset,revision):
        if not self.root or not self.current(asset,revision):return None
        folder=self.root/identity(asset,revision)
        try:
            meta_path=folder/"manifest.json"; path=folder/"video.mp4"
            if folder.is_symlink() or meta_path.is_symlink() or path.is_symlink():return None
            meta=json.loads(meta_path.read_bytes())
            if meta["asset"]!=asset or meta["revision"]!=revision or meta["encoder"] not in (ENCODER,"source-compatible-v1"):return None
            if not path.exists():
                remote=resolve_desktop(folder,meta)
                return (remote,meta) if remote else None
            st=path.stat()
            if not stat.S_ISREG(st.st_mode) or meta["size"]!=st.st_size:return None
            stamp=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,meta["digest"])
            with self.lock:
                if self.verified.get(str(path))!=stamp:
                    h=hashlib.sha256()
                    with open(path,"rb") as f:
                        for block in iter(lambda:f.read(CHUNK),b""):h.update(block)
                    if h.hexdigest()!=meta["digest"]:return None
                    self.verified[str(path)]=stamp
            # Opt in only after the desktop pilot. The checked local replica
            # remains available for transient transport failures.
            if os.getenv("BLACKBOX_DESKTOP_PREFER")=="1":
                remote=resolve_desktop(folder,meta)
                if remote:
                    return DesktopRepresentation(remote.store,remote.digest,remote.size,path),meta
            return path,meta
        except (OSError,ValueError,KeyError,TypeError):return None

    def nominate(self,asset,revision):
        if not self.root or not IDENTITY.fullmatch(asset) or not self.current(asset,revision):
            raise HTTPException(409,"Current video unavailable")
        item=self.r.get(asset)
        if item["source"]!="apple_photos":raise HTTPException(422,"Pilot requires a Photos video")
        with self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old=db.execute("SELECT state FROM durable_pilot WHERE asset=? AND revision=?",(asset,revision)).fetchone()
            if old:
                if old[0] in ("failed","interrupted","expired","source_unavailable"):
                    if db.execute("SELECT 1 FROM render_source_buffers WHERE id=(SELECT token FROM durable_pilot WHERE asset=? AND revision=?)",(asset,revision)).fetchone():
                        raise HTTPException(409,"Previous pilot cleanup is pending")
                    db.execute("UPDATE durable_pilot SET state='pending',agent=NULL,token=NULL,expires=NULL,source_job=NULL WHERE asset=? AND revision=?",(asset,revision))
                    return {"state":"pending"}
                return {"state":old[0]}
            if db.execute("SELECT count(*) FROM durable_pilot WHERE kind IN ('pilot','local')").fetchone()[0]>=PILOT_LIMIT:
                raise HTTPException(409,"Bounded pilot limit reached")
            db.execute("""INSERT INTO durable_pilot(asset,revision,state,kind)
                          VALUES(?,?,'pending','pilot')""",(asset,revision))
        return {"state":"pending"}

    def enqueue_local_pilot(self,limit):
        """Nominate a bounded set of previously observed local videos.

        Observations are hints only. The existing native worker rechecks each
        source with network access disabled before exporting. This does not
        authorize a library-wide backfill or consume a source retrieval lease.
        """
        if not self.root or type(limit) is not int or not 1<=limit<=PILOT_LIMIT:
            raise HTTPException(422,"Invalid local pilot limit")
        if self.usage()["available_bytes"]<MAX_ITEM:
            raise HTTPException(507,"Durable capacity or host reserve reached")
        with self.lock,self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            count=db.execute("SELECT count(*) FROM durable_pilot WHERE kind IN ('pilot','local')").fetchone()[0]
            remaining=min(limit,max(0,PILOT_LIMIT-count))
            if not remaining:return {"queued":0,"remaining":0}
            # Bound catalog work and never retry a failed source automatically.
            rows=db.execute("""SELECT o.asset_id,o.revision FROM source_local_observations o
                JOIN media_assets a ON a.id=o.asset_id AND a.revision=o.revision
                JOIN native_assets n ON n.asset_id=a.id AND n.agent_id=o.agent_id
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                WHERE a.source='apple_photos' AND json_extract(n.payload,'$.revision')=a.revision
                AND json_extract(n.payload,'$.media_type')='video'
                AND json_type(n.payload,'$.duration') IN ('integer','real')
                AND json_extract(n.payload,'$.duration')>0
                AND NOT EXISTS (SELECT 1 FROM durable_pilot p WHERE p.asset=a.id AND p.revision=a.revision)
                GROUP BY o.asset_id,o.revision ORDER BY max(o.observed) DESC LIMIT 64""").fetchall()
            queued=0
            for asset,revision in rows:
                if not IDENTITY.fullmatch(asset) or self.lookup(asset,revision):continue
                db.execute("INSERT OR IGNORE INTO durable_pilot(asset,revision,state,kind) VALUES(?,?,'pending','local')",
                           (asset,revision))
                queued+=1
                if queued>=remaining:break
            return {"queued":queued,"remaining":remaining-queued}

    def queue_next_local(self,agent):
        """Advance a bounded cursor; the native worker must still prove locality.

        This opt-in queue uses the existing network-disabled durable claim.
        It never reserves source retrieval capacity or retries failed assets.
        """
        if not self.root or os.getenv("BLACKBOX_LOCAL_MATERIALIZATION")!="1":return 0
        if self.usage()["available_bytes"]<MAX_ITEM:return 0
        with self.lock,self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT enabled FROM durable_local_control WHERE id=1").fetchone()[0]:return 0
            db.execute("INSERT OR IGNORE INTO durable_local_scan VALUES(?,0)",(agent,))
            cursor=db.execute("SELECT cursor FROM durable_local_scan WHERE agent=?",(agent,)).fetchone()[0]
            rows=db.execute("""SELECT a.rowid,a.id,a.revision FROM media_assets a
                JOIN native_assets n ON n.asset_id=a.id AND n.agent_id=?
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                LEFT JOIN asset_scopes s ON s.asset_id=a.id
                WHERE a.rowid>? AND a.source='apple_photos'
                AND json_extract(n.payload,'$.media_type')='video'
                AND json_extract(n.payload,'$.revision')=a.revision
                AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
                ORDER BY a.rowid LIMIT 64""",(agent,cursor)).fetchall()
            for rowid,asset,rev in rows:
                db.execute("UPDATE durable_local_scan SET cursor=? WHERE agent=?",(rowid,agent))
                if db.execute("SELECT 1 FROM durable_pilot WHERE asset=? AND revision=?",(asset,rev)).fetchone():
                    continue
                if self.lookup(asset,rev):continue
                db.execute("""INSERT OR IGNORE INTO durable_pilot(asset,revision,state,agent,kind)
                              VALUES(?,?,'pending',?,'local_queue')""",(asset,rev,agent))
                return 1
        return 0

    def claim(self,agent,*,scan_local=True):
        if scan_local:self.schedule_publication()
        if scan_local:self.cloud.reconcile()
        self.reap()
        if not self.root:return None
        # A separately authorized controller may submit bounded local jobs
        # without enabling the automatic catalog scan.
        consumer=os.getenv("BLACKBOX_LOCAL_QUEUE_CONSUMER")=="1"
        enabled=os.getenv("BLACKBOX_LOCAL_MATERIALIZATION")=="1"
        with self.lock,self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE durable_pilot SET state='expired' WHERE state='claimed' AND expires<=?",(time.time(),))
            rows=db.execute("""SELECT p.asset,p.revision,p.kind FROM durable_pilot p
                JOIN native_assets n ON n.asset_id=p.asset AND n.agent_id=?
                WHERE p.state='pending' AND (p.agent IS NULL OR p.agent=?)
                AND json_extract(n.payload,'$.revision')=p.revision
                AND (p.kind!='local_queue' OR (?=1
                  AND (?=1 OR (SELECT enabled FROM durable_local_control WHERE id=1)=1) AND NOT EXISTS (
                    SELECT 1 FROM asset_scopes s WHERE s.asset_id=p.asset
                    AND s.visibility NOT IN ('personal','commercial_candidate'))))
                ORDER BY coalesce((SELECT -i.priority FROM materialization_intents i
                  WHERE i.asset=p.asset AND i.revision=p.revision),
                  CASE WHEN EXISTS(SELECT 1 FROM playback_preparation_intents i
                  WHERE i.asset=p.asset AND i.revision=p.revision) THEN -5 ELSE 0 END),
                  CASE WHEN p.kind='local_queue' THEN 1 ELSE 0 END,p.rowid LIMIT 3""",
                (agent,agent,int(enabled or consumer),int(consumer))).fetchall()
            for asset,rev,kind in rows:
                if not self.current(asset,rev,agent):continue
                if kind=="local_queue" and (not (enabled or consumer) or
                        not self.r.native.retrieval.can_access(asset,"personal_mcp")):continue
                if kind=="local_queue" and self.lookup(asset,rev) and not self.needs_original(asset,rev):
                    db.execute("UPDATE durable_pilot SET state='complete' WHERE asset=? AND revision=?",(asset,rev))
                    continue
                row=db.execute("""SELECT n.local_id,json_extract(n.payload,'$.duration') FROM native_assets n
                                  WHERE n.asset_id=? AND n.agent_id=?""",(asset,agent)).fetchone()
                if not row or not isinstance(row[1],(float,int)) or not math.isfinite(row[1]) or row[1]<=0:continue
                token=secrets.token_hex(24)
                expires=time.time()+LEASE_SECONDS
                db.execute("UPDATE durable_pilot SET state='claimed',agent=?,token=?,expires=? WHERE asset=? AND revision=?",
                           (agent,token,expires,asset,rev))
                return {"token":token,"local_identifier":row[0],"revision":rev,"duration":row[1],
                        "max_bytes":MAX_ITEM,"network_allowed":False}
        if scan_local and self.queue_next_local(agent):
            return self.claim(agent,scan_local=False)
        return self.cloud.claim(agent)

    def needs_original(self,asset,rev):
        original=getattr(self,'original',None)
        return bool(original and original.needs(asset,rev))

    def indexed_source(self,agent,key):
        broker=getattr(self.r.native,"browser_previews",None)
        cloud=broker.indexed_context(agent,key) if broker else None
        if cloud:return cloud
        with self.r.db() as db:
            row=db.execute("""SELECT m.asset_id,m.revision,j.payload,n.payload FROM native_jobs j
                JOIN media_analysis m ON m.key=j.key
                JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision
                JOIN native_assets n ON n.asset_id=a.id AND n.agent_id=j.agent_id
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                WHERE j.key=? AND j.agent_id=? AND j.lease_until>?
                AND m.state IN ('running','completed') AND n.local_id=json_extract(j.payload,'$.local_identifier')
                AND json_extract(n.payload,'$.revision')=a.revision""",(key,agent,time.time())).fetchone()
        if not row:return None
        job=json.loads(row[2]);meta=json.loads(row[3]);duration=job.get("duration")
        if (job.get("purpose")!="perception" or job.get("sampling",{}).get("network_access") is not False
            or job.get("acquisition") or meta.get("media_type")!="video"
            or not isinstance(duration,(int,float)) or not math.isfinite(duration) or duration<=0):
            return None
        return row[0],row[1],float(duration)

    def claim_indexed(self,agent,asset,rev,source_job):
        # Borrow only a source owned by this current indexing job. This path
        # never acquires a PhotoKit resource or creates an acquisition lease.
        context=self.indexed_source(agent,source_job)
        if not context or context[:2]!=(asset,rev):return None
        access=self.r.native.retrieval.can_access(asset,"personal_mcp")
        with self.lock,self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT state,kind FROM durable_pilot WHERE asset=? AND revision=?",(asset,rev)).fetchone()
            if row and row[1] in ('local','local_queue') and not (row[0]=='pending' and self.needs_original(asset,rev)):
                return None  # Never take an active local worker's grant.
            if not self.current(asset,rev,agent):return None
            token=secrets.token_hex(24)
            if not row:
                # Reuse an already authorized indexing source when local
                # materialization is enabled, including older catalog entries.
                # The forward policy still governs new discoveries.
                eligible=db.execute("""SELECT 1 FROM media_assets a JOIN durable_policy p ON p.id=1
                    WHERE a.id=? AND ((a.rowid>p.discovery_cutoff AND p.forward_enabled=1)
                    OR (EXISTS(SELECT 1 FROM durable_local_control WHERE id=1 AND enabled=1)
                        AND ?=1 AND ?=1))""",(asset,int(os.getenv("BLACKBOX_LOCAL_MATERIALIZATION")=="1"),int(access))).fetchone()
                if not eligible:return None
                db.execute("""INSERT INTO durable_pilot(asset,revision,state,agent,token,expires,source_job,kind)
                    VALUES(?,?,'claimed',?,?,?,?,'indexed')""",
                    (asset,rev,agent,token,time.time()+LEASE_SECONDS,source_job))
            else:
                if row[0]!="pending":return None
                db.execute("UPDATE durable_pilot SET state='claimed',agent=?,token=?,expires=?,source_job=? WHERE asset=? AND revision=?",
                           (agent,token,time.time()+LEASE_SECONDS,source_job,asset,rev))
            return token

    def grant(self,agent,token):
        with self.r.db() as db:
            row=db.execute("""SELECT asset,revision,source_job,kind FROM durable_pilot WHERE token=? AND agent=?
                              AND state='claimed' AND expires>?""",(token,agent,time.time())).fetchone()
        if not row or not self.current(row[0],row[1],agent):raise HTTPException(410,"Pilot grant expired or revoked")
        if row[3]=="cloud_queue":
            with self.r.db() as db:
                lease=db.execute("SELECT lease FROM cloud_materialization_jobs WHERE token=? AND owner=?",
                                 (token,agent)).fetchone()
                if not lease or not self.r.native.acquisition.active_in(db,agent,lease[0]):
                    raise HTTPException(410,"Background acquisition grant revoked")
        if row[3] in ("local_queue","cloud_queue","indexed") and not self.r.native.retrieval.can_access(row[0],"personal_mcp"):
            raise HTTPException(410,"Local preparation access revoked")
        if row[2]:
            context=self.indexed_source(agent,row[2])
            if not context or context[:2]!=(row[0],row[1]):
                raise HTTPException(410,"Index acquisition grant expired")
        return row[:2]

    def prepare(self,agent,token):
        # Account for both the native export and the bridge staging copy using
        # the existing shared processing budget. No source allowance is charged.
        with self.lock:
            self.grant(agent,token)
            available=self.usage()["available_bytes"]
            with self.r.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM render_source_buffers WHERE id=? AND owner=?",
                              (token,"durable:"+agent)).fetchone():return {"reserved":True}
                if self.uploads or available<MAX_ITEM:
                    raise HTTPException(507,"Durable capacity or host reserve reached")
                if db.execute("SELECT 1 FROM render_source_buffers WHERE root=?",(str(self.root),)).fetchone():
                    raise HTTPException(409,"Durable processing capacity occupied")
                try:self.r.native.acquisition.reserve_buffer(db,token,self.root,3*MAX_ITEM,"durable:"+agent,
                                                             headroom_bytes=self.reserve)
                except ValueError as exc:raise HTTPException(507,"Shared processing capacity exhausted") from exc
                return {"reserved":True}

    def cleanup_tokens(self,agent):
        self.reap()
        with self.r.db() as db:
            return [row[0] for row in db.execute("""SELECT b.id FROM render_source_buffers b
                JOIN durable_pilot p ON p.token=b.id WHERE b.owner=?
                AND p.state IN ('complete','failed','expired','interrupted','source_unavailable')""",
                ("durable:"+agent,))]

    def release_buffer(self,agent,token):
        with self.lock,self.r.db() as db:
            if token in self.uploads:raise HTTPException(409,"Upload still active")
            if db.execute("SELECT 1 FROM durable_pilot WHERE token=? AND agent=? AND state='claimed'",(token,agent)).fetchone():
                raise HTTPException(409,"Pilot still active")
            db.execute("DELETE FROM render_source_buffers WHERE id=? AND owner=?",(token,"durable:"+agent))
        return {"released":True}

    def start(self,agent,token,size):
        with self.lock:
            asset,rev=self.grant(agent,token)
            with self.r.db() as db:
                if not db.execute("SELECT 1 FROM render_source_buffers WHERE id=? AND owner=?",
                                  (token,"durable:"+agent)).fetchone():
                    raise HTTPException(409,"Processing reservation required")
            if not 24<size<=MAX_ITEM:raise HTTPException(413,"Durable proxy exceeds per-item limit")
            if self.lookup(asset,rev):
                with self.r.db() as db:db.execute("UPDATE durable_pilot SET state='complete' WHERE token=?",(token,))
                return {"complete":True}
            if token in self.uploads:return {"offset":self.uploads[token]["offset"]}
            # One active upload; reserve actual declared bytes against both limits.
            if self.uploads or size>self.usage()["available_bytes"]:
                raise HTTPException(507,"Durable capacity or host reserve reached")
            stage=self.root/(".work-"+token);stage.mkdir(mode=0o700)
            try:
                with open(stage/"video.mp4","xb") as f:os.chmod(f.name,0o600)
            except BaseException:
                shutil.rmtree(stage);raise
            self.uploads[token]={"agent":agent,"stage":stage,"limit":size,"offset":0}
            return {"offset":0}

    def chunk(self,agent,token,offset,data):
        with self.lock:
            self.grant(agent,token)
            up=self.uploads.get(token)
            if not up or up["agent"]!=agent or offset!=up["offset"] or not 0<len(data)<=CHUNK or offset+len(data)>up["limit"]:
                raise HTTPException(409,"Invalid upload offset or size")
            with open(up["stage"]/"video.mp4","ab") as f:f.write(data)
            up["offset"]+=len(data)
            return up["offset"]

    def finish(self,agent,token):
        with self.lock:
            asset,rev=self.grant(agent,token)
            up=self.uploads.get(token)
            if not up or up["agent"]!=agent or up["offset"]!=up["limit"]:
                raise HTTPException(409,"Incomplete durable upload")
            stage=up["stage"];path=stage/"video.mp4"
            with self.r.db() as db:
                row=db.execute("""SELECT json_extract(payload,'$.duration') FROM native_assets
                                  WHERE asset_id=? AND agent_id=?""",(asset,agent)).fetchone()
            try:
                duration=float(row[0])
                try:actual=inspect_video(path,duration)
                except ValueError:
                    if not normalize_full_range(path,duration):raise
                    actual=inspect_video(path,duration)
                size=path.stat().st_size
                usage=self.usage()
                if (size>MAX_ITEM or size>usage["available_bytes"]+up["limit"]
                    or usage["free_bytes"]<self.reserve):
                    raise ValueError("durable capacity or host reserve reached")
                h=hashlib.sha256()
                with open(path,"rb") as f:
                    for block in iter(lambda:f.read(CHUNK),b""):h.update(block)
                    os.fsync(f.fileno())
                if self.grant(agent,token)!=(asset,rev):raise ValueError("revision changed")
                meta={"asset":asset,"revision":rev,"encoder":ENCODER,"profile":PROFILE,
                      "duration":actual,"source_duration":duration,"size":size,"digest":h.hexdigest()}
                with self.r.db() as db:
                    cloud=db.execute("SELECT 1 FROM cloud_materialization_jobs WHERE token=? AND owner=? AND state='claimed'",
                                     (token,agent)).fetchone()
                if cloud:meta["cloud_job"]=token
                item=self.r.get(asset)
                meta["source_pointer"]={"provider":item["source"],"locator":item["locator"],
                                        "asset_id":asset,"revision":rev}
                if os.getenv("BLACKBOX_DESKTOP_PREFER")=="1":
                    meta["publication_job"]=token
                m=stage/"manifest.json"
                with open(m,"x") as f:
                    os.chmod(m,0o600);json.dump(meta,f,separators=(",",":"));f.flush();os.fsync(f.fileno())
                sync_dir(stage)
                dest=self.root/identity(asset,rev)
                if dest.exists():raise ValueError("destination exists")
                # Journal before rename so a restart can recover a published
                # manifest without reacquiring its source.
                if "publication_job" in meta:
                    with self.r.db() as db:
                        db.execute("""INSERT INTO desktop_publications
                            (asset,revision,job,state,due) VALUES(?,?,?,'pending',?)
                            ON CONFLICT(asset,revision) DO UPDATE SET job=excluded.job,state='pending',
                            attempts=0,owner=NULL,due=excluded.due""",(asset,rev,token,time.time()+5))
                os.rename(stage,dest);sync_dir(self.root)
                self.uploads.pop(token,None)
                with self.r.db() as db:
                    db.execute("UPDATE durable_pilot SET state='complete' WHERE token=?",(token,))
                    if cloud:
                        db.execute("UPDATE cloud_materialization_jobs SET state='staged',updated=? WHERE token=? AND state='claimed'",
                                   (time.time(),token))
                    db.execute("""UPDATE durable_policy SET forward_enabled=1 WHERE id=1 AND EXISTS
                        (SELECT 1 FROM durable_pilot WHERE token=? AND kind='pilot' AND state='complete')""",(token,))
                # Optional preparation uses only the published durable file.
                # It never delays or invalidates durable publication.
                broker=getattr(getattr(self.r,'native',None),'browser_previews',None)
                if broker and not cloud:
                    try:broker.schedule_durable_prefix(asset,rev)
                    except (RuntimeError,AttributeError):pass
                return {"complete":True,"bytes":meta["size"]}
            except (ValueError,OSError,TypeError) as exc:
                self.abort(agent,token,"failed")
                raise HTTPException(422,"Durable proxy validation failed") from exc

    def abort(self,agent,token,state="failed",cloud_only=False):
        with self.lock:
            up=self.uploads.get(token)
            if up and up["agent"]==agent:
                shutil.rmtree(up["stage"],ignore_errors=True);self.uploads.pop(token,None)
            with self.r.db() as db:
                failed=db.execute("UPDATE cloud_materialization_jobs SET state='failed',updated=? WHERE token=? AND owner=? AND state='claimed'",
                                  (time.time(),token,agent)).rowcount
                if failed:db.execute("UPDATE cloud_materialization_control SET enabled=0 WHERE id=1")
                if cloud_only and state=="failed":
                    # Only the authenticated owner of an active local-only job may
                    # report a network-disabled PhotoKit cloud requirement.
                    db.execute("""INSERT OR REPLACE INTO durable_local_outcomes
                        SELECT token,agent,asset,revision,'cloud_only',? FROM durable_pilot
                        WHERE agent=? AND token=? AND state='claimed' AND kind='local_queue'
                        AND expires>?""",(time.time(),agent,token,time.time()))
                db.execute("""UPDATE durable_pilot SET state=? WHERE agent=? AND token=? AND state='claimed'""",
                           (state,agent,token))
        return {"closed":True}

    def delete(self,asset,revision):
        with self.lock:
            if not self.root or not IDENTITY.fullmatch(asset):raise HTTPException(404)
            path=self.root/identity(asset,revision)
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path);sync_dir(self.root)
            return {"deleted":True}


class DurableAbort(BaseModel):
    model_config=ConfigDict(extra="forbid")
    reason:str|None=Field(default=None,pattern=r"^cloud_only$")


class PilotRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    asset_id:str=Field(pattern=r"^(?:[0-9a-f]{32}|[0-9a-f]{64})$")
    revision:str=Field(min_length=1,max_length=200)


def install(app,native,require_auth):
    root=os.getenv("BLACKBOX_DURABLE_DIR")
    store=DurableRepresentations(native.r,root) if root else None
    native.durable=store
    if not store:return
    def agent_token(req,token):
        if not re.fullmatch(r"[0-9a-f]{48}",token):raise HTTPException(404)
        return native.authenticate(req)
    try:from .original_materialization import install as install_original
    except ImportError:from original_materialization import install as install_original
    store.original=install_original(app,store,native,agent_token)
    @app.get("/api/media/durable/capacity")
    def capacity(req:Request):
        require_auth(req);return store.usage()
    @app.get("/api/media/durable/operations")
    def operations(req:Request, probe_desktop:bool=False):
        require_auth(req)
        try:
            from .materialization_report import summarize
            from .desktop_representations import DesktopStore
        except ImportError:
            from materialization_report import summarize
            from desktop_representations import DesktopStore
        progress = Path(native.r.inventory.path).parent / "local-materialization" / "progress.sqlite3"
        with native.r.db() as db:
            previews = getattr(native, "browser_previews", None)
            result = summarize(db, store.root, progress, getattr(native, "acquisition", None),
                               cache=getattr(previews, "cache", None))
        cloud = result["cloud_materialization"] = store.cloud.status()
        if result.get("preparation"):
            result["preparation"]["local_verified_last_24h"] = result["preparation"]["verified_last_24h"]
            result["preparation"]["cloud_verified_last_24h"] = cloud["verified_last_24h"]
            result["preparation"]["cloud_verified_last_hour"] = cloud["verified_last_hour"]
            result["preparation"]["eta_reason"] = "Eligibility and sustained throughput vary; no reliable completion estimate yet."
        if result.get("retrieval"):
            result["retrieval"]["background_execution_enabled"] = cloud["enabled"]
            result["retrieval"]["note"] = "Legacy dry-run policy preview; active scoped limits and accounting are in cloud_materialization."
        result["desktop_capacity"] = {"state": "not_probed"}
        if probe_desktop:
            remote = DesktopStore.configured()
            if remote is None:
                result["desktop_capacity"] = {"state": "not_configured"}
            else:
                try:
                    capacity = remote.capacity()
                    result["desktop_capacity"] = {"state": "online", **{
                        k: capacity[k] for k in ("used_bytes", "logical_bytes", "allocated_bytes_estimate", "ceiling_bytes", "reserved_bytes", "free_bytes", "reserve_bytes", "available_bytes")
                        if type(capacity.get(k)) is int and capacity[k] >= 0}}
                except HTTPException:
                    result["desktop_capacity"] = {"state": "unavailable"}
        return result
    @app.get("/api/media/durable/cloud-status")
    def cloud_status(req:Request):
        require_auth(req);return store.cloud.status()
    @app.post("/api/media/durable/cloud-control")
    def cloud_control(req:Request,body:dict):
        require_auth(req)
        if set(body)!={"enabled","expected_epoch","confirmed"}:raise HTTPException(422,"Invalid scoped authorization")
        try:return store.cloud.configure(body["enabled"],body["expected_epoch"],body["confirmed"])
        except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    @app.post("/api/media/durable/cloud-unknown-control")
    def cloud_unknown_control(req:Request,body:dict):
        require_auth(req)
        if set(body)!={"enabled","expected_epoch","confirmed","target_asset","target_revision"}:
            raise HTTPException(422,"Invalid scoped authorization")
        try:
            return store.cloud.configure_unknown(body["expected_epoch"],body["confirmed"],
                body["target_asset"],body["target_revision"],body["enabled"])
        except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    @app.post("/api/media/durable/cloud-unknown-representative-resume")
    def cloud_unknown_representative_resume(req:Request,body:dict):
        require_auth(req)
        if set(body)!={"expected_epoch","confirmed"}:raise HTTPException(422,"Invalid recovery authorization")
        try:return store.cloud.resume_representative(body["expected_epoch"],body["confirmed"])
        except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    @app.post("/api/media/durable/cloud-unknown-resume")
    def cloud_unknown_resume(req:Request,body:dict):
        require_auth(req)
        if set(body)!={"expected_epoch","confirmed"}:raise HTTPException(422,"Invalid recovery authorization")
        try:return store.cloud.resume_unknown_after_timeout(body["expected_epoch"],body["confirmed"])
        except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    @app.post("/api/media/durable/cloud-unknown-qualify")
    def cloud_unknown_qualify(req:Request,body:dict):
        require_auth(req)
        if set(body)!={"stage","evidence"}:raise HTTPException(422,"Invalid qualification receipt")
        try:return store.cloud.qualify_unknown(body["stage"],body["evidence"])
        except (ValueError,OSError,KeyError) as exc:raise HTTPException(409,str(exc)) from exc
    @app.get("/api/media/durable/pilot")
    def pilot_status(req:Request):
        require_auth(req);store.reap()
        with native.r.db() as db:
            return {"items":[dict(zip(("asset_id","revision","state"),r)) for r in
                            db.execute("SELECT asset,revision,state FROM durable_pilot")]}
    @app.post("/api/media/durable/pilot")
    def nominate(req:Request,body:PilotRequest):
        require_auth(req);return store.nominate(body.asset_id,body.revision)
    @app.post("/api/media/durable/prepare-prefix")
    def prepare_prefix(req:Request,body:PilotRequest):
        require_auth(req)
        if not store.lookup(body.asset_id,body.revision):
            raise HTTPException(404,"Durable representation unavailable")
        broker=native.browser_previews
        return {"scheduled":broker.schedule_durable_prefix(body.asset_id,body.revision)}
    @app.get("/api/media/durable/local-status")
    def local_status(req:Request):
        require_auth(req)
        with native.r.db() as db:
            counts=dict(db.execute("""SELECT state,count(*) FROM durable_pilot
                WHERE kind='local_queue' GROUP BY state"""))
            scans=db.execute("SELECT count(*) FROM durable_local_scan").fetchone()[0]
        return {"enabled":os.getenv("BLACKBOX_LOCAL_MATERIALIZATION")=="1",
                "network_allowed":False,"queue_states":counts,"scan_agents":scans,
                "storage":store.usage()}
    @app.post("/api/media/durable/local-pilot")
    def local_pilot(req:Request,body:dict):
        require_auth(req)
        if set(body)!={'limit'}:raise HTTPException(422,"Expected a bounded limit")
        return store.enqueue_local_pilot(body['limit'])
    @app.post("/api/media/agent/durable/claim")
    def claim(req:Request):
        return {"job":store.claim(native.authenticate(req))}
    @app.post("/api/media/agent/jobs/{key}/durable-offer")
    def indexed_offer(req:Request,key:str):
        agent=native.authenticate(req)
        context=store.indexed_source(agent,key)
        if not context:return {}
        asset,rev,_=context
        return {"token":store.claim_indexed(agent,asset,rev,key)}
    @app.post("/api/media/agent/durable/cleanup")
    def cleanup(req:Request):
        return {"tokens":store.cleanup_tokens(native.authenticate(req))}
    @app.post("/api/media/agent/durable/{token}/release")
    def release(req:Request,token:str):
        return store.release_buffer(agent_token(req,token),token)
    @app.post("/api/media/agent/durable/{token}/cloud-start")
    def cloud_start(req:Request,token:str):
        return store.cloud.begin(agent_token(req,token),token)
    @app.post("/api/media/agent/durable/{token}/local-probe")
    def local_probe(req:Request,token:str,body:dict):
        agent=agent_token(req,token)
        if set(body)!={"local"}:raise HTTPException(422,"Invalid local probe")
        try:return store.cloud.local_result(agent,token,body["local"])
        except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    @app.post("/api/media/agent/durable/{token}/prepare")
    def prepare(req:Request,token:str):
        return store.prepare(agent_token(req,token),token)
    @app.post("/api/media/agent/durable/{token}/active")
    def active(req:Request,token:str):
        agent=agent_token(req,token)
        try:store.grant(agent,token);return {"active":True}
        except HTTPException:return {"active":False}
    @app.post("/api/media/agent/durable/{token}/start")
    def start(req:Request,token:str,body:dict):
        agent=agent_token(req,token)
        size=body.get("size")
        if type(size) is not int:raise HTTPException(422)
        return store.start(agent,token,size)
    @app.patch("/api/media/agent/durable/{token}/chunk")
    async def chunk(req:Request,token:str):
        agent=agent_token(req,token)
        try:offset=int(req.headers["upload-offset"])
        except (KeyError,ValueError):raise HTTPException(422)
        data=bytearray()
        async for part in req.stream():
            if len(data)+len(part)>CHUNK:raise HTTPException(413)
            data.extend(part)
        return {"offset":store.chunk(agent,token,offset,data)}
    @app.post("/api/media/agent/durable/{token}/finish")
    def finish(req:Request,token:str):
        return store.finish(agent_token(req,token),token)
    @app.post("/api/media/agent/durable/{token}/abort")
    def abort(req:Request,token:str,body:DurableAbort|None=None):
        return store.abort(agent_token(req,token),token,cloud_only=bool(body and body.reason=="cloud_only"))
    @app.api_route("/api/media/durable/{asset}/video",methods=["GET","HEAD"])
    def video(req:Request,asset:str,revision:str):
        require_auth(req)
        if not IDENTITY.fullmatch(asset) or len(revision)>200:raise HTTPException(404)
        found=store.lookup(asset,revision)
        if not found:raise HTTPException(404,"Durable representation unavailable")
        if isinstance(found[0],DesktopRepresentation):
            return found[0].response(req)
        return FileResponse(found[0],media_type="video/mp4",headers={"Cache-Control":"private, no-store"})
    @app.delete("/api/media/durable/{asset}")
    def delete(req:Request,asset:str,revision:str):
        require_auth(req);return store.delete(asset,revision)
