"""Qualified private descriptions of cached posters, never temporal observations."""
import base64
import hashlib
import io
import json
import math
import time
from urllib.error import HTTPError
from PIL import Image
try:
    from . import prepared_poster_worker as poster
    from . import frame_caption_admission as caption
    from .prepared_caption_worker import PreparedCaptionWorker
except ImportError:
    import prepared_poster_worker as poster
    import frame_caption_admission as caption
    from prepared_caption_worker import PreparedCaptionWorker

VERSION='prepared-poster-description-v1'
# Use one already-qualified physical caption batch. Start conservatively and
# grow only after repeated complete publications; host failures still reset to 1.
MAX_BATCH=12
ACTIVATION='prepared_poster_description_v1'
SPACE_JSON=json.dumps(caption.SPACE,sort_keys=True)
SCHEMA="""CREATE TABLE IF NOT EXISTS prepared_poster_description_lineage(
id TEXT PRIMARY KEY,parent TEXT NOT NULL,owner TEXT NOT NULL,asset_id TEXT NOT NULL,
revision TEXT NOT NULL,input_sha256 TEXT NOT NULL,qualification TEXT NOT NULL,
payload_digest TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS poster_description_owner ON prepared_poster_description_lineage(owner,state);
CREATE INDEX IF NOT EXISTS poster_description_asset ON prepared_poster_description_lineage(asset_id,revision,state);
CREATE UNIQUE INDEX IF NOT EXISTS poster_description_parent ON prepared_poster_description_lineage(parent);"""

def identity(parent,input_sha,qualification):
    return caption.digest([VERSION,parent,input_sha,qualification,caption.PRODUCER,caption.PROMPT_DIGEST,caption.SPACE])+':'+VERSION

def input_bytes(raw):
    if not poster.valid_jpeg(raw):raise ValueError('Invalid cached poster')
    with Image.open(io.BytesIO(raw)) as im:
        im.thumbnail((384,384),Image.Resampling.LANCZOS)
        out=io.BytesIO()
        im.convert('RGB').save(out,'JPEG',quality=86)
        return out.getvalue()

def valid_text(value):
    return isinstance(value,str) and value.strip()==value and 5<=len(value.split())<=60 and len(value)<=400 and not any(ord(c)<32 for c in value) and not value.startswith(('{','[','\x60\x60\x60'))

def host_deferral(error):
    """Only explicit admission/pressure responses are temporary deferrals.
    Inference failures also use HTTP 503 and must drive error/backoff metrics.
    """
    if not isinstance(error,HTTPError) or error.code!=503:return False
    try:
        raw=error.read(4097)
        if not isinstance(raw,bytes) or len(raw)>4096:return False
        reply=json.loads(raw)
        return isinstance(reply,dict) and reply.get('error') in (
            'Local encoder busy','Normal host memory pressure required')
    except (ValueError,TypeError,OSError,AttributeError):return False

def payload_matches(key,parent,sha,q,digest,raw,original):
    """Validate immutable description content after source/parent authorization."""
    try:
        value=json.loads(raw)
        return (isinstance(value,dict) and key==identity(parent,sha,q) and caption.digest(value)==digest
                and value.get('predicate')=='visible_poster_description' and value.get('coverage')=='poster_only'
                and value.get('epistemic_state')=='inferred' and value.get('producer')==caption.PRODUCER
                and value.get('qualification_digest')==q and value.get('prompt_digest')==caption.PROMPT_DIGEST
                and value.get('evidence_ids')==[parent,'sha256:'+original,'sha256:'+sha]
                and 'start_seconds' not in value and 'end_seconds' not in value and valid_text(value.get('value')))
    except (ValueError,TypeError):return False

def active_lineage(db,key):
    row=db.execute("""SELECT d.parent,d.owner,d.asset_id,d.revision,d.input_sha256,d.qualification,d.payload_digest,r.payload,p.derivative_sha256
        FROM prepared_poster_description_lineage d JOIN prepared_poster_lineage p ON p.id=d.parent AND p.owner=d.owner AND p.asset_id=d.asset_id AND p.revision=d.revision
        JOIN retrieval_records r ON r.id=d.id AND r.asset_id=d.asset_id AND r.revision=d.revision
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE d.id=? AND d.state='active' AND coalesce(c.active,1)=1 AND r.space=? AND r.level='L0' AND r.provider='apple_photos' AND length(r.vector)=1536""",(key,SPACE_JSON)).fetchone()
    if not row:return False
    parent,owner,asset,rev,sha,q,digest,raw,original=row
    return bool(poster.active_lineage(db,parent) and payload_matches(key,parent,sha,q,digest,raw,original))

