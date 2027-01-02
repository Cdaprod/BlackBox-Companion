"""Explicit-open temporary previews; network retrieval only after scoped owner approval."""
import asyncio
import base64
import hashlib
import json
import math
import os
import re
import secrets
import stat
import subprocess
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, TimeoutError as FutureTimeout
from contextlib import contextmanager
from dataclasses import dataclass, field
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
try:
    from .desktop_representations import DesktopRepresentation
except ImportError:
    from desktop_representations import DesktopRepresentation
try:
    from .media_representations import PreviewCache, ProxyEncoder, ProxyFailure, representation_key, fragment_key, PROXY_WINDOW
except ImportError:
    from media_representations import PreviewCache, ProxyEncoder, ProxyFailure, representation_key, PROXY_WINDOW

MAX_BYTES=24*1024*1024
CHUNK_BYTES=512*1024
TTL=180
HEADERS={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}

class OpenPreview(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    asset_id:str=Field(pattern=r'^(?:[0-9a-f]{32}|[0-9a-f]{64})$')
    revision:str=Field(min_length=1,max_length=200)
    start:float=Field(default=0,ge=0,strict=True)
    end:float|None=Field(default=None,gt=0,strict=True)
    profile:Literal['economy','standard','expanded']|None=None
    cache_only:bool=False
    qoe_session_id:str|None=Field(default=None,pattern=r'^[0-9a-f]{32}$')

class NativePreviewOpen(BaseModel):
    model_config=ConfigDict(extra='forbid')
    local_identifier:str=Field(min_length=1,max_length=500)
    revision:str=Field(min_length=1,max_length=200)
    start:float=Field(default=0,ge=0,strict=True,allow_inf_nan=False)
    qoe_session_id:str|None=Field(default=None,pattern=r'^[0-9a-f]{32}$')

class Chunk(BaseModel):
    model_config=ConfigDict(extra='forbid',hide_input_in_errors=True)
    offset:int=Field(ge=0,strict=True)
    data:str=Field(min_length=1,max_length=699052)
    final:bool=Field(strict=True)

class PhaseReceipt(BaseModel):
    model_config=ConfigDict(extra='forbid')
    phase:str
    source_bytes:int=Field(default=0,ge=0,strict=True)
    preview_size:int=Field(default=0,ge=0,strict=True)
    timings_ms:dict[str,float]=Field(default_factory=dict)

class AvailabilityReceipt(BaseModel):
    model_config=ConfigDict(extra='forbid')
    state:str=Field(pattern=r'^(local|cloud|unknown)$')

class FailureDetails(BaseModel):
    model_config=ConfigDict(extra='forbid')
    source_limit_bytes:int|None=Field(default=None,ge=0)
    observed_source_bytes:int|None=Field(default=None,ge=0)
    available_disk_bytes:int|None=Field(default=None,ge=0)
    required_disk_bytes:int|None=Field(default=None,ge=0)

class FailureReceipt(BaseModel):
    model_config=ConfigDict(extra='forbid')
    reason:str=Field(default='unavailable',max_length=100,pattern=r'^[a-z0-9_:-]+$')
    details:FailureDetails|None=None

class BrowserTiming(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    event:Literal['metadata','canplay','first_frame','replay']
    elapsed_ms:float=Field(ge=0,le=600000)

@dataclass
class Session:
    key:str
    asset_id:str
    revision:str
    agent:str
    local_id:str
    start:float
    end:float
    duration:float
    expiry:float
    state:str='queued'
    network_allowed:bool=False
    data:bytearray=field(default_factory=bytearray)
    timer:object=None
    acquisition:dict|None=None
    failure_reason:str=''
    admission:dict|None=None
    policy_managed:bool=False
    local_only:bool=False
    interactive:bool=False
    web_approval:bool=False
    native_client:bool=False
    from_cached_source:bool=False
    max_bytes:int=MAX_BYTES
    next_policy_attempt:float=0
    phase:str="resolving_source"
    phase_times:dict=field(default_factory=dict)
    created:float=field(default_factory=time.monotonic)
    source_bytes:int=0
    preview_size:int=0
    profile:str|None=None
    durable_path:object=None
    full_durable:bool=False
    wait_full:bool=False
    fragmented:bool=False
    file_stamp:str|None=None
    file_path:object=None
    cache_key:tuple|None=None
    flight_key:tuple|None=None
    cancel:object=field(default_factory=threading.Event)
    ready_size:int=0
    timings_ms:dict=field(default_factory=dict)
    qoe_id:str|None=None
    qoe_reported:bool=False

class BrowserPreviews:
    def __init__(self,runtime,native=None):
        self.r=runtime
        self.native=native or getattr(runtime,'native',None)
        self.lock=threading.RLock()
        self.sessions={}
        self.workers={}
        self.probes={}
        self.observations=OrderedDict()
        # Only derived proxies are persisted, within the existing 64 MiB budget.
        self.cache=PreviewCache(ttl=86400,directory=self.r.inventory.path.parent/'playback-proxies-v1')
        self.encoder=ProxyEncoder()
        self.indexed_preview_slot=threading.BoundedSemaphore(1)
        self.file_probes=threading.BoundedSemaphore(2)
        self.file_resolutions=OrderedDict()
        self.resolving_files={}
        self.resolution_slots=threading.BoundedSemaphore(2)
        self.flights={}
        self.durable=None
    def observe(self,asset,revision,state):
        if state not in ('local','cloud','unknown','unavailable'):return
        with self.lock:
            key=(asset,revision);self.observations[key]=(state,time.time())
            self.observations.move_to_end(key)
            while len(self.observations)>2048:self.observations.popitem(last=False)
    def availability(self,asset,revision,start=0):
        with self.lock:
            row=self.observations.get((asset,revision))
            source=row[0] if row and time.time()-row[1]<(30 if row[0]=='unavailable' else 300) else 'unknown'
            with self.cache.lock:
                windows=[(k,e) for k,e in self.cache.entries.items()
                         if len(k)==6 and k[:3]==(asset,revision,float(start)) and k[4]=='standard'
                         and not e.get('invalid') and e['until']>self.cache.clock()]
                ready=bool(windows)
                best=max(windows,key=lambda pair:pair[0][3],default=None)
                window=({'start':best[0][2],'end':best[0][3],'source_duration':best[1]['duration'],
                         'complete_source':best[0][2]==0 and best[0][3]>=best[1]['duration']}
                        if best else None)
            preparing=any(s.asset_id==asset and s.revision==revision and s.start==start
                          and s.profile=='standard' and s.state not in ('ready','unavailable')
                          for s in self.sessions.values())
            durable=self.durable.lookup(asset,revision) if self.durable else None
            if durable:
                window={'start':0,'end':durable[1]['source_duration'],
                        'source_duration':durable[1]['source_duration'],'complete_source':True}
            preview='durable' if durable else 'server_cached' if ready else 'generating' if preparing else 'uncached'
            state=('proxy_ready' if durable or ready else 'preparing' if preparing else
                   {'local':'local_source','cloud':'icloud_required','unavailable':'temporarily_unavailable'}.get(source,'unknown'))
            # Lightweight catalog information only: never probe PhotoKit here.
            representation=None
            if durable:
                meta=durable[1]
                representation={'id':meta.get('digest'),'revision':meta.get('encoder'),
                    'profile':meta.get('profile'),'container':'mp4','codec':'h264',
                    'duration_ms':round(meta['source_duration']*1000),'bytes':meta.get('size'),
                    'complete':True}
                if isinstance(durable[0],DesktopRepresentation):
                    representation['location']='desktop'
                    representation['transport_availability']='unverified'
            elif best:
                key,entry=best
                representation={'id':hashlib.sha256(json.dumps(key,separators=(',',':')).encode()).hexdigest(),
                    'revision':key[5],'profile':key[4],'container':'mp4','codec':'h264',
                    'duration_ms':round((key[3]-key[2])*1000),'bytes':entry['size'],
                    'complete':window['complete_source']}
            readiness={'schema_version':1,'asset_id':asset,'source_revision':revision,
                'source_availability':source,'artwork':'unknown',
                'playback':'UNKNOWN' if representation and representation.get('location')=='desktop' else
                           'FULL_READY' if representation and representation['complete'] else
                           'PREVIEW_READY' if representation else 'PREPARING' if preparing else 'UNKNOWN',
                'representation':representation,'startup_bytes':None,'estimated_startup_ms':None}
            return {'source':source,'observed_at':row[1] if row and source!='unknown' else None,
                    'preview':preview,'playback_state':state,'cached_window':window,'readiness':readiness}
    def remove(self,key):
        with self.lock:
            s=self.sessions.pop(key,None)
            if s:
                if s.cache_key:self.cache.release(s.cache_key)
                if s.flight_key and self.flights.get(s.flight_key)==key:
                    self.flights.pop(s.flight_key,None);s.cancel.set()
                    for other in self.sessions.values():
                        if other.flight_key==s.flight_key:
                            other.state='unavailable';other.failure_reason='cancelled'
                if s.acquisition:
                    try:
                        if s.interactive and s.state!='ready':
                            self.native.acquisition.cancel_interactive(s.agent,s.acquisition['id'])
                        else:self.native.acquisition.finish(s.agent,s.acquisition['id'],0,'completed' if s.state=='ready' else 'failed')
                    except ValueError:pass
                s.data.clear()
                if s.timer:s.timer.cancel()
    def source(self,asset,revision,agent=None,local=None,*,online=True):
        sql="""SELECT n.agent_id,n.local_id,json_extract(n.payload,'$.duration') FROM native_assets n
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
        WHERE n.asset_id=? AND a.source='apple_photos' AND json_extract(n.payload,'$.revision')=?
        AND coalesce(json_extract(n.payload,'$.media_type'),'video')='video'"""
        args=[revision,asset,revision]
        if agent is not None:
            sql+=' AND n.agent_id=?';args.append(agent)
            if local is not None:sql+=' AND n.local_id=?';args.append(local)
        elif online:sql+=' AND g.last_seen>?';args.append(time.time()-120)
        with self.r.db() as db:return db.execute(sql+' ORDER BY g.last_seen DESC LIMIT 1',args).fetchone()

    def cached_window(self,item,revision,start,end,profile,agent=None):
        """Pin a valid derivative after the caller authorizes its current revision.

        Files are checked by their recorded stat fingerprint; Photos is checked
        against the current catalog and unrevoked agent, without a PhotoKit request.
        """
        if not profile or item['revision']!=revision:return None
        found=self.cache.window(item['asset_id'],revision,start,end,profile)
        if not found:return None
        ck,hit,stamp=found
        try:
            if item['source']=='apple_photos':
                valid=bool(self.source(item['asset_id'],revision,agent,online=False))
            else:
                try:from .assets import stat_revision
                except ImportError:from assets import stat_revision
                path=self.r.path(item['source'],item['locator'])
                valid=bool(stamp and stat_revision(path.stat())==stamp)
        except (ValueError,OSError):valid=False
        if not valid:
            self.cache.release(ck);return None
        return ck,hit
    def get(self,key,agent=None):
        s=self.sessions.get(key)
        if not s or (agent is not None and s.agent!=agent):raise HTTPException(404,'Preview unavailable')
        if s.durable_path and (not self.durable or not self.durable.lookup(s.asset_id,s.revision)):
            self.remove(key);raise HTTPException(410,'Durable representation unavailable')
        valid_source=self.file_current(s) if s.file_path is not None else self.source(s.asset_id,s.revision,s.agent,s.local_id,online=not (s.cache_key or s.from_cached_source or s.state in ('waiting_indexed','waiting_shared')))
        if (s.interactive and not s.web_approval and not self.native.retrieval.can_access(s.asset_id,'personal_mcp')) or (s.acquisition and s.state!='unavailable' and not self.native.acquisition.active(s.agent,s.acquisition['id'])) or time.monotonic()>=s.expiry or not valid_source:
            self.remove(key);raise HTTPException(410,'Preview expired or source changed')
        with self.lock:
            if s.state=='waiting_indexed':
                self.resume_indexed(s)
            elif s.state=='waiting_shared':
                hit=self.cache.acquire(s.flight_key) if s.flight_key else None
                if hit:
                    s.cache_key=s.flight_key;s.flight_key=None;s.ready_size=hit[0]
                    s.state=s.phase='ready';s.phase_times['cache_hit_ms']=0
                    s.phase_times['source_acquisition_avoided_ms']=0
                elif s.flight_key not in self.flights:
                    s.flight_key=None;s.state=s.phase='unavailable';s.failure_reason='cancelled'
        return s

    def cached_indexed_prefix(self,s):
        """Read a bounded, already published prefix; never acquire the original."""
        end=min(s.duration,PROXY_WINDOW)
        if not s.profile or not 0<=s.start<s.end<=end:return None
        key=representation_key(s.asset_id,s.revision,0,end,s.profile)
        hit=self.cache.acquire(key)
        if not hit:return None
        try:return self.cache.read_range(key,0,hit[0])[0]
        finally:self.cache.release(key)

    def active_indexed(self,s):
        if s.profile!='standard' or not 0<=s.start<s.end<=min(s.duration,PROXY_WINDOW):return False
        service=getattr(self.native,'acquisition',None)
        if not service:return False
        with self.r.db() as db:
            row=db.execute("""SELECT l.id FROM acquisition_leases l
                JOIN native_jobs j ON j.agent_id=l.owner AND json_extract(j.payload,'$.acquisition.id')=l.id
                JOIN media_analysis m ON m.key=j.key AND m.asset_id=l.asset AND m.revision=l.revision
                WHERE l.owner=? AND l.asset=? AND l.revision=? AND l.purpose='visual'
                AND l.state='active' AND l.expires>? AND m.state IN ('sampling','running','completed')
                AND json_extract(j.payload,'$.purpose')='perception' LIMIT 1""",
                (s.agent,s.asset_id,s.revision,time.time())).fetchone()
            return bool(row and service.active_in(db,s.agent,row[0]))

    def resume_indexed(self,s):
        # A pending indexing acquisition can publish a proxy without a second
        # download. Polling never grants a new acquisition while it is active.
        ck=representation_key(s.asset_id,s.revision,s.start,s.end,s.profile)
        hit=self.cache.acquire(ck)
        if hit:
            if self.flights.get(ck)==s.key:self.flights.pop(ck,None)
            s.flight_key=None;s.cache_key=ck;s.ready_size=hit[0]
            s.state=s.phase='ready'
            s.phase_times['cache_hit_ms']=0
            s.phase_times['source_acquisition_avoided_ms']=0
            return
        raw=self.cached_indexed_prefix(s)
        if raw:
            s.from_cached_source=True;s.state='preparing_proxy';s.phase='preparing_preview'
            s.phase_times['source_acquisition_avoided_ms']=0
            threading.Thread(target=self.prepare_proxy,args=(s.key,raw),
                             kwargs={'raw_start':s.start},daemon=True).start()
            return
        if self.active_indexed(s):return
        s.state='network_required';s.phase='resolving_source'
        if s.policy_managed and not s.web_approval:self.admit_policy(s)

    def file_current(self,s):
        try:
            try:from .assets import stat_revision
            except ImportError:from assets import stat_revision
            item=self.r.get(s.asset_id)
            path=self.r.path(item['source'],item['locator'])
            return (item['revision']==s.revision and path==s.file_path
                    and stat_revision(path.stat())==s.file_stamp)
        except (ValueError,OSError):return False

    @contextmanager
    def verified_file(self,path,stamp):
        try:from .assets import stat_revision
        except ImportError:from assets import stat_revision
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or stat_revision(info)!=stamp:
                raise ValueError('Source changed')
            yield fd
        finally:os.close(fd)

    def file_duration(self,path,stamp):
        if not self.file_probes.acquire(blocking=False):raise HTTPException(429,'Source inspection capacity reached')
        try:
            with self.verified_file(path,stamp) as fd:
                probe=subprocess.run(['ffprobe','-v','error','-protocol_whitelist','file,pipe',
                    '-show_entries','format=duration','-of','json',f'/dev/fd/{fd}'],
                    pass_fds=(fd,),capture_output=True,check=True,timeout=8)
            return float(json.loads(probe.stdout)['format']['duration'])
        finally:self.file_probes.release()

    def resolve_file(self,item,revision):
        """Share source verification, including production file digests, by stat."""
        try:from .assets import stat_revision
        except ImportError:from assets import stat_revision
        path=self.r.path(item['source'],item['locator'])
        stamp=stat_revision(path.stat())
        key=(item['asset_id'],revision,str(path),stamp)
        with self.lock:
            if key in self.file_resolutions:
                self.file_resolutions.move_to_end(key)
                return item,path
            future=self.resolving_files.get(key)
            owner=future is None
            if owner:
                if not self.resolution_slots.acquire(blocking=False):
                    raise HTTPException(429,'Source verification capacity reached')
                future=Future();self.resolving_files[key]=future
        if not owner:
            try:return future.result(timeout=60)
            except FutureTimeout:raise HTTPException(503,'Source verification timed out')
        try:
            current,resolved=self.r.resolve(item['asset_id'])
            if (current['revision']!=revision or resolved!=path or
                    stat_revision(path.stat())!=stamp):
                raise HTTPException(409,'Source revision changed')
            with self.lock:
                self.file_resolutions[key]=True
                while len(self.file_resolutions)>2048:self.file_resolutions.popitem(last=False)
            future.set_result((current,resolved))
            return current,resolved
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.lock:self.resolving_files.pop(key,None)
            self.resolution_slots.release()

    def open_file(self,b,*,interactive=False):
        """Use the same bounded proxy cache for configured filesystem sources."""
        began=time.monotonic()
        try:from .assets import stat_revision
        except ImportError:from assets import stat_revision
        item=self.r.get(b.asset_id)
        if item['revision']!=b.revision:raise HTTPException(409,'Source revision changed')
        cached=self.cached_window(item,b.revision,b.start,b.end,b.profile)
        lookup_ms=round((time.monotonic()-began)*1000,1)
        if cached:
            ck,hit=cached
            with self.lock:
                if len(self.sessions)>=4:
                    self.cache.release(ck);raise HTTPException(429,'Preview capacity reached')
                key=secrets.token_hex(24);_,duration,end=hit
                s=Session(key,b.asset_id,b.revision,'','',b.start,end,duration,time.monotonic()+TTL)
                s.profile=b.profile;s.interactive=interactive;s.cache_key=ck;s.ready_size=hit[0]
                s.timings_ms['cache_lookup_ms']=lookup_ms
                try:
                    try:from .assets import stat_revision
                    except ImportError:from assets import stat_revision
                    s.file_path=self.r.path(item['source'],item['locator'])
                    s.file_stamp=stat_revision(s.file_path.stat())
                    with self.cache.lock:stamp=self.cache.entries[ck].get('source_stamp')
                    if s.file_stamp!=stamp:raise ValueError('Source changed')
                except (ValueError,OSError):
                    self.cache.release(ck);raise HTTPException(409,'Source changed')
                s.state=s.phase='ready';s.phase_times['cache_hit_ms']=0
                self.sessions[key]=s
                s.timer=threading.Timer(TTL,self.remove,args=(key,));s.timer.daemon=True;s.timer.start()
                return self.view(s)
        if b.cache_only:raise HTTPException(409,'Preview is not cached')
        resolving=time.monotonic()
        item,path=self.resolve_file(item,b.revision)
        resolution_ms=round((time.monotonic()-resolving)*1000,1)
        if item['revision']!=b.revision:raise HTTPException(409,'Source revision changed')
        try:
            stamp=stat_revision(path.stat())
            if item['source']!='productions' and stamp!=b.revision:
                raise HTTPException(409,'Source changed')
            probing=time.monotonic()
            duration=self.file_duration(path,stamp)
            probe_ms=round((time.monotonic()-probing)*1000,1)
            self.observe(b.asset_id,b.revision,'local')
        except (OSError,ValueError,KeyError,subprocess.SubprocessError):
            raise HTTPException(422,'Video duration unavailable')
        if not 0<=b.start<duration or not duration<float('inf'):
            raise HTTPException(422,'Invalid preview interval')
        requested=duration if b.end is None else b.end
        if requested<=b.start or requested>duration+.001:raise HTTPException(422,'Invalid preview interval')
        end=min(duration,requested,b.start+PROXY_WINDOW)
        with self.lock:
            if len(self.sessions)>=4:raise HTTPException(429,'Preview capacity reached')
            key=secrets.token_hex(24)
            s=Session(key,b.asset_id,b.revision,'','',b.start,end,duration,time.monotonic()+TTL)
            s.profile=b.profile;s.interactive=interactive;s.file_path=path;s.file_stamp=stamp
            s.timings_ms.update(cache_lookup_ms=lookup_ms,source_resolution_ms=resolution_ms,
                                duration_probe_ms=probe_ms)
            if not self.file_current(s):raise HTTPException(409,'Source changed')
            ck=representation_key(s.asset_id,s.revision,s.start,s.end,s.profile)
            hit=self.cache.acquire(ck)
            if hit:s.cache_key=ck;s.ready_size=hit[0];s.state='ready';s.phase='ready';s.phase_times['cache_hit_ms']=0
            elif ck in self.flights:s.flight_key=ck;s.state='waiting_shared';s.phase='preparing_preview'
            else:
                s.flight_key=ck;self.flights[ck]=key;s.state='preparing_proxy';s.phase='preparing_preview'
            self.sessions[key]=s
            s.timer=threading.Timer(TTL,self.remove,args=(key,));s.timer.daemon=True;s.timer.start()
            if s.state=='preparing_proxy':
                threading.Thread(target=self.prepare_proxy,args=(key,None,path),daemon=True).start()
            return self.view(s)
    def view(self,s):
        if s.qoe_id and not s.qoe_reported and s.state in ('ready','unavailable'):
            s.qoe_reported=True
            store=getattr(self.r,'qoe',None)
            if store:
                try:
                    from .qoe_routes import server_stages
                except ImportError:from qoe_routes import server_stages
                try:
                    source='cloud' if s.acquisition else 'local' if s.file_path else self.availability(s.asset_id,s.revision)['source']
                    server_stages(store,s.qoe_id,s.asset_id,{**s.phase_times,**s.timings_ms,
                                  **({'source_acquired_bytes':s.source_bytes} if s.source_bytes else {})},
                                  s.profile or 'standard','server' if 'cache_hit_ms' in s.phase_times else 'miss',source)
                except Exception:pass
        return {'session_id':s.key,'asset_id':s.asset_id,'revision':s.revision,'state':s.state,
                'start':s.start,'end':s.end,'source_duration':s.duration,
                'expires_in':max(0,int(s.expiry-time.monotonic())),
                'url':'/api/media/browser-previews/'+s.key+'/video' if s.state=='ready' else None,
                'representation':'temporary_local_preview','original_export':False,'network_allowed':s.network_allowed,'policy_managed':s.policy_managed,'failure_reason':s.failure_reason,'admission':s.admission,'profile':s.profile,
                'durable_full':s.full_durable,'durable_duration':s.duration if s.full_durable else None,'preview_bytes':self.size(s) if s.state=='ready' else 0,'cache_state':'durable' if s.durable_path else 'server_cached' if s.cache_key else 'uncached',
                'timings_ms':{**s.phase_times,**s.timings_ms}}
    def open(self,b,*,local_only=False,interactive=False,web_approval=False,native_agent=None,max_bytes=MAX_BYTES,
             durable_window=False,background=False):
        began=time.monotonic()
        if type(max_bytes) is not int or not 0<max_bytes<=MAX_BYTES:
            raise ValueError('Invalid preview byte limit')
        if local_only and interactive:raise ValueError('Conflicting preview policies')
        with self.lock:
            source=self.source(b.asset_id,b.revision,native_agent,online=False)
            if not source:raise HTTPException(409,'No current local native source is available')
            agent,local,duration=source
            if not isinstance(duration,(float,int)) or not 0<=b.start<duration:raise HTTPException(422,'Invalid preview interval')
            requested=duration if b.end is None else b.end
            if requested<=b.start or requested>duration+0.001:raise HTTPException(422,'Invalid preview interval')
            end=min(duration,requested,b.start+(PROXY_WINDOW if b.profile else 30))
            if len(self.sessions)>=4 or sum(s.agent==agent for s in self.sessions.values())>=2:raise HTTPException(429,'Preview capacity reached; close another preview')
            key=secrets.token_hex(24)
            s=Session(key,b.asset_id,b.revision,agent,local,b.start,end,duration,time.monotonic()+TTL)
            s.local_only=local_only
            s.interactive=interactive
            s.web_approval=web_approval
            s.wait_full=bool(web_approval and native_agent is None and b.start==0
                             and (b.end is None or b.end>=duration-.001))
            s.native_client=native_agent is not None
            s.max_bytes=max_bytes
            s.profile=b.profile
            s.fragmented=durable_window
            cached_raw=None
            if s.profile:
                ck=representation_key(s.asset_id,s.revision,s.start,s.end,s.profile)
                lookup_started=time.monotonic()
                durable=self.durable.lookup(s.asset_id,s.revision) if self.durable else None
                lookup_ms=round((time.monotonic()-lookup_started)*1000,1)
                if durable_window:
                    if not durable or b.profile!='standard' or b.end is None:
                        raise HTTPException(409,'Durable window unavailable')
                    ck=fragment_key(s.asset_id,s.revision,s.start,s.end,s.profile)
                # A complete, compatible durable MP4 can be transported directly.
                # Never expose a whole file as a bounded window unless it fits.
                full=bool(not durable_window and durable and b.profile=='standard' and b.start==0
                          and (b.end is None or b.end>=duration-.001)
                          and (web_approval and not interactive and native_agent is None
                               or (interactive or local_only) and end>=duration-.001 and durable[1]['size']<=max_bytes))
                hit=None if full else self.cache.acquire(ck)
                if full:
                    s.durable_path=durable[0];s.from_cached_source=True;s.full_durable=True
                    s.state=s.phase='ready';s.ready_size=durable[1]['size']
                    s.phase_times['cache_hit_ms']=lookup_ms
                    s.phase_times['source_acquisition_avoided_ms']=0
                elif hit:
                    s.cache_key=ck;s.ready_size=hit[0];s.state='ready';s.phase='ready'
                    s.phase_times['cache_hit_ms']=0
                    s.phase_times['source_acquisition_avoided_ms']=0
                elif durable:
                    s.durable_path=durable[0];s.from_cached_source=True
                    s.phase_times['source_acquisition_avoided_ms']=0
                    if b.cache_only:
                        raise HTTPException(409,'Preview is not cached')
                    elif ck in self.flights:
                        s.flight_key=ck;s.state='waiting_shared';s.phase='preparing_preview'
                    else:
                        s.flight_key=ck;self.flights[ck]=key;s.state='preparing_proxy';s.phase='preparing_preview'
                elif b.cache_only:
                    raise HTTPException(409,'Preview is not cached')
                elif ck in self.flights:
                    s.flight_key=ck;s.state='waiting_shared';s.phase='preparing_preview'
                else:
                    s.flight_key=ck;self.flights[ck]=key
                    # A bounded indexed prefix can serve contained windows without Photos.
                    cached_raw=self.cached_indexed_prefix(s)
                    if cached_raw:
                        s.from_cached_source=True;s.state='preparing_proxy';s.phase='preparing_preview'
                        s.phase_times['source_acquisition_avoided_ms']=0
            s.timings_ms['source_catalog_and_cache_ms']=round((time.monotonic()-began)*1000,1)
            if s.state not in ('ready','waiting_shared','preparing_proxy') and (
                    time.monotonic()-self.workers.get(agent,float('-inf'))>120 or
                    not self.source(b.asset_id,b.revision,agent,local)):
                if s.flight_key:self.flights.pop(s.flight_key,None)
                raise HTTPException(409,'Browser preview worker not available; update the Mac Photos agent or try again shortly')
            if b.cache_only and s.state!='ready':raise HTTPException(409,'Preview is not cached')
            service=getattr(self.native,'acquisition',None)
            if interactive:s.policy_managed=True
            elif service and not local_only and not web_approval:
                with self.r.db() as db:s.policy_managed=bool(service.read(db)['policy']['enabled'])
            self.sessions[key]=s
            s.timer=threading.Timer(TTL,self.remove,args=(key,));s.timer.daemon=True;s.timer.start()
            if s.state=='preparing_proxy' and s.durable_path:
                threading.Thread(target=self.prepare_proxy,args=(key,None),
                                 kwargs={'durable_path':s.durable_path,'background':background,'fragmented':durable_window},daemon=True).start()
            elif s.state=='preparing_proxy' and s.from_cached_source:
                threading.Thread(target=self.prepare_proxy,args=(key,cached_raw),
                                 kwargs={'raw_start':s.start},daemon=True).start()
            return self.view(s)
    def indexed_context(self,agent,key):
        """Only reuse a live, already acquired visual source for its bounded prefix."""
        with self.r.db() as db:
            row=db.execute("""SELECT j.payload,m.state,m.asset_id,m.revision,j.lease_until
                FROM native_jobs j JOIN media_analysis m ON m.key=j.key
                WHERE j.key=? AND j.agent_id=?""",(key,agent)).fetchone()
            if not row or row[1] not in ('running','completed') or row[4]<=time.time():return None
            p=json.loads(row[0]); grant=p.get('acquisition') or {}
            duration=p.get('duration')
            if (p.get('purpose')!='perception' or p.get('asset_id')!=row[2] or p.get('revision')!=row[3] or
                not isinstance(duration,(int,float)) or not math.isfinite(duration) or duration<=0 or
                not p.get('sampling',{}).get('network_access') or not grant.get('id')):
                return None
            lease=db.execute("SELECT purpose,asset,revision FROM acquisition_leases WHERE id=? AND owner=?",
                             (grant['id'],agent)).fetchone()
            if (not lease or tuple(lease)!=("visual",row[2],row[3]) or
                not self.native.acquisition.active_in(db,agent,grant['id'])):
                return None
        if not self.native.retrieval.can_access(row[2],'personal_mcp'):return None
        return row[2],row[3],float(duration)

    def indexed_offer(self,agent,key):
        context=self.indexed_context(agent,key)
        if not context:return False
        asset,revision,duration=context
        ck=representation_key(asset,revision,0,min(duration,PROXY_WINDOW),'standard')
        with self.lock:
            hit=self.cache.acquire(ck)
            if hit:self.cache.release(ck);return False
        return True

    def publish_indexed(self,agent,key,raw):
        if not 24<len(raw)<=3_000_000 or raw[4:8]!=b'ftyp':return False
        if not self.indexed_preview_slot.acquire(blocking=False):return False
        try:
            context=self.indexed_context(agent,key)
            if not context:return False
            asset,revision,duration=context
            end=min(duration,PROXY_WINDOW)
            ck=representation_key(asset,revision,0,end,'standard')
            hit=self.cache.acquire(ck)
            if hit:self.cache.release(ck);return True
            began=time.monotonic()
            try:data=self.encoder.encode(raw,'standard',0,end,threading.Event(),background=True)
            except (ProxyFailure,OSError,ValueError):return False
            # Revocation or a changed revision during encoding must prevent publication.
            if self.indexed_context(agent,key)!=context:return False
            return self.cache.put(ck,data,duration,end,regeneration_ms=(time.monotonic()-began)*1000,
                                  source_availability='acquired')
        finally:self.indexed_preview_slot.release()

    def phase(self,agent,key,phase,source_bytes=0,preview_size=0,timings_ms=None):
        with self.lock:
            s=self.get(key,agent)
            order={"resolving_source":0,"retrieving_cloud":1,"preparing_preview":2,"uploading_preview":3}
            if s.state!="claimed" or phase not in order or source_bytes<0 or preview_size<0 or preview_size>MAX_BYTES:
                raise HTTPException(409,"Invalid preview phase")
            if phase=="retrieving_cloud" and not s.acquisition:
                raise HTTPException(409,"Cloud grant required")
            allowed={'native_source_ms','local_fast_ms','local_player_ms','local_quality_ms',
                     'cloud_acquisition_ms','native_export_ms','native_upload_ms'}
            if timings_ms and any(k not in allowed or not 0<=v<=600000 for k,v in timings_ms.items()):
                raise HTTPException(422,'Invalid stage timings')
            s.timings_ms.update(timings_ms or {})
            maximum=s.acquisition["max_source_bytes"] if s.acquisition else 0
            if source_bytes>maximum:raise HTTPException(413,"Source budget exceeded")
            if order[phase]>=order[s.phase]:
                s.phase=phase
                if phase=='preparing_preview':self.observe(s.asset_id,s.revision,'cloud' if s.acquisition else 'local')
                s.phase_times.setdefault(phase,round((time.monotonic()-s.created)*1000,1))
                s.source_bytes=max(s.source_bytes,source_bytes)
                s.preview_size=max(s.preview_size,preview_size)
            return {"accepted":True}

    def probe(self,asset,revision):
        """Queue a network-disabled check of the current representation, never an export."""
        with self.lock:
            now=time.monotonic()
            for k,p in list(self.probes.items()):
                if p['expires']<=now:self.probes.pop(k)
                elif p['state']=='checking' and now-p['claimed']>20:
                    p['state']='unknown';p['expires']=now+60
            key=(asset,revision)
            source=self.source(asset,revision)
            if not source or not self.native.retrieval.can_access(asset,'personal_mcp'):
                return 'unknown'
            if key in self.probes:return self.probes[key]['state']
            agent,local,_=source
            if time.monotonic()-self.workers.get(agent,float('-inf'))>120:return 'unknown'
            if len(self.probes)>=32:
                old=next((k for k,p in self.probes.items() if p['state'] not in ('queued','checking')),None)
                if old is None:return 'capacity'
                self.probes.pop(old)
            self.probes[key]={'id':secrets.token_hex(24),'agent':agent,'local':local,
                              'state':'queued','expires':now+120,'claimed':0}
            return 'queued'

    def probe_receipt(self,agent,key,state):
        with self.lock:
            for (asset,revision),p in self.probes.items():
                if p['id']!=key:continue
                if (p['agent']!=agent or p['state']!='checking' or p['expires']<=time.monotonic()
                    or state not in ('local','cloud','unknown')
                    or not self.native.retrieval.can_access(asset,'personal_mcp')
                    or not self.source(asset,revision,agent,p['local'])):
                    raise HTTPException(409,'Availability check expired')
                p['state']=state;p['expires']=time.monotonic()+(30 if state=='unknown' else 300)
                self.observe(asset,revision,state)
                return {'accepted':True}
            raise HTTPException(404,'Availability check unavailable')

    def claim(self,agent):
        with self.lock:
            self.workers={a:t for a,t in self.workers.items() if time.monotonic()-t<=120}
            self.workers[agent]=time.monotonic()
            for key in list(self.sessions):
                try:s=self.get(key,agent)
                except HTTPException:continue
                if s.state=='policy_deferred' and time.monotonic()>=s.next_policy_attempt:self.admit_policy(s)
                if s.state!='queued':continue
                s.state='claimed'
                s.phase_times['claimed_ms']=round((time.monotonic()-s.created)*1000,1)
                return {'job':{'session_id':key,'asset_id':s.asset_id,'revision':s.revision,'local_identifier':s.local_id,
                        'start':s.start,'end':s.end,'max_bytes':MAX_BYTES,'preview_limit':s.max_bytes,'representation_profile':s.profile,'network_allowed':s.network_allowed,'acquisition':s.acquisition}}
            now=time.monotonic()
            if any(p['agent']==agent and p['state']=='checking' and now-p['claimed']<=20
                   for p in self.probes.values()):return {'job':None}
            for (asset,revision),p in list(self.probes.items()):
                if p['expires']<=now:
                    self.probes.pop((asset,revision));continue
                if p['agent']!=agent or p['state']!='queued':continue
                if (not self.native.retrieval.can_access(asset,'personal_mcp')
                    or not self.source(asset,revision,agent,p['local'])):
                    self.probes.pop((asset,revision));continue
                p['state']='checking';p['claimed']=now
                return {'job':{'session_id':p['id'],'asset_id':asset,'revision':revision,
                               'local_identifier':p['local'],'probe_only':True}}
            return {'job':None}
    def receive(self,agent,key,b):
        with self.lock:
            s=self.get(key,agent)
            if s.state!='claimed' or b.offset!=len(s.data):raise HTTPException(409,'Preview offset or state changed')
            try:raw=base64.b64decode(b.data,validate=True)
            except ValueError:raise HTTPException(422,'Invalid preview chunk')
            if not raw or len(raw)>CHUNK_BYTES or len(s.data)+len(raw)>s.max_bytes:
                self.remove(key);raise HTTPException(413,'Preview exceeds bounded size')
            s.data.extend(raw)
            s.phase='uploading_preview'
            if b.final:
                upload=s.phase_times.get('uploading_preview')
                if upload is not None:
                    s.timings_ms['native_upload_ms']=round(max(0,(time.monotonic()-s.created)*1000-upload),1)
                if len(s.data)<24 or s.data[4:8]!=b'ftyp':
                    self.remove(key);raise HTTPException(422,'Invalid MP4 preview')
                size=len(s.data)
                if s.profile:
                    raw=bytes(s.data);s.data.clear()
                    s.state='preparing_proxy';s.phase='preparing_preview'
                    threading.Thread(target=self.prepare_proxy,args=(key,raw),daemon=True).start()
                else:
                    s.state='ready';s.phase='ready'
                    s.phase_times['ready']=round((time.monotonic()-s.created)*1000,1)
                return {'state':s.state,'offset':size}
            return {'state':s.state,'offset':len(s.data)}
    def size(self,s):
        if s.full_durable:return s.ready_size
        return s.ready_size if s.cache_key else len(s.data)
    def read(self,s,offset,length):
        if s.full_durable and isinstance(s.durable_path,DesktopRepresentation):
            return s.durable_path.read(offset,length),s.ready_size
        if s.full_durable and s.durable_path:
            # get() revalidates authorization and the durable manifest before each read.
            fd=os.open(s.durable_path,os.O_RDONLY|os.O_NOFOLLOW)
            try:
                if os.fstat(fd).st_size!=s.ready_size:raise HTTPException(410,'Durable representation changed')
                return os.pread(fd,length,offset),s.ready_size
            finally:os.close(fd)
        if s.cache_key:return self.cache.read_range(s.cache_key,offset,length)
        return bytes(s.data[offset:offset+length]),len(s.data)
    def schedule_durable_prefix(self,asset,revision):
        """Prepare a bounded MCP window from durable bytes, never an original.

        Share the existing background encoder admission, flight registry and
        hot cache. A busy system skips this optional work.
        """
        if not self.indexed_preview_slot.acquire(blocking=False):return False
        def run():
            key=None
            try:
                with self.lock:
                    found=self.durable.lookup(asset,revision) if self.durable else None
                    if not found or not self.native.retrieval.can_access(asset,'personal_mcp'):return
                    path,meta=found
                    # This explicit background job reads only an authorized durable representation.
                    # Search and viewport prefetch never start remote preparation.
                    duration=meta['source_duration']
                    if duration<=PROXY_WINDOW and meta['size']<=8*1024*1024:return
                    source=self.source(asset,revision,online=False)
                    if not source or len(self.sessions)>=4:return
                    agent,local,_=source
                    end=min(duration,PROXY_WINDOW)
                    ck=representation_key(asset,revision,0,end,'standard')
                    hit=self.cache.acquire(ck)
                    if hit:self.cache.release(ck);return
                    if ck in self.flights:return
                    key=secrets.token_hex(24)
                    s=Session(key,asset,revision,agent,local,0,end,duration,time.monotonic()+TTL)
                    s.profile='standard';s.interactive=True;s.from_cached_source=True
                    s.durable_path=path;s.flight_key=ck;s.state='preparing_proxy';s.phase='preparing_preview'
                    s.phase_times['source_acquisition_avoided_ms']=0
                    self.sessions[key]=s;self.flights[ck]=key
                self.prepare_proxy(key,None,durable_path=path,background=True)
            except (HTTPException, OSError, ValueError):
                # Optional preparation must not affect the durable asset.
                pass
            finally:
                try:
                    if key:self.remove(key)
                finally:self.indexed_preview_slot.release()
        try:threading.Thread(target=run,daemon=True).start()
        except RuntimeError:
            self.indexed_preview_slot.release();return False
        return True

    def prepare_proxy(self,key,raw,file_path=None,raw_start=0,durable_path=None,*,background=False,fragmented=False):
        with self.lock:
            s=self.sessions.get(key)
            if not s or not s.flight_key:return
            ck=s.flight_key;profile=s.profile;cancel=s.cancel;duration=s.end-s.start
        data=None;reason=''
        def timing(stage,ms):
            with self.lock:s.timings_ms[stage]=ms
        try:
            if isinstance(durable_path,DesktopRepresentation):
                with durable_path.encoder_gateway() as url:
                    data=self.encoder.encode(None,profile,s.start,duration,cancel,timing,
                                             background=background,fragmented=fragmented,remote_url=url,canonical=True)
            elif durable_path is not None:
                fd=os.open(durable_path,os.O_RDONLY|os.O_NOFOLLOW)
                try:
                    if fragmented:
                        data=self.encoder.encode(fd,profile,s.start,duration,cancel,timing,background=background,fragmented=True,canonical=True)
                    elif background:data=self.encoder.encode(fd,profile,s.start,duration,cancel,timing,background=True)
                    else:data=self.encoder.encode(fd,profile,s.start,duration,cancel,timing)
                finally:os.close(fd)
            elif file_path is not None:
                with self.verified_file(file_path,s.file_stamp) as fd:
                    data=self.encoder.encode(fd,profile,s.start,duration,cancel,timing)
            else:data=self.encoder.encode(raw,profile,raw_start,duration,cancel,timing)
            if file_path is not None and not self.file_current(s):
                data=None;reason='source_changed'
        except ProxyFailure as exc:reason=str(exc)
        except HTTPException:reason='desktop_unavailable'
        except (OSError,ValueError):reason='encoder_failed'
        with self.lock:
            if self.flights.get(ck)!=key:return
            if data and not cancel.is_set():
                try:self.get(key)
                except HTTPException:return
            self.flights.pop(ck,None)
            publishing=time.monotonic()
            regeneration_ms=sum(s.timings_ms.get(stage,0) for stage in
                                ('proxy_encoding_ms','cloud_acquisition_ms','native_source_ms'))
            source_class=('acquired' if s.acquisition else
                          'local' if s.file_path else self.availability(s.asset_id,s.revision,s.start)['source'])
            if data and not cancel.is_set() and not self.cache.put(ck,data,s.duration,s.end,source_stamp=s.file_stamp,
                    regeneration_ms=regeneration_ms,source_availability=source_class):
                # A concurrent publisher may already have supplied the same representation.
                with self.cache.lock:
                    exists=ck in self.cache.entries
                if not exists:reason='cache_capacity'
            for current in self.sessions.values():
                if current.flight_key!=ck:continue
                current.flight_key=None
                hit=self.cache.acquire(ck) if data and not cancel.is_set() and not reason else None
                if hit:
                    current.timings_ms.update(s.timings_ms)
                    current.timings_ms['cache_publication_ms']=round((time.monotonic()-publishing)*1000,1)
                    current.cache_key=ck;current.ready_size=hit[0];current.state='ready';current.phase='ready'
                    current.phase_times['ready']=round((time.monotonic()-current.created)*1000,1)
                else:
                    current.state='unavailable';current.failure_reason=reason or 'cancelled'
    def revoke(self,agent):
        with self.lock:
            self.workers.pop(agent,None)
            for key,p in list(self.probes.items()):
                if p['agent']==agent:self.probes.pop(key)
            for key,s in list(self.sessions.items()):
                if s.agent==agent:self.remove(key)
    def failed_cloud_attempt(self,s):
        if not self.durable:return False
        with self.r.db() as db:
            return bool(db.execute("""SELECT 1 FROM cloud_materialization_jobs
                WHERE asset=? AND revision=? AND state='failed'""",(s.asset_id,s.revision)).fetchone())

    def admit_policy(self,s):
        # A playback request cannot reopen a failed qualified cloud attempt.
        if self.failed_cloud_attempt(s):
            s.state='unavailable';s.failure_reason='previous_acquisition_failed';return
        service=self.native.acquisition
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if s.interactive:
                s.admission=service.interactive_capacity(db)
                maximum=s.admission['granted_bytes']
                s.acquisition=service.reserve(db,s.agent,s.asset_id,s.revision,'interactive_preview',
                                              maximum_bytes=maximum) if maximum else None
            else:
                s.acquisition=service.reserve(db,s.agent,s.asset_id,s.revision,'preview')
        s.network_allowed=bool(s.acquisition)
        s.state='queued' if s.acquisition else ('unavailable' if s.interactive else 'policy_deferred')
        if s.interactive and not s.acquisition:s.failure_reason=(s.admission or {}).get('reason') or 'source_or_scope_denied'
        s.next_policy_attempt=time.monotonic()+15

    def network_required(self,agent,key):
        with self.lock:
            s=self.get(key,agent)
            if s.state!='claimed' or s.network_allowed or s.data:
                raise HTTPException(409,'Network approval not applicable')
            if s.local_only:
                s.state='unavailable';s.failure_reason='source_network_required'
                return self.view(s)
            if self.active_indexed(s):
                s.state='waiting_indexed';s.phase='preparing_preview'
                return self.view(s)
            s.state='network_required'
            if s.policy_managed:self.admit_policy(s)
            return self.view(s)
    def approve_network(self,key):
        with self.lock:
            s=self.get(key)
            if self.failed_cloud_attempt(s):
                raise HTTPException(409,'Previous acquisition requires separate recovery authorization')
            if s.web_approval:
                if s.state!='network_required' or s.network_allowed:
                    raise HTTPException(409,'No pending network approval')
                # Only prioritize a separately authorized, eligible background job.
                # This does not unpause or grant foreground acquisition.
                cloud=getattr(getattr(self.native,'durable',None),'cloud',None)
                if s.wait_full and cloud and cloud.prioritize_playback(
                        s.agent,s.local_id,s.asset_id,s.revision):
                    s.state='waiting_materialization';s.phase='waiting_materialization'
                    s.policy_managed=True
                    return self.view(s)
                s.interactive=True;s.policy_managed=True
                self.admit_policy(s)
                return self.view(s)
            if s.policy_managed:raise HTTPException(409,'Policy-managed acquisition awaits budget or resume')
            if s.state!='network_required' or s.network_allowed:
                raise HTTPException(409,'No pending network approval')
            s.network_allowed=True
            s.state='queued'
            # Give this explicitly approved attempt a fresh bounded lifetime.
            s.timer.cancel()
            s.expiry=time.monotonic()+TTL
            s.timer=threading.Timer(TTL,self.remove,args=(key,));s.timer.daemon=True;s.timer.start()
            return self.view(s)
    def refresh_materialized(self,s):
        if s.state!='waiting_materialization':return
        found=self.durable.lookup(s.asset_id,s.revision) if self.durable else None
        if found:
            s.durable_path=found[0];s.from_cached_source=True;s.full_durable=True
            s.ready_size=found[1]['size'];s.state=s.phase='ready'
            s.phase_times['source_acquisition_avoided_ms']=0
            if s.flight_key and self.flights.get(s.flight_key)==s.key:
                self.flights.pop(s.flight_key,None)
            s.flight_key=None
        elif time.monotonic()-s.created>90:
            s.state='unavailable';s.failure_reason='materialization_pending'

    def fail(self,agent,key,reason='unavailable',details=None):
        with self.lock:
            s=self.get(key,agent)
            if s.state!='claimed':raise HTTPException(409,'Preview no longer claimed')
            if s.interactive and s.acquisition:
                self.native.acquisition.finish(s.agent,s.acquisition['id'],0,'failed')
            if details:s.admission={**(s.admission or {}),**details}
            s.data.clear();s.state='unavailable';s.failure_reason=reason
            return self.view(s)
    def video(self,key,req):
        began=time.monotonic()
        with self.lock:
            s=self.get(key)
            req.state.net_trace_id=s.qoe_id
            if s.state!='ready':raise HTTPException(409,'Preview not ready')
            if s.full_durable:
                from fastapi.responses import FileResponse
                found=self.durable.lookup(s.asset_id,s.revision)
                if not found:raise HTTPException(410,'Durable representation unavailable')
                if isinstance(found[0],DesktopRepresentation):
                    return found[0].response(req,HEADERS)
                return FileResponse(found[0],media_type='video/mp4',headers=HEADERS)
            length=self.size(s);lo=0;hi=length-1;status=200
            headers={**HEADERS,'Accept-Ranges':'bytes'}
            r=req.headers.get('range')
            if r:
                m=re.fullmatch(r'bytes=(\d{0,12})-(\d{0,12})',r)
                if not m or not any(m.groups()):
                    return Response(status_code=416,headers={**headers,'Content-Range':f'bytes */{length}'})
                a,b=m.groups()
                if a:lo=int(a);hi=min(hi,int(b)) if b else hi
                else:lo=max(0,length-int(b))
                if lo>=length or hi<lo:
                    return Response(status_code=416,headers={**headers,'Content-Range':f'bytes */{length}'})
                headers['Content-Range']=f'bytes {lo}-{hi}/{length}';status=206
            headers['Content-Length']=str(hi-lo+1)
            data=b'' if req.method=='HEAD' else self.read(s,lo,hi-lo+1)[0]
            s.timings_ms['http_response_prepare_ms']=round((time.monotonic()-began)*1000,1)
            if s.qoe_id:
                try:
                    try:from .qoe_routes import server_stages
                    except ImportError:from qoe_routes import server_stages
                    server_stages(getattr(self.r,'qoe',None),s.qoe_id,s.asset_id,
                                  {'http_response_prepare_ms':s.timings_ms['http_response_prepare_ms']},s.profile or 'standard')
                except Exception:pass
            return Response(data,status_code=status,media_type='video/mp4',headers=headers)

class PreviewDeliveryHeaders:
    """Correlate preview delivery without changing other API responses."""
    def __init__(self, app):
        self.app=app

    async def __call__(self, scope, receive, send):
        if scope['type']!='http' or not scope.get('path','').startswith('/api/media/browser-previews'):
            return await self.app(scope,receive,send)
        import re, uuid
        from starlette.datastructures import MutableHeaders
        began=time.monotonic()
        request_id=uuid.uuid4().hex
        async def deliver(message):
            if message['type']=='http.response.start':
                headers=MutableHeaders(scope=message)
                content_range=headers.get('Content-Range','')
                if message['status']==416 and re.fullmatch(r'\*/[0-9]+',content_range):
                    headers['Content-Range']='bytes '+content_range
                trace=scope.get('state',{}).get('net_trace_id')
                headers['X-Request-ID']=request_id
                headers['X-BlackBox-Trace-ID']=trace if isinstance(trace,str) and re.fullmatch(r'[0-9a-f]{32}',trace) else request_id
                headers['Server-Timing']='app;dur=%.1f'%((time.monotonic()-began)*1000)
                headers['Access-Control-Expose-Headers']='X-Request-ID, X-BlackBox-Trace-ID, Server-Timing, Content-Range, Accept-Ranges'
            await send(message)
        await self.app(scope,receive,deliver)


def install(app,native,require_auth):
    app.add_middleware(PreviewDeliveryHeaders)
    broker=BrowserPreviews(native.r,native)
    native.browser_previews=broker
    try:from .durable_representations import install as install_durable
    except ImportError:from durable_representations import install as install_durable
    install_durable(app,native,require_auth)
    broker.durable=getattr(native,'durable',None)
    try:from .playback_preparation import install as install_preparation
    except ImportError:from playback_preparation import install as install_preparation
    install_preparation(app,native,broker,require_auth)
    def native_session(req,key):
        agent=native.authenticate(req)
        s=broker.get(key,agent)
        if not s.native_client:raise HTTPException(404,'Preview unavailable')
        return s
    def native_asset(req,b):
        agent=native.authenticate(req)
        with native.r.db() as db:
            row=db.execute('SELECT asset_id FROM native_assets WHERE agent_id=? AND local_id=? AND json_extract(payload,\'$.revision\')=?',
                           (agent,b.local_identifier,b.revision)).fetchone()
        if not row:raise HTTPException(404,'Native source unavailable')
        return agent,row[0]
    @app.post('/api/media/agent/shared-previews/availability')
    def native_availability(req:Request,b:NativePreviewOpen):
        _,asset=native_asset(req,b)
        return broker.availability(asset,b.revision,b.start)
    @app.post('/api/media/agent/shared-previews/open')
    def native_open(req:Request,b:NativePreviewOpen):
        agent,asset=native_asset(req,b)
        result=broker.open(OpenPreview(asset_id=asset,revision=b.revision,start=b.start,profile='standard'),
                           web_approval=True,native_agent=agent)
        with broker.lock:
            session=broker.get(result['session_id']);session.qoe_id=b.qoe_session_id
            return broker.view(session)
    @app.post('/api/media/agent/shared-previews/{key}/status')
    def native_status(req:Request,key:str):return broker.view(native_session(req,key))
    @app.post('/api/media/agent/shared-previews/{key}/allow-network')
    def native_network(req:Request,key:str):
        native_session(req,key);return broker.approve_network(key)
    @app.get('/api/media/agent/shared-previews/{key}/video')
    def native_video(req:Request,key:str):
        native_session(req,key);return broker.video(key,req)
    @app.post('/api/media/agent/shared-previews/{key}/close')
    def native_close(req:Request,key:str):
        native_session(req,key);broker.remove(key);return {'closed':True}
    @app.post('/api/media/browser-previews')
    def open_preview(req:Request,b:OpenPreview):
        began=time.monotonic()
        require_auth(req)
        req.state.net_trace_id=b.qoe_session_id
        authorized=time.monotonic()
        try:
            if b.profile and native.r.get(b.asset_id)['source']!='apple_photos':
                result=broker.open_file(b)
            else:result=broker.open(b,web_approval=bool(b.profile))
        except (ValueError,OSError):raise HTTPException(409,'Source disconnected or unavailable')
        with broker.lock:
            session=broker.get(result['session_id'])
            session.qoe_id=b.qoe_session_id
            session.timings_ms.update(authorization_ms=round((authorized-began)*1000,1),
                open_ms=round((time.monotonic()-authorized)*1000,1))
            return broker.view(session)
    @app.get('/api/media/browser-previews/{key}')
    def status(req:Request,key:str):
        require_auth(req)
        with broker.lock:
            session=broker.get(key)
            broker.refresh_materialized(session)
            req.state.net_trace_id=session.qoe_id
            return broker.view(session)
    @app.delete('/api/media/browser-previews/{key}')
    def close(req:Request,key:str):
        require_auth(req);broker.remove(key);return {'closed':True}
    @app.post('/api/media/browser-previews/{key}/timing')
    def browser_timing(req:Request,key:str,b:BrowserTiming):
        require_auth(req)
        with broker.lock:
            session=broker.get(key)
            session.timings_ms.setdefault('browser_'+b.event+'_ms',b.elapsed_ms)
        return {'recorded':True}
    @app.api_route('/api/media/browser-previews/{key}/video',methods=['GET','HEAD'])
    def video(req:Request,key:str):
        require_auth(req);return broker.video(key,req)
    @app.post('/api/media/agent/jobs/{key}/preview-offer')
    def indexed_offer(req:Request,key:str):
        agent=native.authenticate(req)
        return {'needed':broker.indexed_offer(agent,key)}

    @app.post('/api/media/agent/jobs/{key}/preview-cache')
    async def indexed_cache(req:Request,key:str):
        agent=await asyncio.to_thread(native.authenticate,req)
        if not await asyncio.to_thread(broker.indexed_offer,agent,key):
            return {'cached':False}
        body=bytearray()
        async for chunk in req.stream():
            if len(body)+len(chunk)>4_100_000:raise HTTPException(413,'Preview exceeds policy limit')
            body.extend(chunk)
        try:
            value=json.loads(body)
            if not isinstance(value,dict) or set(value)!={'data'} or not isinstance(value['data'],str):
                raise ValueError()
            raw=base64.b64decode(value['data'],validate=True)
        except (ValueError,TypeError):raise HTTPException(422,'Invalid preview')
        return {'cached':await asyncio.to_thread(broker.publish_indexed,agent,key,raw)}

    @app.post('/api/media/agent/browser-previews/claim')
    def claim(req:Request):
        return broker.claim(native.authenticate(req))
    @app.post('/api/media/agent/browser-previews/{key}/active')
    def active(req:Request,key:str):
        agent=native.authenticate(req)
        with broker.lock:return {'active':broker.get(key,agent).state=='claimed'}
    @app.post('/api/media/agent/browser-previews/{key}/availability')
    def availability(req:Request,key:str,b:AvailabilityReceipt):
        return broker.probe_receipt(native.authenticate(req),key,b.state)
    @app.post('/api/media/agent/browser-previews/{key}/phase')
    def phase(req:Request,key:str,b:PhaseReceipt):
        return broker.phase(native.authenticate(req),key,b.phase,b.source_bytes,b.preview_size,b.timings_ms)
    @app.post('/api/media/agent/browser-previews/{key}/chunk')
    def chunk(req:Request,key:str,b:Chunk):
        return broker.receive(native.authenticate(req),key,b)
    @app.post('/api/media/browser-previews/{key}/allow-network')
    def allow_network(req:Request,key:str):
        require_auth(req);return broker.approve_network(key)
    @app.post('/api/media/agent/browser-previews/{key}/network-required')
    def network_required(req:Request,key:str):
        return broker.network_required(native.authenticate(req),key)
    @app.post('/api/media/agent/browser-previews/{key}/fail')
    def fail(req:Request,key:str,b:FailureReceipt|None=None):
        return broker.fail(native.authenticate(req),key,b.reason if b else 'unavailable',
                           b.details.model_dump(exclude_none=True) if b and b.details else None)
