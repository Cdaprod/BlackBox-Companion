"""Private, timestamp-free visual discovery from existing Photos posters."""
import base64
import hashlib
import io
import json
import logging
import math
import time
from PIL import Image
try:
    from .poster_admission import needs_poster
except ImportError:
    from poster_admission import needs_poster

VERSION='prepared-poster-v1'
SPACE={'dimensions':256,'modality':'shared_text_visual','model':'google/embeddinggemma-2',
       'normalization':'l2','prompt_version':'search-query-v1-media-unprefixed',
       'revision':'f9972ac22e696a105c482202646979e33e4b5a1e',
       'runtime':'transformers:5.26.0:torch:2.15.0:mps:float32'}
SPACE_JSON=json.dumps(SPACE,sort_keys=True)
ACTIVATION='prepared_poster_visual_v1'
SPACE_DIGEST=hashlib.sha256(SPACE_JSON.encode()).hexdigest()
SCHEMA="""CREATE TABLE IF NOT EXISTS prepared_poster_lineage(
id TEXT PRIMARY KEY,owner TEXT NOT NULL,asset_id TEXT NOT NULL,revision TEXT NOT NULL,
local_id TEXT NOT NULL,derivative_sha256 TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS prepared_poster_owner ON prepared_poster_lineage(owner,state);
CREATE INDEX IF NOT EXISTS prepared_poster_asset ON prepared_poster_lineage(asset_id,revision,state);"""

def identity(owner,asset,revision,local,digest):
    return hashlib.sha256(json.dumps([VERSION,owner,asset,revision,local,digest,SPACE],sort_keys=True,separators=(',',':')).encode()).hexdigest()+':'+VERSION

def active_lineage(db,key):
    row=db.execute("""SELECT p.owner,p.asset_id,p.revision,p.local_id,p.derivative_sha256
        FROM prepared_poster_lineage p JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision
        JOIN media_agents g ON g.id=p.owner AND g.revoked=0
        JOIN native_assets n ON n.agent_id=p.owner AND n.asset_id=p.asset_id AND n.local_id=p.local_id
        JOIN retrieval_records r ON r.id=p.id AND r.asset_id=p.asset_id AND r.revision=p.revision
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE p.id=? AND p.state='active' AND a.source='apple_photos'
        AND json_extract(n.payload,'$.revision')=p.revision
        AND json_extract(n.payload,'$.local_identifier')=p.local_id
        AND json_extract(n.payload,'$.media_type')='video'
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)
        AND coalesce(c.active,1)=1 AND r.space=? AND r.level='L0' AND r.provider='apple_photos'
        AND length(r.vector)=1024 AND json_extract(r.payload,'$.predicate')='poster_image_embedding'
        AND json_extract(r.payload,'$.coverage')='poster_only'
        AND json_type(r.payload,'$.start_seconds') IS NULL AND json_type(r.payload,'$.end_seconds') IS NULL
        AND json_extract(r.payload,'$.representation_revision')='prepared-sha256:'||p.derivative_sha256
        AND json_extract(r.payload,'$.evidence_ids[0]')='sha256:'||p.derivative_sha256""",(key,SPACE_JSON)).fetchone()
    return bool(row and identity(*row)==key)

def invalidate_owner(db,retrieval,owner):
    for key, in db.execute("SELECT id FROM prepared_poster_lineage WHERE owner=? AND state='active'",(owner,)).fetchall():
        retrieval._deactivate(db,key)
        db.execute("UPDATE prepared_poster_lineage SET state='source_changed' WHERE id=?",(key,))

def source(db,owner,asset,revision,*,coverage=None):
    if not db.execute('SELECT 1 FROM retrieval_metadata WHERE key=? AND value=?',(ACTIVATION,SPACE_DIGEST)).fetchone():return None
    row=db.execute("""SELECT n.local_id,n.payload FROM native_assets n
        JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        WHERE a.id=? AND a.source='apple_photos' AND n.agent_id=?
        AND json_extract(n.payload,'$.revision')=a.revision
        AND json_extract(n.payload,'$.media_type')='video'
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)""",(revision,asset,owner)).fetchone()
    if not row:return None
    local,raw=row;p=json.loads(raw)
    if p.get('local_identifier')!=local:return None
    policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
    if not (policy.get('enabled') and policy.get('prepared_media') and policy.get('mode')=='perception'):return None
    if policy.get('asset_ids') and asset not in policy['asset_ids']:return None
    if not policy.get('include_screen_media') and p.get('capture_kind') in ('screenshot','screen_recording'):return None
    if db.execute("""SELECT 1 FROM indexing_progress WHERE asset_id=? AND revision=? AND state='stopped'
        UNION ALL SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
        UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped'""",(asset,revision,asset,revision,asset,revision)).fetchone():return None
    # The Studio and workers share the same publication truth. An unrelated
    # or unowned vector does not establish current visual intelligence.
    try:
        from .native_intelligence_inspection import current_video_coverage
    except ImportError:
        from native_intelligence_inspection import current_video_coverage
    if coverage is None:coverage=current_video_coverage(db,owner,asset,revision)
    if not needs_poster(coverage):return None
    return local