def invalidate_owner(db,retrieval,owner):
    for key, in db.execute("SELECT id FROM prepared_poster_description_lineage WHERE owner=? AND state='active'",(owner,)).fetchall():
        retrieval._deactivate(db,key)
        db.execute("UPDATE prepared_poster_description_lineage SET state='source_changed' WHERE id=?",(key,))

class PreparedPosterDescriptionWorker(PreparedCaptionWorker):
    def __init__(self,native):
        super().__init__(native)
        self.cursor=''
        self.batch_limit=3
        self.selection_turn=0

    def enabled(self):
        if not self.configured():return False
        with self.n.r.db() as db:
            q=caption.active_qualification(db)
            return bool(q and db.execute('SELECT 1 FROM retrieval_metadata WHERE key=? AND value=?',(ACTIVATION,q)).fetchone())

    def activate(self,enabled,expected=None):
        n=self.n
        if not enabled:
            with n.r.db() as db:db.execute('DELETE FROM retrieval_metadata WHERE key=?',(ACTIVATION,))
            return {'enabled':False}
        if not self.configured() or n.maintenance:raise ValueError('Caption runtime unavailable')
        caps=n.perception.call('/capabilities').get('captioning',{})
        q=caption.qualification_digest(caps.get('qualification'))
        if expected!=q or caps.get('qualification_digest')!=q or caps.get('producer')!=caption.PRODUCER or caps.get('prompt_digest')!=caption.PROMPT_DIGEST or caps.get('contract')!='independent-frame-caption-v1':raise ValueError('Qualification mismatch')
        with n.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if caption.active_qualification(db)!=q:raise ValueError('Existing caption activation required')
            policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            if not all(policy.get(k) for k in ('enabled','semantic_enrichment','prepared_media')):raise ValueError('Policy disabled')
            db.execute('INSERT OR REPLACE INTO retrieval_metadata VALUES(?,?)',(ACTIVATION,q))
        self.next_attempt=0.
        return {'enabled':True,'qualification_digest':q}

    def eligible(self,db,item):
        key,parent,owner,asset,rev,original,sha,q=item
        if caption.active_qualification(db)!=q or not db.execute('SELECT 1 FROM retrieval_metadata WHERE key=? AND value=?',(ACTIVATION,q)).fetchone():return False
        if not poster.active_lineage(db,parent):return False
        if not db.execute('SELECT 1 FROM prepared_poster_lineage WHERE id=? AND owner=? AND asset_id=? AND revision=? AND derivative_sha256=?',(parent,owner,asset,rev,original)).fetchone():return False
        policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
        if not all(policy.get(k) for k in ('enabled','semantic_enrichment','prepared_media')):return False
        if policy.get('asset_ids') and asset not in policy['asset_ids']:return False
        if not policy.get('include_screen_media') and db.execute("""SELECT 1 FROM native_assets WHERE agent_id=? AND asset_id=? AND json_extract(payload,'$.capture_kind') IN ('screenshot','screen_recording')""",(owner,asset)).fetchone():return False
        if db.execute("""SELECT 1 FROM indexing_progress WHERE asset_id=? AND revision=? AND state='stopped'
        UNION ALL SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
        UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped'""",(asset,rev,asset,rev,asset,rev)).fetchone():return False
        try:
            from .native_intelligence_inspection import current_video_coverage
        except ImportError:
            from native_intelligence_inspection import current_video_coverage
        coverage=current_video_coverage(db,owner,asset,rev)
        if not coverage or not coverage['poster'] or coverage['description']:return False
        if db.execute('SELECT 1 FROM prepared_poster_description_lineage WHERE parent=?',(parent,)).fetchone():return False
        if db.execute('SELECT 1 FROM context_nodes WHERE node_id=? AND active=0',(key,)).fetchone():return False
        return key==identity(parent,sha,q)

    def exact_input(self,item):
        _,_,owner,asset,rev,original,sha,_=item
        with self.n.prepared.db() as db:
            row=db.execute("SELECT data FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind='poster' AND state='ready'",(owner,asset,rev)).fetchone()
        if not row or not row[0] or hashlib.sha256(row[0]).hexdigest()!=original:return None
        try:raw=input_bytes(row[0])
        except (ValueError,OSError):return None
        return raw if hashlib.sha256(raw).hexdigest()==sha else None

    def select(self):
        if not self.enabled() or self.n.maintenance:return [],[]
        n=self.n;items=[];frames=[]
        with n.r.db() as db:
            q=caption.active_qualification(db)
            self.selection_turn+=1
            recent=self.selection_turn%4==1
            if recent:
                rows=db.execute("""SELECT p.id,p.owner,p.asset_id,p.revision,p.derivative_sha256
                    FROM prepared_poster_lineage p JOIN native_assets n ON n.agent_id=p.owner AND n.asset_id=p.asset_id AND n.local_id=p.local_id
                    WHERE p.state='active' AND json_extract(n.payload,'$.revision')=p.revision
                    AND json_extract(n.payload,'$.creation_date_ms') BETWEEN ? AND ?
                    AND NOT EXISTS(SELECT 1 FROM prepared_poster_description_lineage d WHERE d.parent=p.id)
                    ORDER BY json_extract(n.payload,'$.creation_date_ms') DESC,p.id LIMIT 64""",(int((time.time()-7*86400)*1000),int(time.time()*1000))).fetchall()
            else:rows=[]
            if not rows:
                recent=False
                rows=db.execute("""SELECT p.id,p.owner,p.asset_id,p.revision,p.derivative_sha256 FROM prepared_poster_lineage p
                    WHERE p.state='active' AND p.id>? AND NOT EXISTS(SELECT 1 FROM prepared_poster_description_lineage d WHERE d.parent=p.id)
                    ORDER BY p.id LIMIT 64""",(self.cursor,)).fetchall()
            for parent,owner,asset,rev,original in rows:
                if not recent:self.cursor=parent
                if not poster.active_lineage(db,parent):continue
                with n.prepared.db() as cache:
                    row=cache.execute("SELECT data FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind='poster' AND state='ready'",(owner,asset,rev)).fetchone()
                if not row or not row[0] or hashlib.sha256(row[0]).hexdigest()!=original:continue
                try:raw=input_bytes(row[0])
                except (ValueError,OSError):continue
                sha=hashlib.sha256(raw).hexdigest()
                item=(identity(parent,sha,q),parent,owner,asset,rev,original,sha,q)
                if not self.eligible(db,item):continue
                items.append(item);frames.append(base64.b64encode(raw).decode())
                if len(items)>=self.batch_limit:break
            else:
                if not recent and len(rows)<64:self.cursor=''
        self.metrics['last_scan']={'rows':len(rows),'selected':len(items),'recent':recent}
        return items,frames

    def run(self,selection=None):
        n=self.n
        if not self.enabled() or n.maintenance or time.monotonic()<self.next_attempt:return False
        self.next_attempt=time.monotonic()+30
        phase='health'
        try:
            health=n.perception.call('/health')
            if health.get('state')!='ready' or health.get('memory_pressure')!='normal':return False
            self.observe_host(health,time.monotonic())
            if n.vision('host','/api/ps').get('models'):return False
            items,frames=selection if selection is not None else self.select()
            if not items or len(items)!=len(frames) or not 1<=len(items)<=MAX_BATCH:return False
            valid=[]
            with n.r.db() as db:
                for item,encoded in zip(items,frames):
                    raw=self.exact_input(item)
                    if raw and self.eligible(db,item) and base64.b64decode(encoded,validate=True)==raw:valid.append((item,encoded))
            if not valid:return False
            began=time.perf_counter()
            phase='host_inference'
            response=n.perception.call('/captions',{'frames':[f for _,f in valid]})
            q=caption.qualification_digest(response.get('qualification'))
            if (response.get('contract')!='independent-frame-caption-v1' or response.get('producer')!=caption.PRODUCER
                or response.get('prompt_digest')!=caption.PROMPT_DIGEST or response.get('qualification_digest')!=q
                or response.get('frame_sha256')!=[i[6] for i,_ in valid] or any(i[7]!=q for i,_ in valid)
                or not isinstance(response.get('captions'),list) or len(response['captions'])!=len(valid)):raise ValueError('Caption identity mismatch')
            pairs=[(i,v) for (i,_),v in zip(valid,response['captions']) if valid_text(v)]
            if not pairs:raise ValueError('No valid descriptions')
            phase='text_embedding'
            model,digest=n.embedding_space()
            if model!=caption.SPACE['model'] or digest.removeprefix('sha256:')!=caption.SPACE['digest']:raise ValueError('Text space changed')
            vectors=[n.normalized(v) for v in n.r.ollama('/api/embed',{'model':model,'input':[v for _,v in pairs],'truncate':False,'keep_alive':-1})['embeddings']]
            if len(vectors)!=len(pairs) or any(len(v)!=384 or not all(math.isfinite(x) for x in v) or abs(sum(x*x for x in v)-1)>.002 for v in vectors) or n.embedding_space()!=(model,digest):raise ValueError('Text vector contract changed')
            phase='publication';published=0
            with n.r.db() as db:
                db.execute('BEGIN IMMEDIATE')
                for (item,value),vector in zip(pairs,vectors):
                    if n.maintenance:raise ValueError('Maintenance started')
                    if not self.eligible(db,item) or not self.exact_input(item):continue
                    key,parent,owner,asset,rev,original,sha,q=item
                    payload={'value':value,'level':'L0','predicate':'visible_poster_description','coverage':'poster_only',
                        'epistemic_state':'inferred','representation':'poster','representation_revision':'prepared-sha256:'+original,
                        'producer':caption.PRODUCER,'prompt_digest':caption.PROMPT_DIGEST,'qualification_digest':q,
                        'evidence_ids':[parent,'sha256:'+original,'sha256:'+sha]}
                    n.retrieval._write(db,key,asset,rev,SPACE_JSON,'L0','apple_photos',payload,vector)
                    db.execute('INSERT INTO prepared_poster_description_lineage VALUES(?,?,?,?,?,?,?,?,?,?)',(key,parent,owner,asset,rev,sha,q,caption.digest(payload),'active',time.time()))
                    if not active_lineage(db,key):raise ValueError('Description lineage verification failed')
                    published+=1
            self.metrics['runs']+=1;self.metrics['published']+=published
            self.metrics['last']={'requested':len(valid),'published':published,
                'seconds':time.perf_counter()-began,'inference_seconds':response.get('inference_seconds')}
            if published==len(valid)==self.batch_limit:
                self.successful_batches+=1
                if self.successful_batches>=3:
                    self.batch_limit=min(MAX_BATCH,next(v for v in (1,3,6,12,24) if v>self.batch_limit));self.successful_batches=0
            else:self.successful_batches=0
            self.metrics['batch_limit']=self.batch_limit
            self.metrics['host_failure_streak']=0;self.consecutive_host_failures=0
            self.metrics['single_frame_circuit_open']=False
            self.next_attempt=time.monotonic()+(2 if published else 20)
            return bool(published)
        except Exception as error:
            if phase=='host_inference' and host_deferral(error):
                self.metrics['host_deferrals']=self.metrics.get('host_deferrals',0)+1
                self.metrics['last_deferral']={'phase':phase,'status':503}
                self.next_attempt=time.monotonic()+10
                return False
            self.metrics['errors']+=1
            self.metrics['last_error']={'phase':phase,'type':type(error).__name__}
            if isinstance(error,HTTPError):self.metrics['last_error']['status']=error.code
            self.consecutive_host_failures+=1
            self.batch_limit=1;self.successful_batches=0
            self.metrics['batch_limit']=1
            delay=min(900,30*2**min(5,self.consecutive_host_failures-1))
            self.metrics['single_frame_circuit_open']=self.consecutive_host_failures>=5
            self.metrics['host_failure_streak']=self.consecutive_host_failures
            self.metrics['retry_delay_seconds']=delay
            self.next_attempt=time.monotonic()+delay
            return False
