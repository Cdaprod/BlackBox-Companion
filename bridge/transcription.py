"""Source-bound on-device transcription, lexical retrieval and caption proposals.

Recognized text remains machine evidence. Importing it never approves publication
keywords or claims that an inferred topic/event is verified.
"""
import json
from pathlib import Path
import re
import subprocess
import threading
import time
try:
    from .render_plan import digest
except ImportError:
    from render_plan import digest


def speech_payload(segment,receipt):
    return {'value':segment['text'],'level':'L3','start_seconds':segment['start_us']/1000000,
            'end_seconds':segment['end_us']/1000000,'provenance':'apple_speech_on_device',
            'operator_verified':False,'modality':'audio','predicate':'spoken_text',
            'coverage':'recognized_words','transcript_id':receipt}


def speech_segment(db,identity,asset,revision):
    """Resolve an exact completed receipt and current, non-revoked native source."""
    if ':speech:' not in identity:return None
    receipt,slot=identity.rsplit(':speech:',1)
    if not slot.isdigit() or len(slot)>6 or str(int(slot))!=slot:return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcripts'").fetchone():return None
    row=db.execute("""SELECT t.payload FROM transcripts t JOIN media_assets a ON a.id=t.asset_id AND a.revision=t.revision
        WHERE t.id=? AND t.asset_id=? AND t.revision=? AND t.state='completed'
        AND EXISTS(SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
          WHERE n.asset_id=t.asset_id AND json_extract(n.payload,'$.revision')=t.revision)""",(receipt,asset,revision)).fetchone()
    if not row:return None
    try:
        record=json.loads(row[0]);segment=record['segments'][int(slot)]
        if (record['id'],record['asset_id'],record['revision'],record['state'])!=(receipt,asset,revision,'completed'):return None
        if record.get('engine')!='apple_speech_on_device' or record.get('cloud_used') is not False:return None
        if record.get('native_audio_owner'):
            owner=record['native_audio_owner']
            if not db.execute("""SELECT 1 FROM audio_grants g JOIN media_agents a ON a.id=g.owner AND a.revoked=0
                JOIN native_assets n ON n.agent_id=g.owner AND n.asset_id=?
                WHERE g.owner=? AND g.enabled=1 AND g.speech=1 AND g.epoch=?
                AND json_extract(n.payload,'$.revision')=?""",(asset,owner,record.get('grant_epoch'),revision)).fetchone():return None
        start,end,value=segment['start_us'],segment['end_us'],segment['text']
        if type(start) is not int or type(end) is not int or not 0<=start<end or not isinstance(value,str) or not value.strip() or len(value)>500:return None
        return speech_payload(segment,receipt)
    except (ValueError,TypeError,KeyError,IndexError):return None


def speech_record_active(db,identity,asset,revision,payload):
    expected=speech_segment(db,identity,asset,revision)
    if not expected:return False
    # Historical lexical records predate the explicit predicate and receipt fields.
    return payload==expected or payload=={k:v for k,v in expected.items() if k not in ('predicate','coverage','transcript_id')}


def repair_speech_vectors(native,policy,limit=8):
    """Bounded durable recovery from authorized stored text; never resolves media."""
    if not (policy.enabled and policy.semantic_enrichment):return 0
    with native.r.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcripts'").fetchone():return 0
        db.execute("CREATE TABLE IF NOT EXISTS speech_vector_retry(id TEXT PRIMARY KEY,next_attempt REAL NOT NULL)")
        sql="""SELECT t.id||':speech:'||s.key,t.asset_id,t.revision,a.source
          FROM transcripts t JOIN media_assets a ON a.id=t.asset_id AND a.revision=t.revision
          JOIN json_each(t.payload,'$.segments') s
          LEFT JOIN retrieval_records r ON r.id=t.id||':speech:'||s.key
          LEFT JOIN context_nodes c ON c.node_id=t.id||':speech:'||s.key
          LEFT JOIN speech_vector_retry f ON f.id=t.id||':speech:'||s.key
          WHERE t.state='completed' AND r.vector IS NULL AND coalesce(c.active,1)=1
          AND coalesce(f.next_attempt,0)<=?
          AND EXISTS(SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
            WHERE n.asset_id=t.asset_id AND json_extract(n.payload,'$.revision')=t.revision"""
        args=[time.time()]
        if not policy.include_screen_media:sql+=" AND coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording')"
        sql+=")"
        if policy.asset_ids:sql+=" AND t.asset_id IN ("+','.join('?' for _ in policy.asset_ids)+")";args.extend(policy.asset_ids)
        sql+=" AND NOT EXISTS(SELECT 1 FROM semantic_enrichment e WHERE e.asset_id=t.asset_id AND e.revision=t.revision AND e.state='stopped')"
        sql+=" AND NOT EXISTS(SELECT 1 FROM indexing_progress e WHERE e.asset_id=t.asset_id AND e.revision=t.revision AND e.state='stopped')"
        rows=db.execute(sql+" ORDER BY t.id,s.key LIMIT ?",(*args,max(1,min(limit,24)))).fetchall()
        batch=[]
        for identity,asset,revision,provider in rows:
            payload=speech_segment(db,identity,asset,revision)
            if payload:batch.append((identity,asset,revision,provider,payload))
            db.execute("INSERT OR REPLACE INTO speech_vector_retry VALUES(?,?)",(identity,time.time()+120))
    if not batch:return 0
    model,model_digest=native.embedding_space()
    result=native.embed_service('/api/embed',{'model':model,'input':[x[-1]['value'] for x in batch],
        'truncate':False,'keep_alive':-1,'options':{'num_thread':native.retrieval.governor.policy.query_threads}})
    vectors=[native.normalized(v) for v in result['embeddings']]
    if len(vectors)!=len(batch) or any(len(v)!=len(vectors[0]) for v in vectors):raise ValueError('Incomplete speech vector batch')
    space=json.dumps({'model':model,'digest':model_digest,'modality':'text','dimensions':len(vectors[0]),'normalization':'l2','version':1},sort_keys=True)
    written=0
    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        for (identity,asset,revision,provider,payload),vector in zip(batch,vectors):
            if speech_segment(db,identity,asset,revision)!=payload:continue
            if any(db.execute("SELECT 1 FROM "+table+" WHERE asset_id=? AND revision=? AND state='stopped'",(asset,revision)).fetchone()
                   for table in ('indexing_progress','semantic_enrichment')):continue
            if db.execute("SELECT 1 FROM context_nodes WHERE node_id=? AND active=0",(identity,)).fetchone():continue
            if db.execute("SELECT 1 FROM retrieval_records WHERE id=? AND vector IS NOT NULL",(identity,)).fetchone():continue
            native.retrieval._write(db,identity,asset,revision,space,'L3',provider,payload,vector)
            db.execute("DELETE FROM speech_vector_retry WHERE id=?",(identity,))
            written+=1
    return written


