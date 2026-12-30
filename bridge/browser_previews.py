"""Explicit-open temporary previews; network retrieval only after scoped owner approval."""
import base64
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
try:
    from .media_representations import PreviewCache, ProxyEncoder, ProxyFailure, representation_key
except ImportError:
    from media_representations import PreviewCache, ProxyEncoder, ProxyFailure, representation_key

MAX_BYTES=24*1024*1024
CHUNK_BYTES=512*1024
TTL=180
HEADERS={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}

class OpenPreview(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    asset_id:str=Field(pattern=r'^[0-9a-f]{64}$')
    revision:str=Field(min_length=1,max_length=200)
    start:float=Field(default=0,ge=0,strict=True)
    end:float|None=Field(default=None,gt=0,strict=True)
    profile:Literal['economy','standard','expanded']|None=None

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
    max_bytes:int=MAX_BYTES
    next_policy_attempt:float=0
    phase:str="resolving_source"
    phase_times:dict=field(default_factory=dict)
    created:float=field(default_factory=time.monotonic)
    source_bytes:int=0
    preview_size:int=0
    profile:str|None=None
    cache_key:tuple|None=None
    flight_key:tuple|None=None
    cancel:object=field(default_factory=threading.Event)
    ready_size:int=0

class BrowserPreviews:
    def __init__(self,runtime,native=None):
        self.r=runtime
        self.native=native or getattr(runtime,'native',None)
        self.lock=threading.RLock()
        self.sessions={}
        self.workers={}
        self.probes={}
        self.cache=PreviewCache()
        self.encoder=ProxyEncoder()
        self.flights={}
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
                        else:self.native.acquisition.finish(s.agent,s.acquisition['id'],len(s.data),'completed' if s.state=='ready' else 'failed')
                    except ValueError:pass
                s.data.clear()
                if s.timer:s.timer.cancel()
    def source(self,asset,revision,agent=None,local=None):
        sql="""SELECT n.agent_id,n.local_id,json_extract(n.payload,'$.duration') FROM native_assets n
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
        WHERE n.asset_id=? AND a.source='apple_photos' AND json_extract(n.payload,'$.revision')=?
        AND coalesce(json_extract(n.payload,'$.media_type'),'video')='video'"""
        args=[revision,asset,revision]
        if agent is not None:sql+=' AND n.agent_id=? AND n.local_id=?';args.extend([agent,local])
        else:sql+=' AND g.last_seen>?';args.append(time.time()-120)
        with self.r.db() as db:return db.execute(sql+' ORDER BY g.last_seen DESC LIMIT 1',args).fetchone()
    def get(self,key,agent=None):
        s=self.sessions.get(key)
        if not s or (agent is not None and s.agent!=agent):raise HTTPException(404,'Preview unavailable')
        if (s.interactive and not self.native.retrieval.can_access(s.asset_id,'personal_mcp')) or (s.acquisition and s.state!='unavailable' and not self.native.acquisition.active(s.agent,s.acquisition['id'])) or time.monotonic()>=s.expiry or not self.source(s.asset_id,s.revision,s.agent,s.local_id):
            self.remove(key);raise HTTPException(410,'Preview expired or source changed')
        return s
    def view(self,s):
        return {'session_id':s.key,'asset_id':s.asset_id,'revision':s.revision,'state':s.state,
                'start':s.start,'end':s.end,'source_duration':s.duration,
                'expires_in':max(0,int(s.expiry-time.monotonic())),
                'url':'/api/media/browser-previews/'+s.key+'/video' if s.state=='ready' else None,
                'representation':'temporary_local_preview','original_export':False,'network_allowed':s.network_allowed,'policy_managed':s.policy_managed,'failure_reason':s.failure_reason,'admission':s.admission,'profile':s.profile,
                'preview_bytes':self.size(s) if s.state=='ready' else 0,'cache_state':'server_cached' if s.cache_key else 'uncached'}
    def open(self,b,*,local_only=False,interactive=False,max_bytes=MAX_BYTES):
        if type(max_bytes) is not int or not 0<max_bytes<=MAX_BYTES:
            raise ValueError('Invalid preview byte limit')
        if local_only and interactive:raise ValueError('Conflicting preview policies')
        with self.lock:
            source=self.source(b.asset_id,b.revision)
            if not source:raise HTTPException(409,'No current local native source is available')
            agent,local,duration=source
            if time.monotonic()-self.workers.get(agent,float('-inf'))>120:
                raise HTTPException(409,'Browser preview worker not available; update the Mac Photos agent or try again shortly')
            if not isinstance(duration,(float,int)) or not 0<=b.start<duration:raise HTTPException(422,'Invalid preview interval')
            requested=duration if b.end is None else b.end
            if requested<=b.start or requested>duration+0.001:raise HTTPException(422,'Invalid preview interval')
            end=min(duration,requested,b.start+30)
            if len(self.sessions)>=4 or sum(s.agent==agent for s in self.sessions.values())>=2:raise HTTPException(429,'Preview capacity reached; close another preview')
            key=secrets.token_hex(24)
            s=Session(key,b.asset_id,b.revision,agent,local,b.start,end,duration,time.monotonic()+TTL)
            s.local_only=local_only
            s.interactive=interactive
            s.max_bytes=max_bytes
            s.profile=b.profile
            if s.profile:
                ck=representation_key(s.asset_id,s.revision,s.start,s.end,s.profile)
                hit=self.cache.acquire(ck)
                if hit:
                    s.cache_key=ck;s.ready_size=hit[0];s.state='ready';s.phase='ready'
                elif ck in self.flights:
                    s.flight_key=ck;s.state='waiting_shared';s.phase='preparing_preview'
                else:
                    s.flight_key=ck;self.flights[ck]=key
            service=getattr(self.native,'acquisition',None)
            if interactive:s.policy_managed=True
            elif service and not local_only:
                with self.r.db() as db:s.policy_managed=bool(service.read(db)['policy']['enabled'])
            self.sessions[key]=s
            s.timer=threading.Timer(TTL,self.remove,args=(key,));s.timer.daemon=True;s.timer.start()
            return self.view(s)
    def phase(self,agent,key,phase,source_bytes=0,preview_size=0):
        with self.lock:
            s=self.get(key,agent)
            order={"resolving_source":0,"retrieving_cloud":1,"preparing_preview":2,"uploading_preview":3}
            if s.state!="claimed" or phase not in order or source_bytes<0 or preview_size<0 or preview_size>MAX_BYTES:
                raise HTTPException(409,"Invalid preview phase")
            if phase=="retrieving_cloud" and not s.acquisition:
                raise HTTPException(409,"Cloud grant required")
            maximum=s.acquisition["max_source_bytes"] if s.acquisition else 0
            if source_bytes>maximum:raise HTTPException(413,"Source budget exceeded")
            if order[phase]>=order[s.phase]:
                s.phase=phase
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
        return s.ready_size if s.cache_key else len(s.data)
    def read(self,s,offset,length):
        if s.cache_key:return self.cache.read_range(s.cache_key,offset,length)
        return bytes(s.data[offset:offset+length]),len(s.data)
    def prepare_proxy(self,key,raw):
        with self.lock:
            s=self.sessions.get(key)
            if not s or not s.flight_key:return
            ck=s.flight_key;profile=s.profile;cancel=s.cancel;duration=s.end-s.start
        data=None;reason=''
        try:
            data=self.encoder.encode(raw,profile,0,duration,cancel)
        except ProxyFailure as exc:reason=str(exc)
        except (OSError,ValueError):reason='encoder_failed'
        with self.lock:
            if self.flights.get(ck)!=key:return
            self.flights.pop(ck,None)
            if data and not cancel.is_set() and not self.cache.put(ck,data,s.duration,s.end):
                # A concurrent publisher may already have supplied the same representation.
                with self.cache.lock:
                    exists=ck in self.cache.entries
                if not exists:reason='cache_capacity'
            for current in self.sessions.values():
                if current.flight_key!=ck:continue
                current.flight_key=None
                hit=self.cache.acquire(ck) if data and not cancel.is_set() and not reason else None
                if hit:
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
    def admit_policy(self,s):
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
            s.state='network_required'
            if s.policy_managed:self.admit_policy(s)
            return self.view(s)
    def approve_network(self,key):
        with self.lock:
            s=self.get(key)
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
        with self.lock:
            s=self.get(key)
            if s.state!='ready':raise HTTPException(409,'Preview not ready')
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
            return Response(data,status_code=status,media_type='video/mp4',headers=headers)

def install(app,native,require_auth):
    broker=BrowserPreviews(native.r,native)
    native.browser_previews=broker
    @app.post('/api/media/browser-previews')
    def open_preview(req:Request,b:OpenPreview):
        require_auth(req);return broker.open(b)
    @app.get('/api/media/browser-previews/{key}')
    def status(req:Request,key:str):
        require_auth(req)
        with broker.lock:return broker.view(broker.get(key))
    @app.delete('/api/media/browser-previews/{key}')
    def close(req:Request,key:str):
        require_auth(req);broker.remove(key);return {'closed':True}
    @app.api_route('/api/media/browser-previews/{key}/video',methods=['GET','HEAD'])
    def video(req:Request,key:str):
        require_auth(req);return broker.video(key,req)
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
        return broker.phase(native.authenticate(req),key,b.phase,b.source_bytes,b.preview_size)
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
