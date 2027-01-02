"""Local, bounded QoE evidence. Times are elapsed within a single clock domain."""
from __future__ import annotations
import hashlib
import hmac
import json
import math
import os
import queue
import secrets
import shutil
import sqlite3
import threading
import time
from collections import Counter
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

State = Literal['IDLE','REQUESTED','CACHE_LOOKUP','SOURCE_RESOLUTION','ADMISSION','ACQUIRING',
                'ENCODING','TRANSFERRING','DECODING','PLAYING','PAUSED','BUFFERING','SEEKING',
                'ENDED','CANCELLED','FAILED']
Platform = Literal['web','native','mcp','proxy','photokit']
TERMINAL = {'ENDED','CANCELLED','FAILED'}
# Pipeline stages may overlap or be skipped on a cache hit. Player state changes
# are checked separately from pipeline observations.
PLAYER = {
    'PLAYING': {'PAUSED','BUFFERING','SEEKING',*TERMINAL},
    'PAUSED': {'PLAYING','BUFFERING','SEEKING',*TERMINAL},
    'BUFFERING': {'PLAYING','PAUSED','SEEKING',*TERMINAL},
    'SEEKING': {'PLAYING','PAUSED','BUFFERING',*TERMINAL},
}
PIPELINE = {'REQUESTED','CACHE_LOOKUP','SOURCE_RESOLUTION','ADMISSION','ACQUIRING',
            'ENCODING','TRANSFERRING','DECODING'}
STAGES = {'authorization','cache_lookup','agent_dispatch','agent_queue','photokit_resolution',
          'local_availability','cloud_admission','icloud_retrieval','source_staging','encoder_admission',
          'encoder_queue','encoding','proxy_validation','native_upload','source_catalog','cache_publication','http_response','source_acquisition_avoided',
          'mcp_transfer','client_assembly','decoder','first_frame','cleanup','search','seek','replay'}
EVENTS = {'state','stage','first_frame','seek','replay','frames','transfer','poster','fullscreen','visual','resources','terminal'}
ERRORS = {'none','admission_denied','source_unavailable','source_budget','disk_budget','authorization',
          'timeout','encoder','transport','decoder','cancelled','expired','unknown'}

