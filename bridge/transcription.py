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
    from .render_executor import probe, file_digest
except ImportError:
    from render_plan import digest
    from render_executor import probe, file_digest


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
