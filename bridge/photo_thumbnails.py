"""Provider-backed thumbnail delivery, independent of media analysis.

Originals are never persisted here. Small validated derivatives are memory-only
by default; the explicit private disk budget enables a rebuildable cache.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from threading import RLock
import base64
import secrets
import hashlib
import json
import os
import sqlite3
import time
import subprocess
from contextlib import ExitStack

from PIL import Image


@dataclass
class _Request:
    asset_id: str
    revision: str
    agent: str
    local_id: str
    created: float
    state: str = "queued"
    lease: str | None = None
    lease_until: float = 0
    attempts: int = 0
    last_demand: float = 0


def poster_dimensions(data):
    with Image.open(BytesIO(data)) as image:
        return image.size


class PhotoThumbnailBroker:
    """Bounded single-flight queue and memory-only revision-scoped LRU.

    One request per (agent, asset, revision); one claimed batch at a time per
    native agent. The only persistent source of truth remains PhotoKit.
    """

    def __init__(self, *, budget: int = 48_000_000, ttl: float = 900, max_pending: int = 384):
        self.lock = RLock()
        self.budget = budget
        self.ttl = ttl
        self.max_pending = max_pending
        self.requests: dict[tuple[str, str, str], _Request] = {}
        self.images: OrderedDict[tuple[str, str, str], tuple[float, bytes]] = OrderedDict()
        self.misses: dict[tuple[str, str, str], float] = {}
        # Aggregate, in-memory liveness telemetry; never retain/emit source IDs.
        self.claim_calls=0
        self.claim_last_at=None
        self.items_claimed=0

    def _prune(self, now: float):
        for key, until in list(self.misses.items()):
            if until <= now:
                self.misses.pop(key, None)
        for key, (when, frame) in list(self.images.items()):
            if now - when > self.ttl or (now-when>60 and max(poster_dimensions(frame))<640):
                self.images.pop(key, None)
        for key, entry in list(self.requests.items()):
            if entry.state == "claimed" and entry.lease_until < now:
                if entry.attempts < 2:
                    entry.state = "queued"
                    entry.lease = None
                else:
                    self.requests.pop(key, None)
            elif entry.state == 'queued' and entry.last_demand and now-entry.last_demand>18:
                self.requests.pop(key,None)
            elif now - entry.created > 240:
                self.requests.pop(key, None)

    def request(self, *, agent: str, asset_id: str, revision: str, local_id: str) -> dict:
        now = time.monotonic()
        key = (agent, asset_id, revision)
        with self.lock:
            self._prune(now)
            cached = self.images.get(key)
            if cached is not None:
                self.images.move_to_end(key)
                width,height=poster_dimensions(cached[1])
                return {"state": "ready", "width":width,"height":height,"quality":"retina" if max(width,height)>=640 else "limited", "jpeg": base64.b64encode(cached[1]).decode("ascii"),
                        "source": "photokit_thumbnail", "continuous_video": False}
            if key in self.requests:
                self.requests[key].last_demand=now
                return {"state": self.requests[key].state, "retry_after": 3}
            if key in self.misses:
                return {"state": "not_local", "retry_after": 45}
            if len(self.requests) >= self.max_pending:
                return {"state": "capacity", "retry_after": 10}
            self.requests[key] = _Request(asset_id, revision, agent, local_id, now, last_demand=now)
            return {"state": "queued", "retry_after": 3}

    def claim(self, agent: str, limit: int = 8) -> dict:
        now = time.monotonic()
        with self.lock:
            self._prune(now)
            self.claim_calls+=1
            self.claim_last_at=now
            if any(x.agent == agent and x.state == "claimed" for x in self.requests.values()):
                return {"items": []}
            items = []
            for request in sorted(self.requests.values(),key=lambda r:r.created):
                if request.agent != agent or request.state != "queued":
                    continue
                request.lease = secrets.token_urlsafe(24)
                request.lease_until = now + 45
                request.state = "claimed"
                request.attempts += 1
                items.append({
                    "key": request.lease,
                    "asset_id": request.asset_id,
                    "local_identifier": request.local_id,
                    "revision": request.revision,
                })
                if len(items) >= limit:
                    break
            self.items_claimed+=len(items)
            return {"items": items}

    def complete(self, agent: str, items: list[dict], validate_source, persist=None, unavailable=None) -> dict:
        if len(items) > 8:
            raise ValueError("Thumbnail batch exceeds bounded capacity")
        now = time.monotonic()
        accepted = 0; prepared=[]; missing=[]
        with self.lock:
            self._prune(now)
            for result in items:
                key = (agent, result["asset_id"], result["revision"])
                pending = self.requests.get(key)
                if (pending is None or pending.state != "claimed" or
                        pending.lease != result["key"] or pending.lease_until < now or
                        not validate_source(agent, pending)):
                    continue
                # Missing local Photos representation is not fabricated as a poster.
                jpeg = result.get("jpeg")
                self.requests.pop(key, None)
                if not jpeg:
                    # Local-only PhotoKit failure is a negative cache hit, not
                    # an invitation to endlessly resubmit another source job.
                    self.misses[key] = now + 90
                    missing.append(key)
                    continue
                try:
                    raw = base64.b64decode(jpeg, validate=True)
                    if len(raw) > 500_000 or len(raw) < 100 or not raw.startswith(b"\xff\xd8"):
                        continue
                    with Image.open(BytesIO(raw)) as decoded:
                        if decoded.format != "JPEG" or max(decoded.size) > 1024:
                            continue
                        decoded.verify()
                except (ValueError, OSError, TypeError):
                    continue
                self.misses.pop(key, None)
                self.images.pop(key, None)
                self.images[key] = (now, raw)
                accepted += 1
                prepared.append((agent,result['asset_id'],result['revision'],raw))
            total = sum(len(frame) for _, frame in self.images.values())
            while self.images and total > self.budget:
                _, (_, old) = self.images.popitem(last=False)
                total -= len(old)
        if unavailable:
            for args in missing:
                try:unavailable(*args)
                except (ValueError,OSError,sqlite3.Error):pass
        stored=0
        if persist:
            for args in prepared:
                try:stored+=bool(persist(*args))
                except (ValueError,OSError,sqlite3.Error):pass
        return {"accepted": accepted, "stored_on_disk": bool(stored)}

    def revoke(self, agent: str):
        with self.lock:
            for key in list(self.images):
                if key[0] == agent:
                    self.images.pop(key, None)
            for key in list(self.misses):
                if key[0] == agent:
                    self.misses.pop(key, None)
            for key in list(self.requests):
                if key[0] == agent:
                    self.requests.pop(key, None)


# Shared media presentation contract. Source adapters are selected by registered
# catalog identity, never by an arbitrary client-supplied URL or filesystem path.
class MediaProvider:
    name = 'abstract'
    capabilities=()
    def metadata(self,asset_id,runtime):
        return runtime.get(asset_id)

    def open(self,asset_id,runtime):
        raise ValueError('Provider does not expose a verified continuous stream')

    async def thumbnail(self, asset, runtime):
        raise NotImplementedError


def canonical_poster(runtime, asset_id, revision):
    """Extract one bounded frame from a verified derivative; never acquire a source."""
    store=getattr(getattr(runtime,'native',None),'durable',None)
    if not store:return None
    try:
        found=store.lookup(asset_id,revision)
        if not found:return None
        media,_=found
        with ExitStack() as stack:
            if hasattr(media,'encoder_gateway'):
                source=stack.enter_context(media.encoder_gateway())
                fds=()
            else:
                fd=os.open(media,os.O_RDONLY|os.O_NOFOLLOW)
                stack.callback(os.close,fd)
                source='/dev/fd/'+str(fd);fds=(fd,)
            result=subprocess.run(['ffmpeg','-nostdin','-v','error','-threads','1','-ss','0','-i',source,
                '-frames:v','1','-vf',"scale='min(640,iw)':'min(640,ih)':force_original_aspect_ratio=decrease",
                '-an','-c:v','mjpeg','-f','image2pipe','pipe:1'],
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,pass_fds=fds,timeout=12,check=True)
        data=result.stdout
        if not data or len(data)>500_000 or not store.current(asset_id,revision):return None
        with Image.open(BytesIO(data)) as image:
            if image.format!='JPEG' or max(image.size)>640:return None
            image.verify()
        return data
    except (OSError,ValueError,subprocess.SubprocessError):return None


class PhotoKitProvider(MediaProvider):
    name = 'apple_photos'
    capabilities=('native_discovery','metadata','local_thumbnail','native_playback','persistent_change_history')

    async def thumbnail(self,asset,runtime):
        import asyncio
        return await asyncio.to_thread(self.read,asset,runtime,True)

    def read(self,asset,runtime,admit=False):
        source=asset.get('_photo_source')
        if not source:return None,'authorization_required'
        managed=False
        prepared=getattr(runtime.native,'prepared',None)
        if prepared:
            saved=prepared.lookup(asset['asset_id'],asset['revision'],'poster',source[0])
            if saved:return saved,'ready'
            # A prepared poster miss must not hide an already validated transient poster.
            managed=prepared.managed(asset['asset_id'],asset['revision'])
        broker=runtime.native.thumbnails
        key=(source[0],asset['asset_id'],asset['revision'])
        with broker.lock:
            broker._prune(time.monotonic())
            cached=broker.images.get(key)
            if cached:
                broker.images.move_to_end(key)
                data=cached[1]
            else:data=None
        disk=runtime.presentation.disk
        if data:
            if disk:disk.write(source[0],asset,data)
            return data,'ready'
        if disk:
            cached=disk.read(source[0],asset)
            if cached:return cached,'ready'
        # Reuse the same current-revision sampled evidence as the Assets cards.
        # This is a read-only fallback, never an inference or download request.
        if asset.get('media_type') != 'image':
            previews=getattr(getattr(runtime.native,'perception',None),'previews',None)
            if previews:
                frames=previews.get(asset['asset_id'],asset['revision'],0,86400)
                if frames:
                    raw=frames[0].get('jpeg')
                    try:
                        if raw and len(raw)<=500_000 and max(poster_dimensions(raw))<=1024:
                            return raw,'ready'
                    except (ValueError,OSError,TypeError):
                        pass
        if not admit:return None,prepared.state(asset['asset_id'],asset['revision'],'poster') if managed else 'missing'
        if managed:
            state=prepared.request_visible_poster(source[0],asset['asset_id'],asset['revision'],source[1])
            if state=='ready':
                saved=prepared.lookup(asset['asset_id'],asset['revision'],'poster',source[0])
                if saved:return saved,'ready'
                with broker.lock:
                    cached=broker.images.get(key)
                    if cached:return cached[1],'ready'
            return None,state
        if time.time()-source[2]>120:return None,'agent_offline'
        result=broker.request(agent=source[0],asset_id=asset['asset_id'],revision=asset['revision'],local_id=source[1])
        if result.get('jpeg'):
            data=base64.b64decode(result['jpeg'])
            if disk:disk.write(source[0],asset,data)
            return data,'ready'
        return None,result['state']


class FilesystemProvider(MediaProvider):
    name = 'filesystem'
    capabilities=('registered_metadata','thumbnail','read','seek','range_stream')
    def open(self,asset_id,runtime):
        return runtime.resolve(asset_id)
    async def thumbnail(self, asset, runtime):
        # Mounted SMB/NFS/NAS paths use the existing read-only root resolver.
        import asyncio
        try:
            current,path=await asyncio.to_thread(self.open,asset['asset_id'],runtime)
            if current['revision']!=asset['revision']:return None,'source_changed'
            data=await runtime.pipe(['ffmpeg','-nostdin','-v','error','-threads','1','-ss','0','-i',str(path),
                '-frames:v','1','-vf',"scale='min(320,iw)':'min(320,ih)':force_original_aspect_ratio=decrease",
                '-an','-c:v','mjpeg','-f','image2pipe','pipe:1'],500_000,timeout=12)
            again,_=await asyncio.to_thread(self.open,asset['asset_id'],runtime)
            if again['revision']!=asset['revision']:return None,'source_changed'
            with Image.open(BytesIO(data)) as image:
                if image.format!='JPEG' or max(image.size)>320:return None,'unavailable'
                image.verify()
            return data,'ready'
        except (ValueError,OSError,asyncio.TimeoutError):return None,'not_local'


class DerivativeCache:
    """Optional bounded private derivative store, not a source of authorization."""
    def __init__(self,path,budget):
        self.path=path
        self.budget=budget
        self.lock=RLock()
        os.makedirs(os.path.dirname(path),mode=0o700,exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS thumbnails(key TEXT PRIMARY KEY,owner TEXT,bytes BLOB,used REAL)')
            db.execute('CREATE INDEX IF NOT EXISTS thumbnail_lru ON thumbnails(used)')
        os.chmod(path,0o600)

    from contextlib import contextmanager
    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path,timeout=3)
        try:
            db.execute('PRAGMA journal_mode=DELETE')
            db.execute('PRAGMA secure_delete=ON')
            with db:yield db
        finally:db.close()

    @staticmethod
    def key(owner,asset):
        return hashlib.sha256(json.dumps([owner,asset['asset_id'],asset['revision'],'poster-retina-v2'],separators=(',',':')).encode()).hexdigest()

    def read(self,owner,asset):
        with self.lock,self.connect() as db:
            row=db.execute('SELECT bytes FROM thumbnails WHERE key=?',(self.key(owner,asset),)).fetchone()
            if row:
                db.execute('UPDATE thumbnails SET used=? WHERE key=?',(time.time(),self.key(owner,asset)))
                return row[0]
        return None

    def write(self,owner,asset,data):
        if not data or len(data)>500_000 or len(data)>self.budget:return
        if not owner.startswith("filesystem:") and max(poster_dimensions(data))<640:return
        with self.lock,self.connect() as db:
            db.execute('INSERT OR REPLACE INTO thumbnails VALUES(?,?,?,?)',(self.key(owner,asset),owner,data,time.time()))
            total=db.execute('SELECT coalesce(sum(length(bytes)),0) FROM thumbnails').fetchone()[0]
            while total>self.budget:
                row=db.execute('SELECT key,length(bytes) FROM thumbnails ORDER BY used,key LIMIT 1').fetchone()
                if not row:break
                db.execute('DELETE FROM thumbnails WHERE key=?',(row[0],));total-=row[1]

    def revoke(self,owner):
        with self.lock,self.connect() as db:db.execute('DELETE FROM thumbnails WHERE owner=?',(owner,))


class MediaPresentation:
    """Bounded provider-neutral thumbnail lane, independent of semantic inference."""
    def __init__(self,runtime):
        import asyncio
        self.runtime=runtime
        self.providers={'apple_photos':PhotoKitProvider(),'filesystem':FilesystemProvider()}
        self.cache=OrderedDict()
        self.tasks={}
        self.slots=asyncio.Semaphore(2)
        self.bytes=0
        self.budget=12_000_000
        self.max_pending=32
        self.misses={}
        budget=max(0,min(int(os.getenv('MEDIA_THUMBNAIL_DISK_BUDGET_BYTES','0')),2*1024**3))
        self.disk=None
        if budget:
            from pathlib import Path
            self.disk=DerivativeCache(str(Path(runtime.inventory.path).parent/'thumbnail-cache.sqlite3'),budget)

    def provider(self,asset):
        if asset['source']=='apple_photos':return self.providers['apple_photos']
        if asset['source'] in self.runtime.sources():return self.providers['filesystem']
        raise ValueError('Unsupported provider')

    def asset_refs(self,ids):
        # One bounded catalog query and one current-source lookup per viewport
        # window. All SQLite and broker-lock work runs outside the event loop.
        if not ids:return {}
        ids=list(dict.fromkeys(ids))
        marks=','.join('?' for _ in ids)
        with self.runtime.db() as db:
            rows=db.execute('SELECT id,source,revision FROM media_assets WHERE id IN ('+marks+')',ids).fetchall()
            assets={row[0]:dict(zip(('asset_id','source','revision'),row)) for row in rows}
            photos=[r[0] for r in rows if r[1]=='apple_photos']
            if photos:
                marks=','.join('?' for _ in photos)
                for aid,agent,local,seen in db.execute("""SELECT n.asset_id,n.agent_id,n.local_id,g.last_seen
                    FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                    JOIN media_assets a ON a.id=n.asset_id AND a.revision=json_extract(n.payload,'$.revision')
                    WHERE n.asset_id IN ("""+marks+") ORDER BY g.last_seen DESC,n.agent_id",photos):
                    assets[aid].setdefault('_photo_source',(agent,local,seen))
        return assets

    def asset_ref(self,asset_id):
        row=self.asset_refs([asset_id]).get(asset_id)
        if not row:raise ValueError('Asset not found')
        return row

    def open(self,asset_id):
        asset=self.asset_ref(asset_id)
        return self.provider(asset).open(asset_id,self.runtime)

    async def get(self,asset_id,revision,asset=None):
        import asyncio
        try:
            if asset is None:asset=await asyncio.to_thread(self.asset_ref,asset_id)
        except (ValueError,KeyError):return None,'not_found'
        if asset['revision']!=revision:return None,'source_changed'
        try:provider=self.provider(asset)
        except ValueError:return None,'unavailable'
        # Check the current grant and existing artwork before considering a
        # bounded frame extraction from an already verified playback copy.
        if provider.name=='apple_photos':
            data,state=await asyncio.to_thread(provider.read,asset,self.runtime,False)
            if data or not asset.get('_photo_source'):return data,state
            key=(asset['source'],asset_id,revision)
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key],'ready'
            if not getattr(getattr(getattr(self.runtime,'native',None),'durable',None),'root',None):
                return await provider.thumbnail(asset,self.runtime)
            miss=('canonical',asset_id,revision)
            if self.misses.get(miss,0)>time.monotonic():
                return await provider.thumbnail(asset,self.runtime)
            if key not in self.tasks:
                if len(self.tasks)>=self.max_pending:return None,'capacity'
                async def photo_work():
                    try:
                        async with self.slots:
                            frame=await asyncio.to_thread(canonical_poster,self.runtime,asset_id,revision)
                        current=await asyncio.to_thread(self.asset_ref,asset_id)
                        if current['revision']!=revision or not current.get('_photo_source') or current['_photo_source'][:2]!=asset['_photo_source'][:2]:return
                        if frame:
                            self.cache[key]=frame;self.bytes+=len(frame)
                            while self.bytes>self.budget or len(self.cache)>2048:
                                _,old=self.cache.popitem(last=False);self.bytes-=len(old)
                        else:
                            now=time.monotonic()
                            self.misses={k:v for k,v in self.misses.items() if v>now}
                            if len(self.misses)>=2048:self.misses.pop(next(iter(self.misses)))
                            self.misses[miss]=now+60
                    except (ValueError,KeyError,OSError):pass
                    finally:self.tasks.pop(key,None)
                self.tasks[key]=asyncio.create_task(photo_work())
            return None,'queued'
        key=(asset['source'],asset_id,revision)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key],'ready'
        if self.disk:
            cached=await asyncio.to_thread(self.disk.read,'filesystem:'+asset['source'],asset)
            if cached:return cached,'ready'
        now=time.monotonic()
        if self.misses.get(key,0)>now:return None,'not_local'
        if key not in self.tasks:
            if len(self.tasks)>=self.max_pending:return None,'capacity'
            async def work():
                try:
                    async with self.slots:
                        data,state=await provider.thumbnail(asset,self.runtime)
                        if data:
                            if self.disk:await asyncio.to_thread(self.disk.write,'filesystem:'+asset['source'],asset,data)
                            self.cache[key]=data;self.bytes+=len(data)
                            while self.bytes>self.budget or len(self.cache)>2048:
                                _,old=self.cache.popitem(last=False);self.bytes-=len(old)
                        else:
                            self.misses={k:v for k,v in self.misses.items() if v>time.monotonic()}
                            if len(self.misses)>=2048:self.misses.pop(next(iter(self.misses)))
                            self.misses[key]=time.monotonic()+90
                finally:self.tasks.pop(key,None)
            self.tasks[key]=asyncio.create_task(work())
        return None,'queued'

    def cached_sync(self,asset,revision):
        if not asset:return None,'not_found'
        if asset['revision']!=revision:return None,'source_changed'
        if asset['source']=='apple_photos':
            data,state=self.providers['apple_photos'].read(asset,self.runtime,False)
            if data:return data,state
            if asset.get('_photo_source'):
                cached=self.cache.get((asset['source'],asset['asset_id'],revision))
                if cached:return cached,'ready'
            return None,state
        if asset['source'] in self.runtime.sources():
            data=self.cache.get((asset['source'],asset['asset_id'],revision))
            if not data and self.disk:data=self.disk.read('filesystem:'+asset['source'],asset)
            if data:return data,'ready'
        return None,'missing'

    async def atlas_tiles(self,refs):
        import asyncio
        # Read existing artwork in a batch; resolve misses through the same
        # authorized path as individual cards, including canonical frame reuse.
        def cached_tiles():
            assets=self.asset_refs([r['asset_id'] for r in refs])
            tiles=[];pending=[]
            for i,ref in enumerate(refs):
                asset=assets.get(ref['asset_id'])
                if not asset or asset['revision']!=ref['revision']:
                    tiles.append(None);continue
                data,_=self.cached_sync(asset,ref['revision'])
                if not data and len(pending)<8:pending.append((i,asset,ref['revision']))
                tiles.append(data)
            return tiles,pending
        tiles,pending=await asyncio.to_thread(cached_tiles)
        for i,asset,revision in pending:
            tiles[i],_=await self.get(asset['asset_id'],revision,asset)
        return tiles

    async def close(self):
        import asyncio
        tasks=list(self.tasks.values())
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)


def install_presentation(app,runtime,require_auth):
    from fastapi import HTTPException,Request
    from fastapi.responses import Response
    from pydantic import BaseModel,Field
    import asyncio
    # FastAPI resolves postponed annotations against module globals.
    globals()['Request']=Request
    presentation=MediaPresentation(runtime);runtime.presentation=presentation

    @app.get('/api/media/library/grid.js',include_in_schema=False)
    def library_grid_script():
        # Static application code contains no catalog data or credentials.
        from pathlib import Path
        from fastapi.responses import FileResponse
        return FileResponse(Path(__file__).with_name('library_grid.js'),media_type='text/javascript',headers={'Cache-Control':'private, no-store'})

    @app.get('/api/media/library/index')
    def library_index(req:Request,offset:int=0,limit:int=512,media_type:str='all',sort:str='filename',
                      query:str='',exclude:str='',orientation:str|None=None):
        require_auth(req)
        excluded=exclude.split(',') if exclude else []
        if (offset<0 or not 1<=limit<=1024 or media_type not in ('all','video','image')
                or sort not in ('filename','captured_desc') or len(query)>1000
                or len(excluded)>50 or any(len(x) not in (32,64) or
                    any(c not in '0123456789abcdef' for c in x) for x in excluded)
                or orientation not in (None,'portrait','landscape','square')):
            raise HTTPException(422,'Invalid library window')
        # No media reads, semantic projections, locator paths or per-row get calls.
        where="""WHERE (a.source!='apple_photos' OR EXISTS(SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
            WHERE n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision))"""
        if media_type!='all':
            where+=" AND coalesce(json_extract((SELECT n.payload FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision LIMIT 1),'$.media_type'),'video')=?"
        args=[] if media_type=='all' else [media_type]
        if query.strip():
            where+=' AND instr(lower(a.filename),lower(?))>0';args.append(query.strip())
        if excluded:
            where+=' AND a.id NOT IN ('+','.join('?' for _ in excluded)+')';args.extend(excluded)
        if orientation:
            where+=' AND EXISTS(SELECT 1 FROM asset_geometry g WHERE g.asset_id=a.id AND g.orientation=?)'
            args.append(orientation)
        order=' ORDER BY a.filename DESC,a.id'
        if sort=='captured_desc':
            order=""" ORDER BY (SELECT max(json_extract(n.payload,'$.creation_date_ms'))
                FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                WHERE n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision) DESC,
                a.filename DESC,a.id"""
        with runtime.db() as db:
            count=db.execute('SELECT count(*) FROM media_assets a '+where,args).fetchone()[0]
            rows=db.execute("""SELECT a.id,a.revision,a.filename,a.source,
                coalesce((SELECT json_extract(n.payload,'$.media_type') FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision LIMIT 1),'video')
                FROM media_assets a """+where+order+' LIMIT ? OFFSET ?',args+[limit,offset]).fetchall()
        return {'total':count,'offset':offset,'items':[dict(zip(('asset_id','revision','filename','source','media_type'),row)) for row in rows]}

    @app.get('/api/media/library/thumbnail/{asset_id}')
    async def binary_thumbnail(req:Request,asset_id:str,revision:str):
        require_auth(req)
        if len(asset_id)>128 or len(revision)>200:raise HTTPException(422,'Invalid identity')
        data,state=await presentation.get(asset_id,revision)
        headers={'Cache-Control':'private, no-store','X-Thumbnail-State':state}
        if data:
            w,h=poster_dimensions(data);headers.update({'X-Thumbnail-Width':str(w),'X-Thumbnail-Height':str(h)})
            return Response(data,media_type='image/jpeg',headers=headers)
        return Response(status_code=202 if state in ('queued','claimed','capacity') else 409,headers=headers)

    @app.post('/api/media/library/atlas')
    async def atlas(req:Request):
        require_auth(req)
        raw=bytearray()
        async for chunk in req.stream():
            if len(raw)+len(chunk)>32768:raise HTTPException(413,'Atlas request too large')
            raw.extend(chunk)
        try:
            import json
            body=json.loads(raw);refs=body['items'];size=body.get('size',32)
            if type(size) is not int or size not in (16,32,64,128) or not isinstance(refs,list) or not 1<=len(refs)<=64:raise ValueError()
            for r in refs:
                if not isinstance(r,dict) or not isinstance(r.get('asset_id'),str) or not 1<=len(r['asset_id'])<=128 or not isinstance(r.get('revision'),str) or not 1<=len(r['revision'])<=200:raise ValueError()
        except (ValueError,TypeError,KeyError):raise HTTPException(422,'Invalid atlas window')
        # One request, bounded resolution and admissions. Never opens a source
        # merely because an entire library is represented in the scroll extent.
        import asyncio
        if not hasattr(presentation,'atlas_gate'):presentation.atlas_gate=asyncio.Semaphore(2)
        if presentation.atlas_gate.locked():return Response(status_code=429,headers={'Retry-After':'2'})
        async with presentation.atlas_gate:
            # Queue at most eight new missing posters in a single atlas call.
            # Cached lookup is still authorized per asset.
            tiles=await presentation.atlas_tiles(refs)
            def compose():
                out=Image.new('RGB',(size*8,size*8),(32,37,44))
                ready=[]
                for i,data in enumerate(tiles):
                    if data:
                        try:
                            with Image.open(BytesIO(data)) as im:
                                im=im.convert('RGB');im.thumbnail((size,size),Image.Resampling.LANCZOS)
                                x=(i%8)*size+(size-im.width)//2;y=(i//8)*size+(size-im.height)//2
                                out.paste(im,(x,y));ready.append('1')
                        except (ValueError,OSError):ready.append('0')
                    else:ready.append('0')
                stream=BytesIO();out.save(stream,format='JPEG',quality=90)
                return stream.getvalue(),''.join(ready)
            data,ready=await asyncio.to_thread(compose)
            return Response(data,media_type='image/jpeg',headers={'Cache-Control':'private, no-store','X-Atlas-Ready':ready})

    @app.get('/api/media/library/providers')
    def providers(req:Request):
        require_auth(req)
        return {'providers':runtime.source_status(),'adapter_capabilities':{k:list(v.capabilities) for k,v in presentation.providers.items()},'thumbnail_contract':'revision-addressed binary JPEG','disk_cache_enabled':presentation.disk is not None,'remote_objects':'adapter not commissioned','originals_persisted':False}