class Event(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    schema_version: Literal[1]=1
    session_id: str=Field(pattern=r'^[0-9a-f]{32,64}$')
    trace_id: str=Field(pattern=r'^[0-9a-f]{32}$')
    span_id: str=Field(pattern=r'^[0-9a-f]{16}$')
    sequence: int=Field(ge=0,le=100000)
    platform: Platform
    # The server pseudonymizes this field before persistence.
    asset_id: str=Field(pattern=r'^[0-9a-f]{32,64}$')
    build: str=Field(default='unknown',pattern=r'^(unknown|[0-9a-f]{7,64})$')
    widget_revision: str=Field(default='unknown',pattern=r'^(unknown|[0-9a-f]{7,64})$')
    profile: Literal['economy','standard','expanded','original','unknown']='unknown'
    source: Literal['local','cloud','unknown','unavailable']='unknown'
    cache: Literal['hit','miss','browser','server','generating','unknown']='unknown'
    orientation: Literal['portrait','landscape','unknown']='unknown'
    codec: Literal['h264','hevc','vp9','av1','other','unknown']='unknown'
    kind: str=Field(pattern=r'^(state|stage|first_frame|seek|replay|frames|transfer|poster|fullscreen|visual|resources|terminal)$')
    clock_domain: Literal['client','server','native']='client'
    monotonic_ms: float=Field(ge=0,le=1e15)
    elapsed_ms: float|None=Field(default=None,ge=0,le=600000)
    stage: str|None=Field(default=None,pattern=r'^[a-z_]+$')
    state: State|None=None
    duration_ms: float|None=Field(default=None,ge=0,le=86400000)
    position_ms: float|None=Field(default=None,ge=0,le=86400000)
    bytes: int|None=Field(default=None,ge=0,le=2**40)
    prefetch_hit: bool|None=None
    prefetch_bytes: int|None=Field(default=None,ge=0,le=2**40)
    prefetch_waste_bytes: int|None=Field(default=None,ge=0,le=2**40)
    # PhotoKit resource bytes staged, distinct from proxy transport bytes.
    source_bytes: int|None=Field(default=None,ge=0,le=2**40)
    requests: int|None=Field(default=None,ge=0,le=100000)
    encoded_bytes: int|None=Field(default=None,ge=0,le=2**40)
    concurrency: int|None=Field(default=None,ge=1,le=64)
    request_attempts: int|None=Field(default=None,ge=0,le=100000)
    request_p95_ms: float|None=Field(default=None,ge=0,le=600000)
    request_max_ms: float|None=Field(default=None,ge=0,le=600000)
    width: int|None=Field(default=None,ge=1,le=32768)
    height: int|None=Field(default=None,ge=1,le=32768)
    quality_score: float|None=Field(default=None,ge=0,le=100)
    quality_model: Literal['vmaf_v0_6_1']|None=None
    cpu_ms: float|None=Field(default=None,ge=0,le=600000)
    peak_rss_bytes: int|None=Field(default=None,ge=0,le=2**44)
    temporary_bytes: int|None=Field(default=None,ge=0,le=2**44)
    total_frames: int|None=Field(default=None,ge=0,le=10**9)
    dropped_frames: int|None=Field(default=None,ge=0,le=10**9)
    error: str=Field(default='none',pattern=r'^[a-z_]+$')
    retry: Literal['yes','no','unknown']='unknown'
    cancellation: Literal['user','switch','background','timeout','teardown','unknown']|None=None
    outcome: Literal['success','failure','denied','cancelled','unknown']|None=None
    measurement: Literal['presented','decoded','ready','unknown']='unknown'

    def validate_semantics(self):
        if self.stage is not None and self.stage not in STAGES: raise ValueError('unknown stage')
        if self.error not in ERRORS: raise ValueError('unknown error')
        if self.kind=='state' and self.state is None: raise ValueError('state required')
        if self.kind=='terminal' and self.outcome is None: raise ValueError('outcome required')
        if self.kind=='visual' and (self.quality_score is None or self.quality_model is None):
            raise ValueError('visual model required')
        if self.dropped_frames is not None and (self.total_frames is None or self.dropped_frames>self.total_frames):
            raise ValueError('invalid frame counters')

def transition_allowed(previous, current):
    if previous==current:return True
    if previous in TERMINAL:return False
    if current in TERMINAL:return previous!='IDLE'
    if previous=='IDLE':return current=='REQUESTED'
    if previous in PIPELINE:return current in PIPELINE|{'PLAYING','PAUSED','BUFFERING','SEEKING'}
    return current in PLAYER.get(previous,set())

def percentile(values, p):
    if not values:return None
    v=sorted(values)
    # Nearest rank; no invented precision for small samples.
    return round(v[max(0,math.ceil(p*len(v))-1)],3)

def distribution(values):
    return {'n':len(values),**{f'p{int(p*100)}':percentile(values,p) for p in (.5,.75,.95,.99)}}

def aggregate(rows):
    """One row per session; missing measurements remain missing."""
    n=len(rows); outcomes=Counter(r.get('outcome','unknown') for r in rows)
    eligible=n-outcomes['denied']
    started=sum(bool(r.get('started')) for r in rows)
    def rate(a,b):return round(a/b,5) if b else None
    def dist(k):return distribution([r[k] for r in rows if r.get(k) is not None])
    playback=sum(r.get('play_ms',0) for r in rows)
    buffering=sum(r.get('buffer_ms',0) for r in rows)
    total=sum(r.get('total_frames',0) for r in rows); dropped=sum(r.get('dropped_frames',0) for r in rows)
    visual=[r['visual_vmaf'] for r in rows if r.get('visual_vmaf') is not None]
    posters=[r['poster'] for r in rows if r.get('poster') in ('success','failure')]
    fullscreen=[r['fullscreen'] for r in rows if r.get('fullscreen') in ('success','failure')]
    bitrates=[8*r['bytes']*1000/r['duration_ms'] for r in rows if r.get('bytes') is not None and r.get('duration_ms',0)>0]
    prefetch=[r['prefetch_hit'] for r in rows if r.get('prefetch_hit') is not None]
    return {'sessions':n,'outcomes':dict(outcomes),'eligible':eligible,
            'prefetch_samples':len(prefetch),'prefetch_hit_rate':rate(sum(prefetch),len(prefetch)),
            'prefetch_bytes':sum(r.get('prefetch_bytes',0) for r in rows),
            'prefetch_waste_bytes':sum(r.get('prefetch_waste_bytes',0) for r in rows),
            'visual_vmaf':distribution(visual),'effective_bitrate_bps':distribution(bitrates),
            'poster_available':rate(posters.count('success'),len(posters)),'poster_samples':len(posters),
            'fullscreen_success':rate(fullscreen.count('success'),len(fullscreen)),'fullscreen_samples':len(fullscreen),
            'cpu_ms':dist('cpu_ms'),'peak_rss_bytes':dist('peak_rss_bytes'),'temporary_bytes':dist('temporary_bytes'),
            'eligible_startup_success':rate(sum(bool(r.get('started')) for r in rows if r.get('outcome')!='denied'),eligible),'owner_intent_startup_success':rate(started,n),
            'owner_intent_success':rate(sum(bool(r.get('started')) and r.get('outcome')=='success' for r in rows),n),
            'startup_failure':rate(sum(r.get('outcome')=='failure' and not r.get('started') for r in rows),eligible),
            'abandonment':rate(sum(r.get('outcome')=='cancelled' and not r.get('started') for r in rows),n),
            'playback_failure':rate(sum(r.get('outcome')=='failure' and r.get('started',False) for r in rows),n),
            'completion':rate(sum(r.get('completed',False) and r.get('started',False) for r in rows),started),
            'ttff_ms':dist('ttff_ms'),'startup_ms':dist('startup_ms'),'seek_ms':dist('seek_ms'),'replay_ms':dist('replay_ms'),
            'source_ms':dist('source_ms'),'cloud_ms':dist('cloud_ms'),'encoding_ms':dist('encoding_ms'),
            'transfer_bytes':dist('bytes'),'encoded_bytes':dist('encoded_bytes'),
            'source_acquired_bytes':dist('source_bytes'),
            'requests':dist('requests'),'request_attempts':dist('request_attempts'),
            'request_p95_ms':dist('request_p95_ms'),'concurrency':dist('concurrency'),
            'transfer_ms':dist('transfer_ms'),
            'request_amplification':distribution([r['request_attempts']/r['requests'] for r in rows
                if r.get('request_attempts') is not None and r.get('requests',0)>0]),
            'byte_amplification':distribution([r['encoded_bytes']/r['bytes'] for r in rows
                if r.get('encoded_bytes') is not None and r.get('bytes',0)>0]),
            'buffer_count':sum(r.get('buffer_count',0) for r in rows),
            'buffer_ms':buffering,'rebuffer_ratio':rate(buffering,playback+buffering),
            'dropped_frame_ratio':rate(dropped,total),
            'source_acquisition_avoided':sum('source_acquisition_avoided' in r.get('stages_ms',{}) for r in rows),
            'cache_observed':sum(r.get('cache','unknown')!='unknown' for r in rows),
            'cache_reuse_ratio':rate(sum(r.get('cache') in ('browser','server') for r in rows),
                                    sum(r.get('cache','unknown')!='unknown' for r in rows)),
            'cache_hit_ratio':rate(sum(r.get('cache') in ('hit','browser','server') for r in rows),
                                   sum(r.get('cache','unknown')!='unknown' for r in rows)),
            'first_frame_coverage':sum(r.get('ttff_ms') is not None for r in rows),
            'readiness_coverage':sum(bool(r.get('readiness_observed')) for r in rows),
            'presentation_coverage':sum(r.get('measurement')=='presented' for r in rows),
            'frame_counter_samples':sum(r.get('total_frames',0)>0 for r in rows),
            'stages':{stage:distribution([r['stages_ms'][stage] for r in rows if stage in r.get('stages_ms',{})])
                      for stage in sorted({k for r in rows for k in r.get('stages_ms',{})})}}

def score(summary):
    """Unvalidated engineering dimensions; absent evidence never becomes a score."""
    success=summary.get('owner_intent_success')
    ttff=summary.get('ttff_ms',{}).get('p95')
    ratio=summary.get('rebuffer_ratio')
    seek=summary.get('seek_ms',{}).get('p95')
    clamp=lambda x:max(0,min(100,round(x,1)))
    return {'version':1,'reliability':None if success is None else clamp(success*100),
            'startup':None if ttff is None else clamp(100*min(1,2000/max(1,ttff))),
            'smoothness':None if ratio is None else clamp(100*(1-ratio)),
            'visual':summary['visual_vmaf']['p50'] if summary.get('visual_vmaf',{}).get('n') else None,
            'interaction':None if seek is None else clamp(100*min(1,250/max(1,seek)))}

def quality_objectives(summary, searches, rows):
    # Reporting only: a small sample is never a release approval.
    def objective(name,value,n,target,lower=True):
        state='insufficient' if n<20 or value is None else ('met' if (value<=target if lower else value>=target) else 'missed')
        return {'name':name,'value':value,'n':n,'target':target,'status':state}
    local=[r['ttff_ms'] for r in rows if r.get('source')=='local' and r.get('cache')=='miss'
           and r.get('ttff_ms') is not None]
    cached_seek=[r['seek_ms'] for r in rows if r.get('cache') in ('browser','server','hit')
                 and r.get('seek_ms') is not None]
    browser_replay=[r['replay_ms'] for r in rows if r.get('platform') in ('web','mcp') and r.get('replay_ms') is not None]
    ttff=distribution(local);seek=distribution(cached_seek);replay=distribution(browser_replay)
    return [objective('eligible_startup_success',summary['eligible_startup_success'],summary['eligible'],.99,False),
            objective('local_cold_ttff_p95_ms',ttff['p95'],ttff['n'],2000),
            objective('replay_p95_ms',replay['p95'],replay['n'],100),
            objective('seek_p95_ms',seek['p95'],seek['n'],250),
            objective('search_p95_ms',percentile([r['elapsed_ms'] for r in searches],.95),len(searches),500),
            objective('fullscreen_success',summary['fullscreen_success'],summary['fullscreen_samples'],.99,False)]

def quality_worklist(objectives, rows):
    """Describe bounded review tasks; missing evidence is never a passing result."""
    investigations={
        'eligible_startup_success':'Inspect failed startup stages and source admission',
        'local_cold_ttff_p95_ms':'Compare local source, queue, encode and decode spans',
        'replay_p95_ms':'Check whether replay reuses the active media representation',
        'seek_p95_ms':'Compare seek-to-frame timing by cache and delivery mode',
        'search_p95_ms':'Inspect search stage latency by platform',
        'fullscreen_success':'Inspect host transition failures by platform',
    }
    builds=sorted({str(r['build']) for r in rows if r.get('build')})[:8]
    pending=sorted((o for o in objectives if o['status'] in ('missed','insufficient')),
                   key=lambda o:(o['status']!='missed',o['name']))
    return [{**o,'task':{
        'kind':'investigate' if o['status']=='missed' else 'collect_evidence',
        'baseline_builds':builds,'measurement':o['name'],
        'reproduction':'Query /api/qoe/summary and group by platform, source or cache; retain cohort counts',
        'proposed_correction':investigations.get(o['name'],'Review the measured stage'),
        'expected_improvement':'Meet the recorded objective on a matched cohort',
        'resource_constraints':'Preserve authorization, storage, concurrency and retrieval limits',
        'regression_criteria':'Compare matched cohorts and required tests; report missing evidence',
        'qualification':'Independent platform and release gates required',
        'after':None,'automatic_activation':False
    }} for o in pending]

def reduce_events(events):
    """Rebuild from sequence order so late events cannot double count."""
    row={'outcome':'unknown','cache':'unknown','started':False,'completed':False}
    state='IDLE'; last_play=None; last_buffer=None
    for e in sorted(events,key=lambda x:x['sequence']):
        for k in ('platform','build','widget_revision','profile','source','cache','orientation','codec'):
            if k=='platform' and e.get('platform') in ('proxy','photokit') and 'platform' in row:continue
            if e.get(k) not in (None,'unknown'):row[k]=e[k]
        kind=e['kind']; ms=e.get('elapsed_ms')
        if e.get('source_bytes') is not None:row['source_bytes']=e['source_bytes']
        if kind=='first_frame' and ms is not None:
            measurement=e.get('measurement','unknown')
            if 'startup_ms' not in row:row.update(startup_ms=ms,measurement=measurement)
            if measurement in ('presented','decoded') and 'ttff_ms' not in row:
                row.update(ttff_ms=ms,measurement=measurement,started=True)
            elif measurement=='ready':row['readiness_observed']=True
        if kind=='stage' and ms is not None:
            if e.get('stage'):row.setdefault('stages_ms',{})[e['stage']]=ms
            key={'photokit_resolution':'source_ms','icloud_retrieval':'cloud_ms','encoding':'encoding_ms',
                 'seek':'seek_ms','replay':'replay_ms'}.get(e.get('stage'))
            if key:row[key]=ms
        if kind in ('seek','replay') and ms is not None:row[kind+'_ms']=ms
        if kind=='stage' and e.get('stage')=='decoder':
            for k in ('width','height','duration_ms','orientation'):
                if e.get(k) is not None:row[k]=e[k]
            if row.get('duration_ms'):
                row['duration_bucket']='short' if row['duration_ms']<10000 else 'medium' if row['duration_ms']<60000 else 'long'
        if kind in ('poster','fullscreen') and e.get('outcome') is not None:row[kind]=e['outcome']
        if kind=='visual' and e.get('quality_model')=='vmaf_v0_6_1':row['visual_vmaf']=e.get('quality_score')
        if kind=='resources':
            for k in ('cpu_ms','peak_rss_bytes','temporary_bytes','prefetch_hit','prefetch_bytes','prefetch_waste_bytes'):
                if e.get(k) is not None:row[k]=e[k]
        if kind=='transfer':
            if ms is not None:row['transfer_ms']=ms
            if e.get('bytes') is not None:row['bytes']=e['bytes']
            if e.get('requests') is not None:row['requests']=e['requests']
            for k in ('encoded_bytes','concurrency','request_attempts','request_p95_ms','request_max_ms'):
                if e.get(k) is not None:row[k]=e[k]
        if kind=='frames':
            for k in ('total_frames','dropped_frames'):
                if e.get(k) is not None:row[k]=e[k]
        if kind=='state':
            new=e.get('state')
            if not new or not transition_allowed(state,new):continue
            # Only client clock timestamps can measure client player intervals.
            if e.get('clock_domain') in ('client','native'):
                t=e['monotonic_ms']
                if last_play is not None and state=='PLAYING' and t>=last_play:
                    row['play_ms']=row.get('play_ms',0)+t-last_play
                if last_buffer is not None and state=='BUFFERING' and t>=last_buffer:
                    row['buffer_ms']=row.get('buffer_ms',0)+t-last_buffer
                last_play=t if new=='PLAYING' else None
                last_buffer=t if new=='BUFFERING' else None
            if new=='BUFFERING' and state!='BUFFERING':row['buffer_count']=row.get('buffer_count',0)+1
            # Playing alone does not establish a decoded or presented frame.
            if new=='ENDED':row.update(completed=True,outcome='success')
            if new=='FAILED':row['outcome']='failure'
            if new=='CANCELLED':row['outcome']='cancelled'
            state=new
        if kind=='terminal':
            row['outcome']=e['outcome'];row['error']=e.get('error','none')
            if e.get('cancellation'):row['cancellation']=e['cancellation']
            if e['outcome']=='success':row['completed']=True
    row['state']=state
    return row

class QoEStore:
    """Best effort bounded writer using the existing inventory database."""
    def __init__(self, inventory, capacity=2048, raw_days=7, session_days=30, benchmark_days=180):
        self.inventory=inventory
        self.raw_days=raw_days;self.session_days=session_days;self.benchmark_days=benchmark_days
        self.queue=queue.Queue(maxsize=capacity)
        self.dropped=0;self.errors=0;self._thread=None;self._lock=threading.Lock()
        self._key=None;self._last_prune=0;self._schema_lock=threading.Lock();self._schema_ready=False
    def _schema(self, db):
        if self._schema_ready:return
        with self._schema_lock:
            if self._schema_ready:return
            db.executescript("""
            CREATE TABLE IF NOT EXISTS qoe_migrations(version INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS qoe_keys(id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS qoe_events(session TEXT, sequence INTEGER, received REAL, payload TEXT NOT NULL,
              PRIMARY KEY(session,sequence));
            CREATE INDEX IF NOT EXISTS qoe_events_received ON qoe_events(received);
            CREATE TABLE IF NOT EXISTS qoe_sessions(session TEXT PRIMARY KEY, asset TEXT NOT NULL, updated REAL,
              payload TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS qoe_sessions_updated ON qoe_sessions(updated);
            CREATE TABLE IF NOT EXISTS qoe_benchmarks(id TEXT PRIMARY KEY, created REAL, payload TEXT NOT NULL);
            """)
            db.execute('INSERT OR IGNORE INTO qoe_keys VALUES(1,?)',(secrets.token_bytes(32),))
            db.execute('INSERT OR IGNORE INTO qoe_migrations VALUES(1)')
            self._key=bytes(db.execute('SELECT secret FROM qoe_keys WHERE id=1').fetchone()[0])
            db.commit()
            self._schema_ready=True
    def _pseudo(self, domain, value):
        return hmac.new(self._key,(domain+':'+value).encode(),hashlib.sha256).hexdigest()
    def submit(self, events):
        if len(events)>64:return False
        try:
            for e in events:e.validate_semantics()
            with self._lock:
                if self._thread is None:
                    self._thread=threading.Thread(target=self._run,daemon=True,name='blackbox-qoe')
                    self._thread.start()
            self.queue.put_nowait(tuple(events));return True
        except (ValueError,RuntimeError,queue.Full):
            self.dropped+=len(events);return False
    def measurement(self, kind, elapsed_ms, platform):
        if kind not in ('search',) or platform not in ('web','native','mcp','proxy') or not 0<=elapsed_ms<=600000:
            return False
        try:
            with self._lock:
                if self._thread is None:
                    self._thread=threading.Thread(target=self._run,daemon=True,name='blackbox-qoe')
                    self._thread.start()
            self.queue.put_nowait(({'kind':kind,'elapsed_ms':elapsed_ms,'platform':platform},))
            return True
        except (RuntimeError,queue.Full):
            self.dropped+=1;return False
    def _benchmark(self, payload):
        parent=self.inventory.path.parent
        while not parent.exists() and parent!=parent.parent:parent=parent.parent
        if shutil.disk_usage(parent).free < 512*1024**2:raise OSError('Telemetry storage reserve')
        db=self.inventory.connect()
        try:
            with db:
                self._schema(db)
                db.execute('INSERT INTO qoe_benchmarks VALUES(?,?,?)',
                           (secrets.token_hex(16),time.time(),json.dumps(payload)))
                db.execute('DELETE FROM qoe_benchmarks WHERE created<?',
                           (time.time()-self.benchmark_days*86400,))
                db.execute('DELETE FROM qoe_benchmarks WHERE id IN (SELECT id FROM qoe_benchmarks ORDER BY created DESC LIMIT -1 OFFSET 5000)')
        finally:db.close()
    def _run(self):
        while True:
            batch=self.queue.get()
            try:
                if batch is None:return
                if batch and isinstance(batch[0],dict):self._benchmark(batch[0])
                else:self.persist(batch)
            except Exception:
                # Telemetry is never allowed to terminate playback or its writer.
                self.errors+=1
            finally:self.queue.task_done()
    def persist(self, events):
        parent=self.inventory.path.parent
        while not parent.exists() and parent!=parent.parent:parent=parent.parent
        if shutil.disk_usage(parent).free < 512*1024**2:
            raise OSError('Telemetry storage reserve')
        db=self.inventory.connect()
        try:
            with db:
                self._schema(db)
                now=time.time(); touched=set()
                for e in events:
                    e.validate_semantics()
                    payload=e.model_dump(exclude_none=True)
                    session=self._pseudo('session',e.session_id)
                    asset=self._pseudo('asset',e.asset_id)
                    payload.update(session_id=session,asset_id=asset,trace_id=self._pseudo('trace',e.trace_id),
                                   span_id=self._pseudo('span',e.span_id))
                    if db.execute('SELECT count(*) FROM qoe_events WHERE session=?',(session,)).fetchone()[0]>=1024:
                        continue
                    cur=db.execute('INSERT OR IGNORE INTO qoe_events VALUES(?,?,?,?)',
                                   (session,e.sequence,now,json.dumps(payload,separators=(',',':'))))
                    if cur.rowcount:touched.add((session,asset))
                for session,asset in touched:
                    seq=[json.loads(r[0]) for r in db.execute('SELECT payload FROM qoe_events WHERE session=? ORDER BY sequence LIMIT 4096',(session,))]
                    if not seq:continue
                    # Reject mixed-asset sessions rather than attributing to another asset.
                    if any(e['asset_id']!=asset for e in seq):continue
                    summary=reduce_events(seq)
                    db.execute('INSERT OR REPLACE INTO qoe_sessions VALUES(?,?,?,?)',
                               (session,asset,now,json.dumps(summary,separators=(',',':'))))
                if now-self._last_prune>3600:
                    db.execute('DELETE FROM qoe_events WHERE received<?',(now-self.raw_days*86400,))
                    db.execute('DELETE FROM qoe_sessions WHERE updated<?',(now-self.session_days*86400,))
                    db.execute('DELETE FROM qoe_benchmarks WHERE created<?',(now-self.benchmark_days*86400,))
                    db.execute('DELETE FROM qoe_events WHERE rowid IN (SELECT rowid FROM qoe_events ORDER BY received DESC LIMIT -1 OFFSET 100000)')
                    db.execute('DELETE FROM qoe_sessions WHERE session IN (SELECT session FROM qoe_sessions ORDER BY updated DESC LIMIT -1 OFFSET 20000)')
                    self._expire(db,now-600)
                    self._last_prune=now
        finally:db.close()
    def summary(self, limit=1000, group=None):
        allowed={'platform','build','source','cache','orientation','profile','codec','duration_bucket'}
        if group and group not in allowed:raise ValueError('invalid group')
        db=self.inventory.connect()
        try:
            with db:
                self._schema(db)
                rows=[json.loads(r[0]) for r in db.execute('SELECT payload FROM qoe_sessions ORDER BY updated DESC LIMIT ?',
                                                           (max(1,min(limit,10000)),))]
            groups={}
            if group:
                for row in rows:groups.setdefault(row.get(group,'unknown'),[]).append(row)
            with db:
                search=[json.loads(r[0]) for r in db.execute('SELECT payload FROM qoe_benchmarks ORDER BY created DESC LIMIT 5000')]
            search=[r for r in search if r.get('kind')=='search']
            combined=aggregate(rows)
            objectives=quality_objectives(combined,search,rows)
            # Handoff consumes verified deficits first; sparse evidence stays visible.
            worklist=quality_worklist(objectives,rows)
            return {'objectives':objectives,'quality_worklist':worklist,'search_ms':distribution([r['elapsed_ms'] for r in search]),
                    'search_by_platform':{p:distribution([r['elapsed_ms'] for r in search if r['platform']==p])
                                          for p in sorted({r['platform'] for r in search})},
                    'summary':combined,'scores':score(combined),
                    'groups':{k:aggregate(v) for k,v in groups.items()},'dropped':self.dropped,'write_errors':self.errors}
        finally:db.close()
    def session(self, session):
        db=self.inventory.connect()
        try:
            with db:
                self._schema(db)
                row=db.execute('SELECT payload FROM qoe_sessions WHERE session=?',
                               (self._pseudo('session',session),)).fetchone()
                return json.loads(row[0]) if row else None
        finally:db.close()
    def _expire(self, db, cutoff):
        for session,payload in db.execute('SELECT session,payload FROM qoe_sessions WHERE updated<?',(cutoff,)).fetchall():
            row=json.loads(payload)
            if row.get('state') in TERMINAL or row.get('outcome')!='unknown':continue
            row.update(outcome='failure',state='FAILED',expired=True,error='expired')
            db.execute('UPDATE qoe_sessions SET payload=? WHERE session=?',(json.dumps(row),session))
    def reconcile(self, age_seconds=600):
        """Expire unfinished sessions as unknown failures; never infer successful playback."""
        db=self.inventory.connect()
        try:
            with db:
                self._schema(db)
                self._expire(db,time.time()-age_seconds)
        finally:db.close()
