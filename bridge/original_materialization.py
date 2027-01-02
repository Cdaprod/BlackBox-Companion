"""Durable staging and publication of owner-requested PhotoKit originals.

The existing durable worker supplies authorized source bytes. This module never
requests PhotoKit access or grants retrieval capacity.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.parse import quote

from fastapi import HTTPException, Request

LIMIT = 1024**3
CHUNK = 2 * 1024**2
SHA = re.compile(r"^[0-9a-f]{64}$")


class OriginalMaterialization:
    def __init__(self, store):
        self.store = store
        self.r = store.r
        self.lock = threading.Lock()
        with self.r.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS original_publications(
                asset TEXT NOT NULL, revision TEXT NOT NULL, token TEXT NOT NULL UNIQUE,
                size INTEGER NOT NULL, offset INTEGER NOT NULL DEFAULT 0,
                digest TEXT, media_type TEXT, source_pointer TEXT, title TEXT, duration REAL,
                state TEXT NOT NULL, due REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                receipt TEXT, compatible INTEGER NOT NULL DEFAULT 0, cleaned INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(asset,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS original_dispatch_probes(
                asset TEXT NOT NULL, revision TEXT NOT NULL, attempted REAL NOT NULL,
                PRIMARY KEY(asset,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS original_recovery_attempts(
                token TEXT PRIMARY KEY, attempts INTEGER NOT NULL, due REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS cloud_materialization_history(
                lease TEXT PRIMARY KEY, record TEXT NOT NULL)""")

    def enabled(self):
        return (os.getenv("BLACKBOX_ORIGINAL_MATERIALIZATION") == "1"
                and os.getenv("BLACKBOX_DESKTOP_PREFER") == "1" and bool(self.store.root))

    def path(self, token):
        if not re.fullmatch(r"[0-9a-f]{48}", token):
            raise HTTPException(404)
        return self.store.root / (".original-" + token)

    def reserved(self):
        with self.r.db() as db:
            return db.execute("""SELECT coalesce(sum(size),0) FROM original_publications
                WHERE state!='published'""").fetchone()[0]

    def needs(self, asset, rev):
        if not self.enabled():
            return False
        with self.r.db() as db:
            return bool(db.execute('SELECT 1 FROM materialization_intents WHERE asset=? AND revision=?',
                                   (asset, rev)).fetchone() and not db.execute(
                'SELECT 1 FROM original_publications WHERE asset=? AND revision=?', (asset, rev)).fetchone())

    def needed(self, agent, token):
        asset, rev = self.store.grant(agent, token)
        with self.r.db() as db:
            intent = db.execute("SELECT 1 FROM materialization_intents WHERE asset=? AND revision=?",
                                (asset, rev)).fetchone()
            staged = db.execute("SELECT state FROM original_publications WHERE asset=? AND revision=?",
                                (asset, rev)).fetchone()
        return {"required": bool(self.enabled() and intent and not staged)}

    def dispatch(self):
        """Feed the existing local/cloud worker; never start an acquisition here."""
        local_enabled = os.getenv("BLACKBOX_LOCAL_MATERIALIZATION") == "1"
        queue_enabled = os.getenv("BLACKBOX_LOCAL_QUEUE_CONSUMER") == "1"
        if not self.enabled() or not (local_enabled or queue_enabled):
            return
        try:
            from .desktop_representations import DesktopStore
        except ImportError:
            from desktop_representations import DesktopStore
        with self.r.db() as db:
            if not db.execute('''SELECT 1 FROM materialization_intents i LEFT JOIN original_publications o
                ON o.asset=i.asset AND o.revision=i.revision WHERE o.asset IS NULL LIMIT 1''').fetchone():
                return
        remote = DesktopStore.configured()
        if not remote:
            return
        try:
            capacity = remote.capacity()
            usage=self.store.usage()
            if (type(capacity.get("available_bytes")) is not int or type(capacity.get("used_bytes")) is not int
                or capacity["available_bytes"] < LIMIT or usage["available_bytes"] < LIMIT
                or usage["used_bytes"]+usage["reserved_bytes"]+capacity["used_bytes"]+2*LIMIT>self.store.ceiling):
                return
        except HTTPException:
            return
        with self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not queue_enabled and not db.execute("SELECT enabled FROM durable_local_control WHERE id=1").fetchone()[0]:
                return
            rows = db.execute("""SELECT i.asset,i.revision,n.agent_id FROM materialization_intents i
                JOIN media_assets a ON a.id=i.asset AND a.revision=i.revision
                JOIN native_assets n ON n.asset_id=a.id
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                LEFT JOIN asset_scopes s ON s.asset_id=a.id
                LEFT JOIN original_publications o ON o.asset=i.asset AND o.revision=i.revision
                LEFT JOIN durable_pilot p ON p.asset=i.asset AND p.revision=i.revision
                LEFT JOIN original_dispatch_probes q ON q.asset=i.asset AND q.revision=i.revision
                WHERE a.source='apple_photos' AND json_extract(n.payload,'$.revision')=a.revision
                AND json_extract(n.payload,'$.media_type')='video' AND o.asset IS NULL
                AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
                AND q.asset IS NULL AND (p.asset IS NULL OR p.state='complete'
                  OR (p.kind='local_queue' AND p.state IN ('failed','expired','interrupted','source_unavailable')))
                AND NOT EXISTS(SELECT 1 FROM acquisition_leases l WHERE l.asset=i.asset
                    AND l.revision=i.revision AND l.state IN ('active','retained'))
                ORDER BY i.priority DESC,i.created LIMIT 32""").fetchall()
            for asset, rev, owner in rows:
                # Keep the previous job evidence and its ledger intact. Only a
                # verified, finished job may leave the live scheduler table.
                old = db.execute("""SELECT * FROM cloud_materialization_jobs
                    WHERE asset=? AND revision=?""", (asset, rev)).fetchone()
                if old:
                    if old[6] != "verified" or old[5] == 0:
                        continue
                    db.execute("INSERT OR IGNORE INTO cloud_materialization_history VALUES(?,?)",
                               (old[4], json.dumps(list(old))))
                    db.execute("DELETE FROM cloud_materialization_jobs WHERE asset=? AND revision=?",
                               (asset, rev))
                db.execute("INSERT INTO original_dispatch_probes VALUES(?,?,?)",(asset,rev,time.time()))
                db.execute("""INSERT INTO durable_pilot(asset,revision,state,agent,kind)
                    VALUES(?,?,'pending',?,'local_queue')
                    ON CONFLICT(asset,revision) DO UPDATE SET state='pending',agent=excluded.agent,
                    token=NULL,expires=NULL,source_job=NULL,kind='local_queue'""", (asset, rev, owner))

    def resume(self, agent, token):
        # Only the same paired agent may resume bytes it already staged. This
        # never issues a PhotoKit/network grant.
        with self.store.lock, self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT p.asset,p.revision,json_extract(n.payload,'$.duration')
                FROM durable_pilot p JOIN native_assets n ON n.asset_id=p.asset AND n.agent_id=p.agent
                JOIN media_agents g ON g.id=p.agent AND g.revoked=0
                WHERE p.token=? AND p.agent=? AND json_extract(n.payload,'$.revision')=p.revision''',
                (token, agent)).fetchone()
            if not row or not self.enabled() or not self.store.current(row[0],row[1],agent):
                raise HTTPException(410, 'Source revision unavailable')
            if not self.r.native.retrieval.can_access(row[0], 'personal_mcp'):
                raise HTTPException(403, 'Source access revoked')
            if not db.execute('SELECT 1 FROM materialization_intents WHERE asset=? AND revision=?',
                              row[:2]).fetchone():
                raise HTTPException(403, 'Materialization intent required')
            staged = db.execute('SELECT state,compatible FROM original_publications WHERE token=?', (token,)).fetchone()
            if staged and staged[0] != 'uploading' and (staged[1] or self.store.lookup(row[0], row[1])):
                return {'state':'complete'}
            attempt=db.execute('SELECT attempts,due FROM original_recovery_attempts WHERE token=?',(token,)).fetchone()
            now=time.time()
            if attempt and (attempt[0]>=5 or attempt[1]>now):
                raise HTTPException(429, 'Original recovery is deferred')
            count=(attempt[0] if attempt else 0)+1
            db.execute('INSERT OR REPLACE INTO original_recovery_attempts VALUES(?,?,?)',
                       (token,count,now+min(3600,60*2**count)))
            db.execute("""UPDATE durable_pilot SET state='claimed',kind='local_queue',source_job=NULL,
                expires=? WHERE token=? AND agent=?""", (time.time()+900, token, agent))
            return {'state':'resume', 'duration':row[2]}

    def start(self, agent, token, size):
        if not self.enabled() or type(size) is not int or not 0 < size <= LIMIT:
            raise HTTPException(413, "Original exceeds the qualified limit")
        asset, rev = self.store.grant(agent, token)
        with self.store.lock:
            available=self.store.usage()["available_bytes"]
            with self.r.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM materialization_intents WHERE asset=? AND revision=?",
                                  (asset, rev)).fetchone():
                    raise HTTPException(403, "Materialization intent required")
                row = db.execute("SELECT token,size,offset,state FROM original_publications WHERE asset=? AND revision=?",
                                 (asset, rev)).fetchone()
                if row:
                    if row[0] != token or row[1] != size:
                        raise HTTPException(409, "Original already staged or owned")
                    return {"offset": row[2], "complete": row[3] != "uploading"}
                # usage includes previously reserved originals, not just files.
                if available < size:
                    raise HTTPException(507, "Original staging capacity unavailable")
                path = self.path(token)
                try:
                    with path.open("xb") as f:
                        os.chmod(path, 0o600)
                        f.flush()
                        os.fsync(f.fileno())
                except FileExistsError:
                    raise HTTPException(409, "Original staging recovery required")
                db.execute("""INSERT INTO original_publications(asset,revision,token,size,state)
                    VALUES(?,?,?,?,'uploading')""", (asset, rev, token, size))
                return {"offset": 0, "complete": False}

    def chunk(self, agent, token, offset, data):
        asset, rev = self.store.grant(agent, token)
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT size,offset,state FROM original_publications
                WHERE asset=? AND revision=? AND token=?""", (asset, rev, token)).fetchone()
            if not row or row[2] != "uploading" or not 0 < len(data) <= CHUNK:
                raise HTTPException(409, "No active original upload")
            path = self.path(token)
            if path.is_symlink():
                raise HTTPException(409, "Unsafe original staging")
            with path.open("r+b") as f:
                # Recover a write that reached disk before the database commit.
                f.seek(0, 2)
                if f.tell() < row[1] or f.tell() > row[0]:
                    raise HTTPException(409, "Invalid original staging length")
                if f.tell() > row[1]:
                    f.truncate(row[1])
                if offset != row[1] or offset + len(data) > row[0]:
                    raise HTTPException(409, "Invalid original offset")
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            db.execute("UPDATE original_publications SET offset=? WHERE token=?",
                       (offset+len(data), token))
            return {"offset": offset+len(data)}

    def finish(self, agent, token):
        asset, rev = self.store.grant(agent, token)
        with self.store.lock:
            with self.r.db() as db:
                row = db.execute("SELECT size,offset,state FROM original_publications WHERE token=?",
                                 (token,)).fetchone()
                source = db.execute("""SELECT n.local_id,a.filename,json_extract(n.payload,'$.duration')
                    FROM native_assets n JOIN media_assets a ON a.id=n.asset_id
                    WHERE n.asset_id=? AND n.agent_id=? AND a.revision=?""", (asset, agent, rev)).fetchone()
            if not row or not source or row[0] != row[1] or row[2] != "uploading":
                raise HTTPException(409, "Incomplete original")
            path = self.path(token)
            if path.is_symlink() or path.stat().st_size != row[0]:
                raise HTTPException(409, "Invalid original staging")
            digest = hashlib.sha256()
            with path.open("rb") as f:
                header = f.read(12)
                f.seek(0)
                for block in iter(lambda: f.read(CHUNK), b""):
                    digest.update(block)
            # Reject unsupported containers instead of labelling arbitrary bytes.
            if len(header) < 12 or header[4:8] != b"ftyp":
                raise HTTPException(422, "Unsupported original container")
            media_type = "video/quicktime" if header[8:12] == b"qt  " else "video/mp4"
            try:
                probe = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                    "-show_streams", "-show_format", "-of", "json", str(path)],
                    capture_output=True, check=True, timeout=30)
                info = json.loads(probe.stdout)
                video = next(s for s in info["streams"] if s["codec_type"] == "video")
                duration = float(video.get("duration") or info["format"]["duration"])
                audio=[s for s in info['streams'] if s['codec_type']=='audio']
                compatible=(media_type=='video/mp4' and video.get('codec_name')=='h264'
                    and video.get('pix_fmt')=='yuv420p' and video.get('codec_tag_string')=='avc1'
                    and max(video['width'],video['height'])<=1920
                    and int(video.get('level') or 999)<=42
                    and all(s.get('codec_name')=='aac' and s.get('channels',99)<=2 for s in audio))
                if compatible:
                    try:from .durable_representations import fast_start_boxes,identity
                    except ImportError:from durable_representations import fast_start_boxes,identity
                    compatible=fast_start_boxes(path) and not (self.store.root/identity(asset,rev)).exists()
                if not abs(duration-float(source[2])) <= max(0.5, float(source[2])*.001):
                    raise ValueError("Duration mismatch")
            except (ValueError, KeyError, StopIteration, subprocess.SubprocessError) as exc:
                raise HTTPException(422, "Original validation failed") from exc
            with self.r.db() as db:
                db.execute("""UPDATE original_publications SET digest=?,media_type=?,source_pointer=?,
                    title=?,duration=?,compatible=?,state='staged',due=? WHERE token=?""",
                    (digest.hexdigest(), media_type, source[0], source[1], duration, int(compatible), time.time(), token))
            ready = bool(compatible or self.store.lookup(asset, rev))
            if ready:
                with self.r.db() as db:
                    db.execute("UPDATE durable_pilot SET state='complete' WHERE token=?", (token,))
                    db.execute("""UPDATE cloud_materialization_jobs SET state='staged',updated=?
                        WHERE token=? AND state='claimed'""", (time.time(), token))
            return {"staged": True, "playback_ready": ready}

    def schedule(self):
        if not self.enabled() or not self.lock.acquire(blocking=False):
            return
        def run():
            try:
                self.publish_one()
            finally:
                self.lock.release()
        threading.Thread(target=run, daemon=True, name="original-publication").start()

    def publish_original_manifest(self, folder, manifest, store_id):
        # Publish the immutable reference only after the desktop receipt exists.
        import secrets
        from pathlib import Path
        try:from .durable_representations import sync_dir
        except ImportError:from durable_representations import sync_dir
        stage=self.store.root/('.original-manifest-'+secrets.token_hex(12))
        stage.mkdir(mode=0o700)
        try:
            records={'manifest.json':manifest,'desktop.json':{'store_id':store_id,
                'digest':manifest['digest'],'size':manifest['size'],'kind':'original'}}
            for name,value in records.items():
                with (stage/name).open('x') as f:
                    os.chmod(f.name,0o600);json.dump(value,f,separators=(',',':'));f.flush();os.fsync(f.fileno())
            sync_dir(stage)
            if folder.exists():raise ValueError('Playback destination changed')
            os.rename(stage,folder);sync_dir(self.store.root)
        finally:
            if stage.exists():
                import shutil
                shutil.rmtree(stage)

    def publish_one(self):
        try:
            from .desktop_representations import DesktopStore
            from .durable_representations import identity
        except ImportError:
            from desktop_representations import DesktopStore
            from durable_representations import identity
        remote = DesktopStore.configured()
        if not remote:
            return
        with self.r.db() as db:
            row = db.execute("""SELECT asset,revision,token,size,digest,media_type,source_pointer,title,duration,compatible
                FROM original_publications WHERE state='staged' AND due<=? ORDER BY due LIMIT 1""",
                (time.time(),)).fetchone()
        if not row:
            # A crash after committing the receipt may leave our staging file.
            with self.r.db() as db:
                done=db.execute("SELECT token,size,digest FROM original_publications WHERE state='published' AND cleaned=0").fetchall()
            for token,size,digest in done:
                path=self.path(token)
                if path.is_file() and not path.is_symlink() and path.stat().st_size==size:
                    h=hashlib.sha256()
                    with path.open('rb') as f:
                        for block in iter(lambda:f.read(CHUNK),b''):h.update(block)
                    if h.hexdigest()!=digest:continue
                    path.unlink()
                elif path.exists():
                    continue
                with self.r.db() as db:
                    db.execute('UPDATE original_publications SET cleaned=1 WHERE token=?',(token,))
            return
        asset, rev, token, size, digest, media_type, pointer, title, duration, compatible = row
        try:
            if not self.store.current(asset, rev) or not self.r.native.retrieval.can_access(asset, "personal_mcp"):
                raise ValueError("Access changed")
            folder = self.store.root / identity(asset, rev)
            marker = folder / "desktop.json"
            if folder.is_symlink() or marker.is_symlink():
                raise ValueError('Unsafe playback path')
            use_original=bool(compatible and (not folder.exists() or
                (marker.is_file() and json.loads((folder/'manifest.json').read_bytes()).get('encoder')=='source-compatible-v1')))
            if not marker.is_file() and not use_original:
                found = self.store.lookup(asset, rev)
                if found and (folder / 'video.mp4').is_file():
                    # Reuse the existing publisher without making its cleanup
                    # eligible to remove a previously retained local copy.
                    with self.r.db() as db:
                        db.execute("""INSERT INTO desktop_publications(asset,revision,job,state,due)
                            VALUES(?,?,'existing','pending',?) ON CONFLICT(asset,revision) DO NOTHING""",
                            (asset,rev,time.time()))
                raise OSError('Playback publication pending')
            location = json.loads(marker.read_bytes()) if marker.is_file() else None
            if location and location.get("store_id") != remote.identity:
                raise ValueError("Desktop identity changed")
            path = self.path(token)
            if path.is_symlink() or path.stat().st_size != size or not SHA.fullmatch(digest):
                raise ValueError("Invalid original staging")
            h = hashlib.sha256()
            with path.open("rb") as f:
                for block in iter(lambda: f.read(CHUNK), b""):
                    h.update(block)
            if h.hexdigest() != digest:
                raise ValueError("Original digest changed")
            capacity=remote.capacity()
            status = remote._json("/original-uploads/" + digest, write=True)
            offset = status.get("offset")
            if type(offset) is not int or not 0 <= offset <= size:
                raise ValueError("Invalid original upload offset")
            usage=self.store.usage();remaining=size-offset
            if (type(capacity.get("used_bytes")) is not int or type(capacity.get("available_bytes")) is not int
                or remaining+4096>capacity["available_bytes"]
                or usage["used_bytes"]+usage["reserved_bytes"]+capacity["used_bytes"]+remaining+4096>self.store.ceiling):
                raise ValueError("Original publication capacity reached")
            with path.open("rb") as f:
                f.seek(offset)
                while offset < size:
                    block = f.read(min(CHUNK, size-offset))
                    if not block:
                        raise OSError("Incomplete original")
                    result = remote._json("/original-uploads/" + digest, method="PUT", data=block,
                        write=True, headers={"Upload-Offset": str(offset), "Upload-Length": str(size),
                                             "Content-Length": str(len(block))})
                    offset += len(block)
                    if result.get("offset") != offset:
                        raise ValueError("Invalid original upload acknowledgement")
            # Verify the full authenticated object before committing provenance.
            with remote._request("/originals/" + digest,
                                 headers={"Range": f"bytes=0-{size-1}"}) as response:
                if (response.status != 206 or response.headers.get("ETag") != '"' + digest + '"'
                    or response.headers.get("X-BlackBox-Store-ID") != remote.identity
                    or response.headers.get("Content-Range") != f"bytes 0-{size-1}/{size}"):
                    raise ValueError("Invalid original range")
                check = hashlib.sha256()
                for block in iter(lambda: response.read(CHUNK), b""):
                    check.update(block)
                if check.hexdigest() != digest:
                    raise ValueError("Original integrity mismatch")
            if use_original:
                manifest={'asset':asset,'revision':rev,'digest':digest,'size':size,
                    'profile':'standard','encoder':'source-compatible-v1','duration':duration,
                    'source_duration':duration,'source_pointer':{'provider':'apple_photos',
                    'locator':pointer,'asset_id':asset,'revision':rev}}
                with self.r.db() as db:
                    if db.execute('SELECT 1 FROM cloud_materialization_jobs WHERE token=?',(token,)).fetchone():
                        manifest['cloud_job']=token
            else:
                manifest = json.loads((folder / 'manifest.json').read_bytes())
                if (manifest.get('asset') != asset or manifest.get('revision') != rev
                    or manifest.get('digest') != location.get('digest')
                    or manifest.get('size') != location.get('size')):
                    raise ValueError('Playback identity changed')
            payload = {"source": "apple_photos", "source_pointer": pointer, "title": title,
                "duration_seconds": duration,
                "original": {"digest": digest, "size": size, "media_type": media_type},
                "playback": {"kind": "original" if use_original else "canonical", "digest": manifest["digest"],
                    "size": manifest["size"], "profile": manifest["profile"], "encoder": manifest["encoder"]}}
            route = "/materializations/" + asset + "/" + quote(rev, safe="")
            # If a receipt already exists, compare rather than overwrite it.
            response = remote._request(route, missing_ok=True)
            if response is not None:
                with response:
                    existing = json.loads(response.read(65536))
            else:
                existing = None
            if existing:
                receipt = existing.get("receipt", {})
                if any(receipt.get(k) != v for k, v in payload.items()):
                    raise ValueError("Existing materialization differs")
                result = existing
            else:
                with self.r.db() as db:
                    prior=db.execute('''SELECT receipt FROM original_publications WHERE asset=?
                        AND revision!=? AND state='published' ORDER BY due DESC LIMIT 1''',(asset,rev)).fetchone()
                headers={"Content-Type": "application/json"}
                if prior and SHA.fullmatch(prior[0] or ''):
                    headers['If-Match']='"'+prior[0]+'"'
                with remote._request(route, method="PUT", write=True,
                        data=json.dumps(payload, separators=(",", ":")).encode(), headers=headers) as response:
                    result = json.loads(response.read(65536))
            receipt=result.get('receipt',{})
            if not isinstance(receipt,dict) or any(receipt.get(k)!=v for k,v in payload.items()):
                raise ValueError('Publication receipt does not match source')
            if (receipt.get('asset_id') != asset or receipt.get('revision') != rev
                or receipt.get('store_id') != remote.identity):
                raise ValueError('Publication receipt identity differs')
            receipt_hash=hashlib.sha256(json.dumps(receipt,sort_keys=True,separators=(',',':'),
                                                   ensure_ascii=True).encode()).hexdigest()
            if result.get('receipt_sha256') != receipt_hash:
                raise ValueError('Invalid publication receipt digest')
            if use_original and not folder.exists():
                self.publish_original_manifest(folder,manifest,remote.identity)
            with self.r.db() as db:
                db.execute("""UPDATE original_publications SET state='published',receipt=?
                    WHERE token=? AND state='staged'""", (result["receipt_sha256"], token))
            # Remove only this verified, newly staged copy, never a Photos original.
            path.unlink(missing_ok=True)
            with self.r.db() as db:
                db.execute('UPDATE original_publications SET cleaned=1 WHERE token=?',(token,))
        except (HTTPException, OSError, ValueError, KeyError, TypeError):
            with self.r.db() as db:
                db.execute("""UPDATE original_publications SET attempts=attempts+1,due=?
                    WHERE token=? AND state='staged'""", (time.time()+300, token))


def install(app, store, native, agent_token):
    service = OriginalMaterialization(store)
    @app.post("/api/media/agent/durable/{token}/original/needed")
    def needed(req: Request, token: str):
        return service.needed(agent_token(req, token), token)
    @app.post("/api/media/agent/durable/{token}/original/resume")
    def resume(req: Request, token: str):
        return service.resume(agent_token(req, token), token)
    @app.post("/api/media/agent/durable/{token}/original/start")
    def start(req: Request, token: str, body: dict):
        return service.start(agent_token(req, token), token, body.get("size"))
    @app.patch("/api/media/agent/durable/{token}/original/chunk")
    async def chunk(req: Request, token: str):
        agent = agent_token(req, token)
        try:
            offset = int(req.headers["upload-offset"])
        except (KeyError, ValueError):
            raise HTTPException(422)
        data = bytearray()
        async for part in req.stream():
            if len(data)+len(part) > CHUNK:
                raise HTTPException(413)
            data.extend(part)
        return service.chunk(agent, token, offset, data)
    @app.post("/api/media/agent/durable/{token}/original/finish")
    def finish(req: Request, token: str):
        return service.finish(agent_token(req, token), token)
    return service