class Transcription:
    def __init__(self, production, executable, resolver, authorize):
        self.production=production;self.r=production.r
        self.executable=str(Path(executable).resolve(strict=True))
        self.resolve=resolver;self.authorize=authorize;self.lock=threading.Lock();self.tasks={}
        with self.r.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS transcripts(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,state TEXT,payload TEXT)')
            for key,raw in db.execute("SELECT id,payload FROM transcripts WHERE state='processing'").fetchall():
                record=json.loads(raw);record.update(state='failed',error='Recognition interrupted; retry explicitly')
                db.execute('UPDATE transcripts SET state=?,payload=? WHERE id=?',('failed',json.dumps(record),key))

    def _save(self, record):
        with self.r.db() as db:
            db.execute('INSERT OR REPLACE INTO transcripts VALUES(?,?,?,?,?)',(record['id'],record['asset_id'],record['revision'],record['state'],json.dumps(record)))

    def get(self, asset):
        current=self.r.get(asset)
        with self.r.db() as db:
            row=db.execute('SELECT payload FROM transcripts WHERE asset_id=? AND revision=? ORDER BY rowid DESC LIMIT 1',(asset,current['revision'])).fetchone()
        return json.loads(row[0]) if row else {'state':'not_requested','asset_id':asset,'revision':current['revision']}

    def start(self, asset, confirmed):
        source=self.r.get(asset);revision=source['revision']
        if confirmed is not True or not self.authorize(asset,revision):raise PermissionError('Separate source audio-analysis authorization required')
        existing=self.get(asset)
        if existing['state']=='completed':return existing
        if not self.lock.acquire(blocking=False):raise ValueError('Local transcription is busy')
        record={'id':digest({'asset':asset,'revision':revision,'engine':'apple-speech-on-device-v1'}),'asset_id':asset,'revision':revision,'state':'processing','engine':'apple_speech_on_device','operator_verified':False,'publication_keywords':[]}
        try:
            self._save(record)
            thread=threading.Thread(target=self._run,args=(record,),daemon=True);self.tasks[record['id']]=thread;thread.start()
        except BaseException:self.lock.release();raise
        return record

    def _run(self, record):
        try:
            # The native evidence lane does not require rendering at startup.
            try:from .render_executor import probe,file_digest
            except ImportError:from render_executor import probe,file_digest
            asset,revision=record['asset_id'],record['revision']
            if not self.authorize(asset,revision):raise PermissionError('Audio analysis grant expired')
            path=Path(self.resolve({'asset_id':asset,'revision':revision})).resolve(strict=True)
            info=probe(path);duration=float(info['format']['duration'])
            if duration>120:raise ValueError('Select a recording of at most 120 seconds for initial speech processing')
            if not any(s['codec_type']=='audio' for s in info['streams']):raise ValueError('Source has no audio stream')
            original=file_digest(path)
            response=subprocess.run([self.executable,str(path)],capture_output=True,text=True,timeout=130)
            result=json.loads(response.stdout)
            if response.returncode or result.get('state')!='completed':raise ValueError('On-device speech: '+str(result.get('state','failed')))
            words=result.get('words')
            if type(words) is not list or len(words)>10000:raise ValueError('Malformed speech word evidence')
            previous=0;segments=[];group=[]
            def flush():
                if group:segments.append({'start_us':group[0]['start_us']//1000*1000,'end_us':(group[-1]['end_us']+999)//1000*1000,'text':' '.join(w['text'] for w in group),'provenance':'machine_transcript'})
            for word in words:
                if (type(word) is not dict or type(word.get('start_us')) is not int or type(word.get('end_us')) is not int or not previous<=word['start_us']<word['end_us']<=round(duration*1000000) or type(word.get('text')) is not str or not word['text'].strip() or len(word['text'])>500 or any(ord(c)<32 for c in word['text'])):
                    raise ValueError('Invalid aligned speech evidence')
                if group and (word['start_us']-group[-1]['end_us']>650000 or word['end_us']-group[0]['start_us']>5000000 or sum(len(w['text'])+1 for w in group)+len(word['text'])>450):flush();group=[]
                group.append(word);previous=word['end_us']
            flush()
            if self.r.get(asset)['revision']!=revision or not self.authorize(asset,revision) or file_digest(path)!=original:raise ValueError('Source or authorization changed during recognition')
            text=' '.join(s['text'] for s in segments)
            record.update(state='completed',words=words,segments=segments,text=text,summary=text[:240],summary_kind='extractive_transcript_excerpt',speech_evidence='recognized_words' if words else 'no_words_recognized_not_proof_of_silence',source_sha256=original,cloud_used=False)
            # Persist only current-revision machine text; never assign publication keywords.
            with self.r.db() as db:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM media_assets WHERE id=? AND revision=?',(asset,revision)).fetchone():raise ValueError('Source revision changed')
                db.execute('INSERT OR REPLACE INTO transcripts VALUES(?,?,?,?,?)',(record['id'],asset,revision,'completed',json.dumps(record)))
                for index,segment in enumerate(segments):
                    payload=speech_payload(segment,record['id'])
                    self.r.native.retrieval._write(db,record['id']+':speech:'+str(index),asset,revision,'','L3',self.r.get(asset)['source'],payload,None)
        except Exception as error:
            record.update(state='failed',error=str(error)[:1000]);self._save(record)
        finally:self.tasks.pop(record['id'],None);self.lock.release()

    def composition_captions(self, revision):
        composition=self.production.composition(revision)
        if composition['source_stale']:raise ValueError('Composition sources changed')
        cues=[]
        for clip in composition['content']['timeline']:
            transcript=self.get(clip['source']['asset_id'])
            if transcript['state']!='completed' or transcript['revision']!=clip['source']['revision']:continue
            interval=clip['source_interval']
            for segment in transcript['segments']:
                start=max(interval['start'],segment['start_us']);end=min(interval['end'],segment['end_us'])
                if start>=end:continue
                # Without aligned words a partial segment cannot prove which words
                # survived the trim. Never present its full text as synchronized.
                text=segment['text']
                if start!=segment['start_us'] or end!=segment['end_us']:
                    aligned=[w for w in transcript.get('words',[]) if start<=w['start_us']<w['end_us']<=end]
                    if not aligned:continue
                    start=aligned[0]['start_us'];end=aligned[-1]['end_us'];text=' '.join(w['text'] for w in aligned)
                cues.append({'start_us':(clip['timeline_start']+start-interval['start']+999)//1000*1000,'end_us':(clip['timeline_start']+end-interval['start'])//1000*1000,'text':text,'provenance':'machine_transcript','source_asset_id':clip['source']['asset_id'],'source_revision':clip['source']['revision']})
        cues=[cue for cue in cues if cue['end_us']>cue['start_us']]
        return {'revision_id':revision,'cues':cues,'requires_operator_review':True,'saved':False}


# Native audio lane: no media upload or cloud authorization; native classifiers only.
# This is intentionally in the already packaged transcription module.
import math
import secrets
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Annotated

class AudioGrant(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:bool
    speech:bool=False

class AudioBin(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    start_us:int=Field(ge=0,strict=True)
    end_us:int=Field(gt=0,strict=True)
    rms:float=Field(ge=0,le=1)
    zero_crossing:float=Field(ge=0,le=1)
    bands:list[float]=Field(min_length=8,max_length=8)
    # Optional backward-compatible source-local acoustic observations.
    # Chroma is spectral pitch-class evidence, not proof of a composition;
    # energy_onset is a 100-ms energy-rise envelope, not verified musical beats.
    chroma:list[Annotated[float,Field(ge=0,le=1)]]|None=Field(default=None,min_length=12,max_length=12)
    energy_onset:list[Annotated[float,Field(ge=0,le=1)]]|None=Field(default=None,min_length=1,max_length=10)

class SoundLabel(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    start_us:int=Field(ge=0,strict=True)
    end_us:int=Field(gt=0,strict=True)
    label:str=Field(min_length=1,max_length=80)
    confidence:float=Field(ge=.55,le=1)

class AudioWord(BaseModel):
    model_config=ConfigDict(extra='forbid')
    start_us:int=Field(ge=0,strict=True)
    end_us:int=Field(gt=0,strict=True)
    text:str=Field(min_length=1,max_length=200)

class AudioReceipt(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    state:Literal['completed','no_track','network_required','unavailable','cancelled']
    failure_reason:str=Field(default='',max_length=100,pattern=r'^[a-z0-9_:-]*$')
    bins:list[AudioBin]=Field(default_factory=list,max_length=32)
    sample_rate:int=Field(default=16000,ge=8000,le=48000)
    classification_state:Literal['not_requested','unavailable','completed']='not_requested'
    classifications:list[SoundLabel]=Field(default_factory=list,max_length=64)
    speech_state:Literal['not_requested','not_authorized','unavailable','completed','failed','not_selected']='not_requested'
    words:list[AudioWord]=Field(default_factory=list,max_length=256)

class NativeAudio:
    """Persistent, owner-bound local-only DSP admission. One lease, idle vision first."""
    CHUNK_US=30_000_000
    LEASE_SECONDS=180
    def __init__(self,native):
        self.n=native;self.r=native.r
        with self.r.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS audio_grants(owner TEXT PRIMARY KEY,enabled INTEGER NOT NULL,speech INTEGER NOT NULL,epoch INTEGER NOT NULL,updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS audio_chunks(owner TEXT,asset TEXT,revision TEXT,start_us INTEGER,end_us INTEGER,state TEXT,attempts INTEGER DEFAULT 0,next_attempt REAL DEFAULT 0,lease TEXT,lease_until REAL DEFAULT 0,epoch INTEGER,payload TEXT,updated REAL,PRIMARY KEY(owner,asset,revision,start_us));
            CREATE INDEX IF NOT EXISTS audio_chunk_due ON audio_chunks(owner,state,next_attempt);
            CREATE TABLE IF NOT EXISTS audio_admission(owner TEXT PRIMARY KEY,updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS transcripts(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,state TEXT,payload TEXT);
            -- Existing catalogs can predate the general asset/state indexes.
            -- The bounded audio candidate page still examines the full eligible
            -- catalog for ranking; correlated lookups must remain asset-bound.
            CREATE INDEX IF NOT EXISTS audio_visual_hint ON media_analysis(asset_id,revision,updated DESC,key) WHERE state='completed';
            CREATE INDEX IF NOT EXISTS audio_temporal_stopped ON temporal_depth_jobs(asset_id,revision) WHERE state='stopped';
            """)
    def grant(self,owner,b):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT enabled,speech,epoch FROM audio_grants WHERE owner=?',(owner,)).fetchone()
            enabled=int(b.enabled);speech=int(b.speech and b.enabled)
            epoch=old[2] if old and old[:2]==(enabled,speech) else (old[2]+1 if old else 1)
            db.execute('INSERT OR REPLACE INTO audio_grants VALUES(?,?,?,?,?)',(owner,enabled,speech,epoch,time.time()))
            if not enabled or (old and epoch!=old[2]):
                db.execute("UPDATE audio_chunks SET state='retry_pending',lease=NULL,lease_until=0 WHERE owner=? AND state='claimed'",(owner,))
            return {'enabled':bool(enabled),'speech':bool(speech),'epoch':epoch,'network_allowed':False}
    def _policy(self,db):
        row=db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()
        return json.loads(row[0]) if row else {}
    def _source(self,db,owner,asset,rev):
        return db.execute("""SELECT n.local_id,json_extract(n.payload,'$.duration')
            FROM native_assets n JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
            JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
            WHERE n.agent_id=? AND n.asset_id=? AND a.source='apple_photos'
            AND json_extract(n.payload,'$.revision')=? AND json_extract(n.payload,'$.media_type')='video'""",(rev,owner,asset,rev)).fetchone()
    def _allowed(self,db,owner,asset,rev):
        policy=self._policy(db)
        if not policy.get('enabled'):return False
        if policy.get('asset_ids') and asset not in policy['asset_ids']:return False
        row=db.execute('SELECT payload FROM native_assets WHERE agent_id=? AND asset_id=?',(owner,asset)).fetchone()
        if not row or not self._source(db,owner,asset,rev):return False
        if not policy.get('include_screen_media') and json.loads(row[0]).get('capture_kind') in ('screenshot','screen_recording'):return False
        return not any(db.execute("SELECT 1 FROM "+t+" WHERE asset_id=? AND revision=? AND state='stopped'",(asset,rev)).fetchone() for t in ('indexing_progress','semantic_enrichment','temporal_depth_jobs'))
    def claim(self,owner):
        # Native calls only after an empty visual claim. Also protect foreground queries
        # and the shared encoder. No audio admission when visual inference is busy.
        if self.n.maintenance or self.n.inflight or self.n.keyword_busy or self.n.retrieval.governor.active:return {'job':None,'reason':'visual_or_interactive_busy'}
        now=time.time()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            grant=db.execute('SELECT enabled,speech,epoch FROM audio_grants WHERE owner=?',(owner,)).fetchone()
            if not grant or not grant[0] or not self._policy(db).get('enabled'):return {'job':None,'reason':'authorization_required'}
            db.execute("UPDATE audio_chunks SET state=CASE WHEN attempts>=3 THEN 'blocked' ELSE 'retry_pending' END,lease=NULL,lease_until=0,next_attempt=? WHERE state='claimed' AND lease_until<=?",(now+60,now))
            if db.execute("SELECT 1 FROM audio_chunks WHERE state='claimed' LIMIT 1").fetchone():return {'job':None,'reason':'capacity'}
            last=db.execute('SELECT updated FROM audio_admission WHERE owner=?',(owner,)).fetchone()
            if last and now-last[0]<60:return {'job':None,'reason':'cooldown'}
            if db.execute("""SELECT 1 FROM native_jobs j JOIN media_analysis m ON m.key=j.key
                WHERE j.agent_id=? AND m.state IN ('sampling','running') LIMIT 1""",(owner,)).fetchone():return {'job':None,'reason':'visual_backlog'}
            # A completed visual analysis is a locality hint, not proof that the
            # original is still local. Respect shared acquisition cooldowns and
            # rank previously network-required sources behind unblocked candidates.
            # Apply policy/stop filters before the bounded candidate limit.
            policy=self._policy(db)
            scope=policy.get('asset_ids') or []
            acquisition=getattr(self.n,'acquisition',None)
            network=bool(acquisition and acquisition.enabled(db))
            rows=db.execute("""SELECT n.asset_id,json_extract(n.payload,'$.revision'),n.local_id,json_extract(n.payload,'$.duration'),
                coalesce(max(CASE WHEN c.state='completed' THEN c.end_us ELSE 0 END),0) AS cursor,max(coalesce(d.expires,0)>?) AS interested,
                CASE WHEN f.reason IS NULL THEN 0 ELSE 1 END AS acquisition_risk,
                coalesce((SELECT max(m.updated) FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                    WHERE m.asset_id=n.asset_id AND m.revision=a.revision AND j.agent_id=n.agent_id AND m.state='completed'),0) AS visual_hint,
                max(CASE WHEN c.state='retry_pending' THEN 1 ELSE 0 END) AS retry_hint
                FROM native_assets n JOIN media_assets a ON a.id=n.asset_id AND a.revision=json_extract(n.payload,'$.revision')
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                LEFT JOIN audio_chunks c ON c.owner=n.agent_id AND c.asset=n.asset_id AND c.revision=a.revision AND c.epoch=?
                LEFT JOIN intelligence_demand d ON d.owner=n.agent_id AND d.asset_id=n.asset_id AND d.revision=a.revision
                LEFT JOIN source_acquisition_failures f ON f.agent_id=n.agent_id AND f.asset_id=n.asset_id AND f.revision=a.revision
                WHERE n.agent_id=? AND a.source='apple_photos' AND json_extract(n.payload,'$.media_type')='video'
                AND json_extract(n.payload,'$.duration')>0
                AND (? OR coalesce(f.next_attempt,0)<=?)
                AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording'))
                AND (? OR n.asset_id IN (SELECT value FROM json_each(?)))
                AND NOT EXISTS(SELECT 1 FROM indexing_progress e WHERE e.asset_id=n.asset_id AND e.revision=a.revision AND e.state='stopped')
                AND NOT EXISTS(SELECT 1 FROM semantic_enrichment e WHERE e.asset_id=n.asset_id AND e.revision=a.revision AND e.state='stopped')
                AND NOT EXISTS(SELECT 1 FROM temporal_depth_jobs e WHERE e.asset_id=n.asset_id AND e.revision=a.revision AND e.state='stopped')
                GROUP BY n.asset_id,a.revision
                HAVING cursor<round(json_extract(n.payload,'$.duration')*1000000)
                AND NOT EXISTS(SELECT 1 FROM audio_chunks f WHERE f.owner=n.agent_id AND f.asset=n.asset_id AND f.revision=a.revision AND f.epoch=? AND
                (f.state='no_track' OR f.state='blocked' OR f.next_attempt>?))
                ORDER BY interested DESC,acquisition_risk ASC,retry_hint ASC,visual_hint DESC,cursor ASC,n.asset_id LIMIT 128""",
                (now,grant[2],owner,network,now,bool(policy.get('include_screen_media')),not scope,json.dumps(scope),grant[2],now)).fetchall()
            for asset,rev,local,duration,start,interested,_,_,_ in rows:
                if not self._allowed(db,owner,asset,rev):continue
                end=min(round(duration*1_000_000),start+self.CHUNK_US)
                if end<=start:continue
                lease=secrets.token_hex(24)
                network_lease=acquisition.reserve(db,owner,asset,rev,'audio') if network else None
                db.execute("""INSERT INTO audio_chunks(owner,asset,revision,start_us,end_us,state,attempts,lease,lease_until,epoch,updated)
                    VALUES(?,?,?,?,?,'claimed',1,?,?,?,?) ON CONFLICT(owner,asset,revision,start_us) DO UPDATE SET
                    state='claimed',attempts=CASE WHEN epoch=excluded.epoch THEN attempts+1 ELSE 1 END,payload=NULL,lease=excluded.lease,lease_until=excluded.lease_until,epoch=excluded.epoch,updated=excluded.updated""",
                    (owner,asset,rev,start,end,lease,now+self.LEASE_SECONDS,grant[2],now))
                if network_lease:db.execute('INSERT INTO audio_acquisitions VALUES(?,?)',(lease,network_lease['id']))
                db.execute('INSERT OR REPLACE INTO audio_admission VALUES(?,?)',(owner,now))
                return {'job':{'lease':lease,'asset_id':asset,'revision':rev,'local_identifier':local,'start_us':start,'end_us':end,'network_allowed':bool(network_lease),'acquisition':network_lease,'speech':bool(grant[1]),'classify':bool(interested or grant[1])}}
            db.execute('INSERT OR REPLACE INTO audio_admission VALUES(?,?)',(owner,now))
        return {'job':None,'reason':'no_eligible_audio'}
    def _shared_visual(self,db,owner,key):
        """Only a live automatic managed visual sampling lease can lend its source."""
        service=getattr(self.n,'acquisition',None)
        if not service:return None
        row=db.execute("""SELECT m.asset_id,m.revision,j.payload,l.id FROM native_jobs j
            JOIN media_analysis m ON m.key=j.key
            JOIN acquisition_leases l ON l.id=json_extract(j.payload,'$.acquisition.id')
            WHERE j.key=? AND j.agent_id=? AND j.lease_until>? AND m.state='sampling'
            AND l.owner=j.agent_id AND l.asset=m.asset_id AND l.revision=m.revision AND l.purpose='visual'
            AND json_extract(j.payload,'$.purpose')='perception'
            AND json_extract(j.payload,'$.sampling.automatic_network_retry')='v1'
            AND json_extract(j.payload,'$.sampling.network_access')=1""",(key,owner,time.time())).fetchone()
        if not row or not service.active_in(db,owner,row[3]) or not self._allowed(db,owner,row[0],row[1]):return None
        source=self._source(db,owner,row[0],row[1])
        payload=json.loads(row[2])
        if not source or source[0]!=payload.get('local_identifier') or source[1]!=payload.get('duration'):return None
        return row[0],row[1],source[0],source[1],row[3]

    def _shared_link(self,db,owner,lease,asset,rev):
        if not getattr(self.n,'acquisition',None):return None
        row=db.execute("""SELECT j.key FROM audio_acquisitions a JOIN acquisition_leases l ON l.id=a.acquisition
            LEFT JOIN native_jobs j ON json_extract(j.payload,'$.acquisition.id')=l.id
            WHERE a.audio_lease=? AND l.owner=? AND l.asset=? AND l.revision=? AND l.purpose='visual'""",
            (lease,owner,asset,rev)).fetchone()
        return (row[0] or '') if row else None

    def claim_shared(self,owner,visual_key):
        """Admit one normal audio chunk from a live visual lease, without reserving bytes twice."""
        if self.n.maintenance or self.n.inflight or self.n.keyword_busy or self.n.retrieval.governor.active:return {'job':None}
        now=time.time()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            source=self._shared_visual(db,owner,visual_key)
            grant=db.execute('SELECT enabled,speech,epoch FROM audio_grants WHERE owner=?',(owner,)).fetchone()
            if not source or not grant or not grant[0]:return {'job':None}
            asset,rev,local,duration,acquisition=source
            if db.execute("SELECT 1 FROM audio_acquisitions WHERE acquisition=?",(acquisition,)).fetchone():return {'job':None}
            if db.execute("SELECT 1 FROM audio_chunks WHERE state='claimed' AND lease_until>?",(now,)).fetchone():return {'job':None}
            if db.execute("""SELECT 1 FROM media_analysis WHERE state IN ('sampling','running') AND key!=? LIMIT 1""",(visual_key,)).fetchone():return {'job':None}
            last=db.execute('SELECT updated FROM audio_admission WHERE owner=?',(owner,)).fetchone()
            if last and now-last[0]<60:return {'job':None}
            if db.execute("""SELECT 1 FROM audio_chunks WHERE owner=? AND asset=? AND revision=? AND epoch=?
                AND (state IN ('blocked','no_track','claimed') OR next_attempt>?)""",(owner,asset,rev,grant[2],now)).fetchone():return {'job':None}
            start=db.execute("""SELECT coalesce(max(end_us),0) FROM audio_chunks WHERE owner=? AND asset=? AND revision=?
                AND epoch=? AND state='completed'""",(owner,asset,rev,grant[2])).fetchone()[0]
            end=min(round(duration*1_000_000),start+self.CHUNK_US)
            if end<=start:return {'job':None}
            lease=secrets.token_hex(24)
            db.execute("""INSERT INTO audio_chunks(owner,asset,revision,start_us,end_us,state,attempts,lease,lease_until,epoch,updated)
                VALUES(?,?,?,?,?,'claimed',1,?,?,?,?) ON CONFLICT(owner,asset,revision,start_us) DO UPDATE SET
                state='claimed',attempts=CASE WHEN epoch=excluded.epoch THEN attempts+1 ELSE 1 END,payload=NULL,lease=excluded.lease,lease_until=excluded.lease_until,epoch=excluded.epoch,updated=excluded.updated""",
                (owner,asset,rev,start,end,lease,now+self.LEASE_SECONDS,grant[2],now))
            db.execute('INSERT INTO audio_acquisitions VALUES(?,?)',(lease,acquisition))
            db.execute('INSERT OR REPLACE INTO audio_admission VALUES(?,?)',(owner,now))
            return {'job':{'lease':lease,'asset_id':asset,'revision':rev,'local_identifier':local,'start_us':start,'end_us':end,
                           'network_allowed':False,'acquisition':None,'shared_acquisition':acquisition,'speech':bool(grant[1]),'classify':bool(grant[1])}}

    def acquisition_active(self,owner,lease):
        service=getattr(self.n,'acquisition',None)
        if service is None:return True
        with self.r.db() as db:row=db.execute('SELECT acquisition FROM audio_acquisitions WHERE audio_lease=?',(lease,)).fetchone()
        return not row or service.active(owner,row[0])

    def active(self,owner,lease):
        if not self.acquisition_active(owner,lease):return False
        if self.n.maintenance or self.n.inflight or self.n.keyword_busy or self.n.retrieval.governor.active:return False
        with self.r.db() as db:
            row=db.execute("""SELECT c.asset,c.revision FROM audio_chunks c JOIN audio_grants g ON g.owner=c.owner AND g.enabled=1 AND g.epoch=c.epoch
                WHERE c.owner=? AND c.lease=? AND c.state='claimed' AND c.lease_until>?""",(owner,lease,time.time())).fetchone()
            if not row or not self._allowed(db,owner,*row):return False
            shared=self._shared_link(db,owner,lease,*row)
            if shared is not None:
                return bool(self._shared_visual(db,owner,shared)) and not db.execute(
                    "SELECT 1 FROM media_analysis WHERE state IN ('sampling','running') AND key!=? LIMIT 1",(shared,)).fetchone()
            return not db.execute("""SELECT 1 FROM native_jobs j JOIN media_analysis m ON m.key=j.key
                WHERE j.agent_id=? AND m.state IN ('sampling','running') LIMIT 1""",(owner,)).fetchone()
    def receive(self,owner,lease,b):
        if not self.acquisition_active(owner,lease):raise HTTPException(409,'Acquisition policy expired or revoked')
        now=time.time()
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT asset,revision,start_us,end_us,attempts,epoch FROM audio_chunks WHERE owner=? AND lease=? AND state='claimed' AND lease_until>?",(owner,lease,now)).fetchone()
            if not row:raise HTTPException(409,'Audio lease expired or unavailable')
            asset,rev,start,end,attempts,epoch=row
            acquisition_receipt=None
            acquisition=getattr(self.n,'acquisition',None)
            if acquisition:
                link=db.execute('SELECT acquisition FROM audio_acquisitions WHERE audio_lease=?',(lease,)).fetchone()
                if link:
                    acquisition_receipt=link[0]
                    if not acquisition.active_in(db,owner,link[0]):raise HTTPException(409,'Acquisition policy changed before receipt publication')
                    shared=self._shared_link(db,owner,lease,asset,rev)
                    if shared is not None and not self._shared_visual(db,owner,shared):raise HTTPException(409,'Shared source lease changed before receipt publication')
            grant=db.execute('SELECT enabled,epoch,speech FROM audio_grants WHERE owner=?',(owner,)).fetchone()
            if not grant or not grant[0] or grant[1]!=epoch or not self._allowed(db,owner,asset,rev):raise HTTPException(409,'Audio authorization or source changed')
            if b.state=='completed':
                if not b.bins:raise HTTPException(422,'Audio measurements missing')
                last=start
                for bin in b.bins:
                    if not last<=bin.start_us<bin.end_us<=end or any(not math.isfinite(x) or not 0<=x<=1 for x in bin.bands):raise HTTPException(422,'Invalid audio interval or feature')
                    if bin.chroma is not None and (
                        len(bin.chroma)!=12 or any(not math.isfinite(x) or not 0<=x<=1 for x in bin.chroma)
                        or abs(sum(bin.chroma)-1)>0.01):
                        raise HTTPException(422,'Invalid bounded chroma evidence')
                    if bin.energy_onset is not None and (
                        len(bin.energy_onset)>10 or any(not math.isfinite(x) or not 0<=x<=1 for x in bin.energy_onset)):
                        raise HTTPException(422,'Invalid bounded energy-onset evidence')
                    last=bin.end_us
            elif b.bins or b.classifications or b.words:raise HTTPException(422,'Non-completed result contains evidence')
            if b.classifications and b.classification_state!='completed':raise HTTPException(422,'Classification receipt mismatch')
            for label in b.classifications:
                if not start<=label.start_us<label.end_us<=end or any(ord(c)<32 for c in label.label):raise HTTPException(422,'Invalid classification')
            if b.speech_state!='not_requested' and not grant[2]:raise HTTPException(403,'Speech analysis not authorized')
            if b.words and b.speech_state!='completed':raise HTTPException(422,'Speech receipt mismatch')
            previous=start
            for word in b.words:
                if not previous<=word.start_us<word.end_us<=end or not word.text.strip() or any(ord(c)<32 for c in word.text):
                    raise HTTPException(422,'Invalid recognized word evidence')
                previous=word.end_us
            if b.state=='completed' and b.speech_state=='completed':
                words=[w.model_dump() for w in b.words];segments=[];group=[]
                def flush():
                    if group:segments.append({'start_us':group[0]['start_us'],'end_us':group[-1]['end_us'],'text':' '.join(w['text'] for w in group),'provenance':'machine_transcript'})
                for word in words:
                    if group and (word['start_us']-group[-1]['end_us']>650000 or word['end_us']-group[0]['start_us']>5000000 or sum(len(w['text'])+1 for w in group)+len(word['text'])>450):
                        flush();group=[]
                    group.append(word)
                flush()
                receipt=digest({'owner':owner,'asset':asset,'revision':rev,'start':start,'end':end,'epoch':epoch,'engine':'native-speech-v1'})
                record={'id':receipt,'asset_id':asset,'revision':rev,'state':'completed','engine':'apple_speech_on_device',
                        'native_audio_owner':owner,'grant_epoch':epoch,'cloud_used':False,'acquisition_receipt_id':acquisition_receipt,'operator_verified':False,
                        'words':words,'segments':segments,'text':' '.join(w['text'] for w in words),
                        'speech_evidence':'recognized_words' if words else 'no_words_recognized_not_proof_of_silence','coverage':'selected_interval_only'}
                db.execute('INSERT OR REPLACE INTO transcripts VALUES(?,?,?,?,?)',(receipt,asset,rev,'completed',json.dumps(record)))
                for i,segment in enumerate(segments):
                    self.n.retrieval._write(db,receipt+':speech:'+str(i),asset,rev,'','L3','apple_photos',speech_payload(segment,receipt),None)
            state=b.state
            delay=0
            if state=='cancelled':
                db.execute("UPDATE audio_chunks SET attempts=max(0,attempts-1) WHERE owner=? AND lease=?",(owner,lease))
                state='retry_pending';delay=60
            elif state=='network_required' and getattr(self.n,'acquisition',None) and self.n.acquisition.enabled(db):
                # Budget deferral is not a failed download. Reconcile again after backoff.
                db.execute("UPDATE audio_chunks SET attempts=max(0,attempts-1) WHERE owner=? AND lease=?",(owner,lease))
                state='retry_pending';delay=300
            elif state not in ('completed','no_track'):
                state='blocked' if attempts>=3 else 'retry_pending'
                delay=(300,1800,7200)[min(attempts-1,2)]
            db.execute("""UPDATE audio_chunks SET state=?,payload=?,next_attempt=?,lease=NULL,lease_until=0,updated=?
                WHERE owner=? AND lease=?""",(state,b.model_dump_json(),now+delay if delay else 0,now,owner,lease))
            return {'state':state,'network_allowed':bool(acquisition_receipt),'acquisition_receipt_id':acquisition_receipt}
    def status(self):
        with self.r.db() as db:
            rows=db.execute("""SELECT c.state,count(*),count(DISTINCT c.asset) FROM audio_chunks c
                JOIN media_assets a ON a.id=c.asset AND a.revision=c.revision
                JOIN media_agents g ON g.id=c.owner AND g.revoked=0
                JOIN audio_grants p ON p.owner=c.owner AND p.enabled=1 AND p.epoch=c.epoch GROUP BY c.state""").fetchall()
            return {'states':{state:{'chunks':n,'assets':assets} for state,n,assets in rows},
                    'authorized_agents':db.execute('SELECT count(*) FROM audio_grants p JOIN media_agents g ON g.id=p.owner AND g.revoked=0 WHERE p.enabled=1').fetchone()[0],
                    'network_allowed':bool(getattr(self.n,'acquisition',None) and self.n.acquisition.enabled(db)),'max_concurrency':1,'chunk_seconds':30,'min_admission_seconds':60,'vectorization_required':False}

def install_native_audio(app,native,require_auth):
    broker=NativeAudio(native)
    native.audio=broker
    try:from .acquisition_policy import install as install_acquisition
    except ImportError:from acquisition_policy import install as install_acquisition
    install_acquisition(app,native,require_auth)
    @app.post('/api/media/agent/audio/grant')
    def audio_grant(req:Request,b:AudioGrant):return broker.grant(native.authenticate(req),b)
    @app.post('/api/media/agent/audio/claim')
    def audio_claim(req:Request):return broker.claim(native.authenticate(req))
    @app.post('/api/media/agent/audio/claim-shared/{visual_key}')
    def audio_claim_shared(req:Request,visual_key:str):return broker.claim_shared(native.authenticate(req),visual_key)
    @app.post('/api/media/agent/audio/{lease}/active')
    def audio_active(req:Request,lease:str):return {'active':broker.active(native.authenticate(req),lease)}
    @app.post('/api/media/agent/audio/{lease}/receipt')
    def audio_receipt(req:Request,lease:str,b:AudioReceipt):return broker.receive(native.authenticate(req),lease,b)
    @app.get('/api/media/audio/status')
    def audio_status(req:Request):
        require_auth(req);return broker.status()
    @app.get('/api/media/assets/{asset_id}/audio-envelope')
    def audio_envelope(req:Request,asset_id:str,revision:str,start_us:int=0,end_us:int=30_000_000):
        require_auth(req)
        if not 0<=start_us<end_us or end_us-start_us>30_000_000:
            raise HTTPException(422,'Select at most 30 seconds')
        return source_audio_envelope(native,asset_id,revision,start_us,end_us)

def source_audio_envelope(native,asset,revision,start,end):
    """Read measured RMS bins only for the current, still authorized source."""
    with native.r.db() as db:
        if not db.execute('SELECT 1 FROM media_assets WHERE id=? AND revision=?',(asset,revision)).fetchone():
            raise HTTPException(409,'Source revision changed')
        rows=db.execute("""SELECT c.payload FROM audio_chunks c
            JOIN media_assets a ON a.id=c.asset AND a.revision=c.revision
            JOIN audio_grants p ON p.owner=c.owner AND p.enabled=1 AND p.epoch=c.epoch
            JOIN media_agents g ON g.id=c.owner AND g.revoked=0
            JOIN native_assets n ON n.agent_id=c.owner AND n.asset_id=c.asset
              AND json_extract(n.payload,'$.revision')=c.revision
            WHERE c.asset=? AND c.revision=? AND c.state='completed'
              AND c.start_us<? AND c.end_us>? ORDER BY c.start_us LIMIT 4""",
            (asset,revision,end,start)).fetchall()
    bins={}
    for (raw,) in rows:
        try:receipt=AudioReceipt.model_validate_json(raw)
        except ValueError:continue
        for b in receipt.bins:
            if start<=b.start_us<b.end_us<=end:
                bins.setdefault(b.start_us,{'start_us':b.start_us,'end_us':b.end_us,'rms':b.rms})
    return {'asset_id':asset,'revision':revision,'start_us':start,'end_us':end,
            'basis':'measured_rms','bins':[bins[t] for t in sorted(bins)[:1000]]}

def event_audio_evidence(db,sources):
    """Private, bounded event context from authorized existing audio observations.
    Signal changes and coarse overlap are review candidates, never verified continuity.
    """
    try:from .audio_alignment import event_overlap_candidates
    except ImportError:from audio_alignment import event_overlap_candidates
    try:from .music_passage_review import music_review_intervals,music_overlap_reviews,capture_coverage
    except ImportError:from music_passage_review import music_review_intervals,music_overlap_reviews,capture_coverage
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audio_chunks'").fetchone():
        return {'state':'not_commissioned','observed_sources':0,'boundaries':[],'overlaps':[],'music_passages':[],'continuity_verified':False}
    records={};labels={};boundaries=[];overlaps=[];music_passages=[]
    for source in sources[:200]:
        key=(source['asset_id'],source['revision'])
        rows=db.execute("""SELECT c.payload FROM audio_chunks c JOIN audio_grants p ON p.owner=c.owner AND p.enabled=1 AND p.epoch=c.epoch
          JOIN media_agents g ON g.id=c.owner AND g.revoked=0 JOIN media_assets a ON a.id=c.asset AND a.revision=c.revision
          JOIN native_assets n ON n.agent_id=c.owner AND n.asset_id=c.asset AND json_extract(n.payload,'$.revision')=c.revision
          WHERE c.asset=? AND c.revision=? AND c.state='completed' ORDER BY c.start_us LIMIT 20""",key).fetchall()
        bins={};music_labels=[]
        for (raw,) in rows:
            try:receipt=AudioReceipt.model_validate_json(raw)
            except ValueError:continue
            for b in receipt.bins:bins.setdefault(b.start_us,b)
            for label in receipt.classifications:
                labels[label.label]=labels.get(label.label,0)+1
                if label.label in ('music','orchestra'):music_labels.append(label)
        if not bins:continue
        duration=source.get('duration_seconds')
        if type(duration) in (int,float) and math.isfinite(duration) and duration>0:
            music_passages.extend(music_review_intervals(music_labels,key[0],key[1],round(duration*1_000_000),limit=8))
        ordered=[bins[t] for t in sorted(bins)];records[key]=ordered
        for a,b in zip(ordered,ordered[1:]):
            if abs(a.end_us-b.start_us)>1000:continue
            change=sum(abs(x-y) for x,y in zip(a.bands,b.bands))/2
            energy=abs(a.rms-b.rms)
            if (change>=.65 and min(a.rms,b.rms)>.015) or energy>=.15:
                boundaries.append({'asset_id':key[0],'revision':key[1],'time_us':b.start_us,
                    'basis':'measured_spectral_or_energy_change','spectral_change':round(change,3),
                    'energy_change':round(energy,3),'verified_performance_boundary':False})
    overlaps,overlap_scope=event_overlap_candidates(sources,records)
    return {'state':'observed' if records else 'awaiting_audio','observed_sources':len(records),'sound_label_counts':labels,
            'boundaries':boundaries[:80],'overlaps':overlaps,'overlap_scope':overlap_scope,'music_passages':music_passages[:80],
            'music_overlap_reviews':music_overlap_reviews(music_passages,overlaps),
            'capture_coverage':capture_coverage(sources),
            'music_passage_scope':'native_music_labels_only_not_complete_performance',
            'continuity_verified':False,
            'scope_truncated':len(sources)>200,'max_chunks_per_source':20}
