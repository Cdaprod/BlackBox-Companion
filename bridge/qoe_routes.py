"""Authenticated, best effort QoE ingestion and owner diagnostics."""
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
try:
    from .qoe import Event, QoEStore
except ImportError:
    from qoe import Event, QoEStore

class Batch(BaseModel):
    model_config=ConfigDict(extra='forbid')
    events:list[Event]=Field(min_length=1,max_length=64)

def install(app, require_auth, runtime, native, store):
    @app.post('/api/qoe/events')
    def ingest(req:Request, body:Batch):
        require_auth(req)
        try:
            for e in body.events:
                if e.platform!='web' or e.clock_domain!='client':raise ValueError()
                runtime.get(e.asset_id)
            return {'accepted':store.submit(body.events)}
        except (ValueError,KeyError):raise HTTPException(403,'Invalid playback evidence')
    @app.post('/api/media/agent/qoe')
    def native_ingest(req:Request, body:Batch):
        agent=native.authenticate(req)
        try:
            for e in body.events:
                asset=runtime.get(e.asset_id)
                if e.platform!='native' or e.clock_domain!='native' or not native.browser_previews.source(
                        e.asset_id,asset['revision'],agent):raise ValueError()
            return {'accepted':store.submit(body.events)}
        except (ValueError,KeyError):raise HTTPException(403,'Invalid playback evidence')
    @app.get('/api/qoe/sessions/{session}')
    def session_details(req:Request,session:str):
        require_auth(req)
        if len(session)!=32 or any(c not in '0123456789abcdef' for c in session):
            raise HTTPException(404,'Session unavailable')
        result=store.session(session)
        if result is None:raise HTTPException(404,'Session unavailable')
        return result
    @app.get('/api/qoe/summary')
    def summary(req:Request, group:str|None=None, limit:int=1000):
        require_auth(req)
        try:return store.summary(limit,group)
        except ValueError:raise HTTPException(422,'Invalid grouping')

def server_stages(store, session, asset, timings, profile='standard', cache='unknown', source='unknown'):
    if not session:return
    if cache=='server':timings={**timings,'source_acquisition_avoided_ms':0}
    import time,hashlib
    mapping={'authorization_ms':'authorization','cache_lookup_ms':'cache_lookup',
             'native_source_ms':'photokit_resolution','cloud_acquisition_ms':'icloud_retrieval',
             'claimed_ms':'agent_queue','native_upload_ms':'native_upload','source_catalog_and_cache_ms':'source_catalog','source_resolution_ms':'local_availability',
             'local_fast_ms':'local_availability',
             'temporary_staging_ms':'source_staging','encoder_queue_ms':'encoder_queue',
             'ffmpeg_start_ms':'encoder_admission','proxy_encoding_ms':'encoding',
             'proxy_validation_ms':'proxy_validation','cache_publication_ms':'cache_publication',
             'native_export_ms':'source_staging','http_response_prepare_ms':'http_response',
             'source_acquisition_avoided_ms':'source_acquisition_avoided'}
    events=[]
    for i,(key,stage) in enumerate(mapping.items()):
        value=timings.get(key)
        if not isinstance(value,(int,float)) or not 0<=value<=600000:continue
        span=hashlib.sha256((session+key).encode()).hexdigest()[:16]
        events.append(Event(session_id=session,trace_id=session[:32],span_id=span,sequence=50000+i,
            platform='proxy',asset_id=asset,profile=profile,cache=cache,source=source,kind='stage',
            clock_domain='server',monotonic_ms=time.monotonic()*1000,elapsed_ms=value,stage=stage,
            **({'source_bytes':timings['source_acquired_bytes']} if key=='cloud_acquisition_ms'
               and type(timings.get('source_acquired_bytes')) is int
               and 0<timings['source_acquired_bytes']<=2**40 else {})))
    if events:store.submit(events)
