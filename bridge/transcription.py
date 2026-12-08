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
                for index,segment in enumerate(segments):
                    payload={'value':segment['text'],'level':'L3','start_seconds':segment['start_us']/1000000,'end_seconds':segment['end_us']/1000000,'provenance':'apple_speech_on_device','operator_verified':False,'modality':'audio'}
                    self.r.native.retrieval._write(db,record['id']+':speech:'+str(index),asset,revision,'','L3',self.r.get(asset)['source'],payload,None)
            self._save(record)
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