def valid_jpeg(raw):
    if not isinstance(raw,bytes) or not 0<len(raw)<=1_000_000:return False
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format!='JPEG' or not 320<=max(image.size)<=768 or min(image.size)<96:return False
            image.verify()
        return True
    except (ValueError,OSError):return False

class PreparedPosterWorker:
    def __init__(self,native):
        self.n=native;self.cursor=('','','');self.next_attempt=0.;self.limit=6
        self.successful_batches=0
        self.metrics={'runs':0,'published':0,'errors':0,'batch_limit':self.limit,'last':None}

    def enabled(self):
        with self.n.r.db() as db:
            return bool(db.execute('SELECT 1 FROM retrieval_metadata WHERE key=? AND value=?',(ACTIVATION,SPACE_DIGEST)).fetchone())

    def activate(self,enabled,expected=None):
        n=self.n
        if not enabled:
            with n.r.db() as db:db.execute('DELETE FROM retrieval_metadata WHERE key=?',(ACTIVATION,))
            return {'enabled':False}
        if expected!=SPACE_DIGEST or n.maintenance or not n.prepared.budget:raise ValueError('Expected qualified poster space required')
        if n.perception.call('/space')!=SPACE:raise ValueError('Poster encoder space changed')
        caps=n.perception.call('/capabilities')
        if not n.perception.execution_provenance({'space':SPACE,'execution':caps.get('execution')}):raise ValueError('Qualified visual encoder required')
        with n.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            if not (policy.get('enabled') and policy.get('prepared_media') and policy.get('mode')=='perception'):raise ValueError('Existing perception and prepared-media policy required')
            db.execute('INSERT OR REPLACE INTO retrieval_metadata VALUES(?,?)',(ACTIVATION,SPACE_DIGEST))
        self.next_attempt=0
        return {'enabled':True,'space_digest':SPACE_DIGEST}

    def select(self):
        n=self.n;result=[];seen=set();scanned=0
        if not n.prepared.budget or n.maintenance or not self.enabled():return []
        for _ in range(4):
            with n.prepared.db() as db:
                rows=db.execute("""SELECT asset,owner,revision FROM prepared
                    WHERE kind='poster' AND state='ready' AND bytes>0 AND (asset,owner,revision)>(?,?,?)
                    ORDER BY asset,owner,revision LIMIT 64""",self.cursor).fetchall()
            if not rows:self.cursor=('','','');break
            with n.r.db() as db:
                try:
                    from .native_intelligence_inspection import current_video_coverages
                except ImportError:
                    from native_intelligence_inspection import current_video_coverages
                grouped={}
                for asset,owner,revision in rows:grouped.setdefault(owner,[]).append((asset,revision))
                facts={owner:current_video_coverages(db,owner,refs) for owner,refs in grouped.items()}
                for asset,owner,revision in rows:
                    self.cursor=(asset,owner,revision);scanned+=1
                    if asset in seen:continue
                    coverage=facts[owner].get(asset)
                    if not needs_poster(coverage):continue
                    local=source(db,owner,asset,revision,coverage=coverage)
                    if not local:continue
                    # Read payload bytes only after current source/evidence admission.
                    with n.prepared.db() as cache:
                        row=cache.execute("""SELECT data FROM prepared WHERE asset=? AND owner=? AND revision=?
                            AND kind='poster' AND state='ready' AND bytes>0""",(asset,owner,revision)).fetchone()
                    if not row or not valid_jpeg(row[0]):continue
                    raw=row[0]
                    sha=hashlib.sha256(raw).hexdigest();key=identity(owner,asset,revision,local,sha)
                    if db.execute('SELECT 1 FROM prepared_poster_lineage WHERE id=?',(key,)).fetchone():continue
                    if db.execute('SELECT 1 FROM context_nodes WHERE node_id=? AND active=0',(key,)).fetchone():continue
                    result.append((key,owner,asset,revision,local,sha,raw));seen.add(asset)
                    if len(result)>=self.limit:break
            if len(result)>=self.limit:break
            if len(rows)<64:self.cursor=('','','');break
        self.metrics['last_scan']={'rows':scanned,'selected':len(result)}
        return result

    def current(self,db,item):
        key,owner,asset,revision,local,sha,raw=item
        if source(db,owner,asset,revision)!=local:return False
        if db.execute('SELECT 1 FROM prepared_poster_lineage WHERE id=?',(key,)).fetchone():return False
        if db.execute('SELECT 1 FROM context_nodes WHERE node_id=? AND active=0',(key,)).fetchone():return False
        with self.n.prepared.db() as cache:
            row=cache.execute("""SELECT data FROM prepared WHERE owner=? AND asset=? AND revision=?
                AND kind='poster' AND state='ready' AND bytes>0""",(owner,asset,revision)).fetchone()
        return bool(row and row[0]==raw and valid_jpeg(raw) and hashlib.sha256(raw).hexdigest()==sha and identity(owner,asset,revision,local,sha)==key)

    def run(self,selection):
        n=self.n
        if n.maintenance or time.monotonic()<self.next_attempt or not selection:return False
        self.next_attempt=time.monotonic()+10;phase='health';submitted=0
        try:
            health=n.perception.call('/health')
            if health.get('state')!='ready' or health.get('memory_pressure')!='normal':return False
            if n.perception.call('/space')!=SPACE:raise ValueError('Poster encoder space changed')
            phase='capabilities'
            caps=n.perception.call('/capabilities')
            advertised=caps.get('image_batch_max')
            ceiling=min(12,advertised) if type(advertised) is int and advertised>0 else 1
            self.limit=min(self.limit,ceiling)
            self.metrics['batch_limit']=self.limit
            self.metrics['advertised_max']=ceiling
            phase='source'
            with n.r.db() as db:
                selected=[item for item in selection[:self.limit] if self.current(db,item)]
            if not selected:return False
            phase='inference';began=time.perf_counter();submitted=len(selected)
            self.metrics['last_requested']=submitted
            result=n.perception.call('/images',{'frames':[base64.b64encode(item[-1]).decode() for item in selected]})
            if result.get('space')!=SPACE or len(result.get('vectors',[]))!=len(selected):raise ValueError('Poster vector contract changed')
            provenance=n.perception.execution_provenance(result)
            if not provenance:raise ValueError('Qualified visual execution required')
            vectors=[n.normalized(v) for v in result['vectors']]
            if any(len(v)!=SPACE['dimensions'] or not all(math.isfinite(x) for x in v) or abs(sum(x*x for x in v)-1)>0.002 for v in vectors):raise ValueError('Invalid poster vector')
            phase='publication';published=0
            if n.maintenance:return False
            with n.r.db() as db:
                db.execute('BEGIN IMMEDIATE')
                for item,vector in zip(selected,vectors):
                    if n.maintenance:raise ValueError('Maintenance started')
                    if not self.current(db,item):continue
                    key,owner,asset,rev,local,sha,raw=item
                    with Image.open(io.BytesIO(raw)) as image:width,height=image.size
                    payload={**provenance,'value':'Photos poster visual evidence; timestamp and video content unverified',
                        'level':'L0','predicate':'poster_image_embedding','coverage':'poster_only',
                        'epistemic_state':'encoded_visual_evidence','representation':'poster',
                        'representation_revision':'prepared-sha256:'+sha,'producer':SPACE,
                        'poster_width':width,'poster_height':height,'poster_quality':'limited' if max(width,height)<640 else 'retina',
                        'evidence_ids':['sha256:'+sha]}
                    n.retrieval._write(db,key,asset,rev,SPACE_JSON,'L0','apple_photos',payload,vector)
                    db.execute('INSERT INTO prepared_poster_lineage VALUES(?,?,?,?,?,?,?,?)',(key,owner,asset,rev,local,sha,'active',time.time()))
                    if not active_lineage(db,key):raise ValueError('Poster lineage verification failed')
                    published+=1
            self.metrics['runs']+=1;self.metrics['published']+=published
            self.metrics['last']={'requested':len(selected),'published':published,'seconds':time.perf_counter()-began}
            if published==submitted==self.limit:
                self.successful_batches+=1
                if self.successful_batches>=3:
                    self.limit=min(ceiling,12,self.limit*2)
                    self.successful_batches=0
            else:self.successful_batches=0
            self.metrics['batch_limit']=self.limit
            # Yield between bounded batches to foreground queries and other lanes.
            self.next_attempt=time.monotonic()+2
            return bool(published)
        except Exception as error:
            self.metrics['errors']+=1
            self.metrics['last_error']={'phase':phase,'type':type(error).__name__}
            self.successful_batches=0
            delay=60
            if phase=='inference':
                self.limit=max(1,min(self.limit,submitted)//2)
                self.metrics['batch_limit']=self.limit
                self.metrics['last_failed_frames']=submitted
                if submitted>1:delay=15
            self.metrics['retry_delay_seconds']=delay
            self.next_attempt=time.monotonic()+delay
            logging.getLogger(__name__).warning('Prepared poster batch deferred: phase=%s type=%s',phase,type(error).__name__)
            return False
