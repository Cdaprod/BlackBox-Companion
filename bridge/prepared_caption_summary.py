"""Text-only L0 backfill from three authoritative prepared-frame captions."""
import hashlib
import json
import math
import time
from collections import deque
from urllib.error import HTTPError

try:
    from .frame_caption_admission import SPACE,PRODUCER,canonical
    from .media_intelligence import Observation
except ImportError:
    from frame_caption_admission import SPACE,PRODUCER,canonical
    from media_intelligence import Observation

VERSION='prepared-caption-summary-v1'
SUFFIX=':'+VERSION
SPACE_JSON=json.dumps(SPACE,sort_keys=True)
SCHEMA="""CREATE TABLE IF NOT EXISTS prepared_caption_summary_lineage(
id TEXT PRIMARY KEY,owner TEXT NOT NULL,asset_id TEXT NOT NULL,
revision TEXT NOT NULL,inputs TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,
UNIQUE(owner,asset_id,revision));
CREATE INDEX IF NOT EXISTS prepared_summary_owner ON prepared_caption_summary_lineage(owner,state);
CREATE TABLE IF NOT EXISTS prepared_summary_failures(
id TEXT PRIMARY KEY,owner TEXT NOT NULL,asset_id TEXT NOT NULL,revision TEXT NOT NULL,
reason TEXT NOT NULL,attempts INTEGER NOT NULL,next_attempt REAL NOT NULL);
CREATE INDEX IF NOT EXISTS prepared_summary_failure_scope ON prepared_summary_failures(owner,asset_id,revision,next_attempt);"""

def record(owner,asset,revision,inputs):
    if not isinstance(inputs,list) or len(inputs)!=3:raise ValueError('Three admitted captions required')
    if any(not isinstance(i,dict) or set(i)!={'id','payload'} for i in inputs):raise ValueError('Invalid caption input')
    observations=[]
    for item in inputs:
        o=Observation.model_validate_json(item['payload'])
        if (item['id']!=o.analysis_key+':prepared-caption-v1'
            or (o.asset_id,o.content_revision,o.level,o.predicate,o.representation,o.coverage,o.epistemic_state,o.producer)
                !=(asset,revision,'L3','visible_frame_description','thumbnail','sampled_frames','inferred',PRODUCER)
            or o.start_seconds!=o.end_seconds or len(o.evidence_ids)!=1
            or not o.evidence_ids[0].startswith('sha256:')):
            raise ValueError('Invalid parent caption')
        observations.append(o)
    if not observations[0].start_seconds<observations[1].start_seconds<observations[2].start_seconds:
        raise ValueError('Distinct chronological samples required')
    key=hashlib.sha256(canonical([VERSION,owner,asset,revision,inputs]).encode()).hexdigest()
    value='Sampled frames only: '+' '.join(f'At {o.start_seconds:.6g} s: {o.value}' for o in observations)
    observation=Observation(asset_id=asset,content_revision=revision,analysis_key=key,
        representation='thumbnail',representation_revision='caption-set-sha256:'+key,
        level='L0',start_seconds=observations[0].start_seconds,end_seconds=observations[-1].end_seconds,
        predicate='sampled_frame_caption_summary',value=value,epistemic_state='inferred',
        evidence_ids=[o.evidence_ids[0] for o in observations],coverage='sampled_frames',
        confidence=None,confidence_basis='unmeasured',producer=VERSION)
    return key+SUFFIX,observation.model_dump()

def payload_matches(owner,asset,revision,inputs,identity,payload):
    try:
        key,observation=record(owner,asset,revision,json.loads(inputs))
        return int(key==identity and canonical(observation)==payload)
    except (ValueError,TypeError,KeyError,AttributeError):return 0

def cohort(db,agent):
    """Consume a materialized, owner-scoped authoritative prepared CTE."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_caption_summary_lineage'").fetchone():
        return "summaries AS MATERIALIZED (SELECT id,asset_id FROM prepared WHERE 0)",[]
    # Reuse the connection-local function even when other cursors are active.
    if not db.execute("SELECT 1 FROM pragma_function_list WHERE name='prepared_summary_payload_matches' AND narg=6").fetchone():
        db.create_function('prepared_summary_payload_matches',6,payload_matches,deterministic=True)
    return """summaries AS MATERIALIZED (
        SELECT s.id,s.asset_id FROM (SELECT DISTINCT asset_id,revision FROM prepared) p
        CROSS JOIN prepared_caption_summary_lineage s ON s.asset_id=p.asset_id AND s.revision=p.revision
        JOIN retrieval_records r ON r.id=s.id AND r.asset_id=s.asset_id AND r.revision=s.revision
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE s.owner=? AND s.state='active' AND coalesce(c.active,1)=1
        AND r.provider='apple_photos' AND r.level='L0' AND r.space=? AND length(r.vector)=1536
        AND json_valid(s.inputs) AND json_array_length(s.inputs)=3
        AND prepared_summary_payload_matches(s.owner,s.asset_id,s.revision,s.inputs,s.id,r.payload)=1
        AND NOT EXISTS(SELECT 1 FROM json_each(CASE WHEN json_valid(s.inputs) THEN s.inputs ELSE '[]' END) i
            WHERE NOT EXISTS(SELECT 1 FROM prepared p WHERE p.id=json_extract(i.value,'$.id')
                AND p.asset_id=s.asset_id AND p.revision=s.revision AND p.payload=json_extract(i.value,'$.payload')))
    )""",[agent,SPACE_JSON]

def active(db,identity):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_caption_summary_lineage'").fetchone():return False
    row=db.execute("SELECT owner,asset_id,revision FROM prepared_caption_summary_lineage WHERE id=? AND state='active'",(identity,)).fetchone()
    if not row:return False
    try:
        from .native_intelligence_inspection import prepared_caption_query
    except ImportError:
        from native_intelligence_inspection import prepared_caption_query
    owner,asset,revision=row
    sql,args=prepared_caption_query(db,owner)
    if sql is None:return False
    clause,params=cohort(db,owner)
    return bool(db.execute("WITH prepared AS MATERIALIZED (SELECT id,asset_id,revision,payload,seconds FROM ("+sql+
        ") WHERE asset_id=? AND revision=?), "+clause+" SELECT 1 FROM summaries WHERE id=?",
        args+[asset,revision]+params+[identity]).fetchone())

def invalidate(db,retrieval,*,owner=None,parent=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_caption_summary_lineage'").fetchone():return
    if owner is not None:
        rows=db.execute("SELECT id FROM prepared_caption_summary_lineage WHERE owner=? AND state='active'",(owner,)).fetchall()
    elif parent is not None:
        rows=db.execute("""SELECT s.id FROM prepared_caption_summary_lineage s
            WHERE s.state='active' AND EXISTS(SELECT 1 FROM json_each(s.inputs) i WHERE json_extract(i.value,'$.id')=?)""",(parent,)).fetchall()
    else:return
    for identity, in rows:
        retrieval._deactivate(db,identity)
        db.execute("UPDATE prepared_caption_summary_lineage SET state='invalidated' WHERE id=?",(identity,))

def select(native,limit=12):
    if not 1<=limit<=24:raise ValueError('Bounded summary batch required')
    try:
        from .native_intelligence_inspection import eligible_cohort,evidence_cohort
    except ImportError:
        from native_intelligence_inspection import eligible_cohort,evidence_cohort
    work=[]
    with native.r.db() as db:
        policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
        if not all(policy.get(k) for k in ('enabled','semantic_enrichment','prepared_media')):return []
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_caption_lineage'").fetchone():return []
        owners=[r[0] for r in db.execute("SELECT DISTINCT p.owner FROM prepared_caption_lineage p JOIN media_agents g ON g.id=p.owner AND g.revoked=0 WHERE p.state='active'")]
        for owner in owners:
            eligible,args=eligible_cohort(db,owner)
            cte,params=evidence_cohort(db,owner,eligible,args)
            rows=db.execute(cte+""", targets AS MATERIALIZED (
                SELECT p.asset_id,p.revision FROM prepared p JOIN flags f ON f.id=p.asset_id
                WHERE NOT f.summary
                AND NOT EXISTS(SELECT 1 FROM prepared_caption_summary_lineage s WHERE s.owner=? AND s.asset_id=p.asset_id AND s.revision=p.revision)
                AND NOT EXISTS(SELECT 1 FROM prepared_summary_failures x WHERE x.owner=? AND x.asset_id=p.asset_id AND x.revision=p.revision AND x.next_attempt>?)
                AND NOT EXISTS(SELECT 1 FROM indexing_progress x WHERE x.asset_id=p.asset_id AND x.revision=p.revision AND x.state='stopped')
                AND NOT EXISTS(SELECT 1 FROM semantic_enrichment x WHERE x.asset_id=p.asset_id AND x.revision=p.revision AND x.state='stopped')
                AND NOT EXISTS(SELECT 1 FROM temporal_depth_jobs x WHERE x.asset_id=p.asset_id AND x.revision=p.revision AND x.state='stopped')
                GROUP BY p.asset_id,p.revision HAVING count(*)=3 AND count(DISTINCT p.seconds)=3
                ORDER BY p.asset_id,p.revision LIMIT ?)
                SELECT p.asset_id,p.revision,p.id,p.payload FROM prepared p JOIN targets t
                ON t.asset_id=p.asset_id AND t.revision=p.revision ORDER BY p.asset_id,p.revision,p.seconds,p.id""",params+[owner,owner,time.time(),limit-len(work)]).fetchall()
            groups={}
            for asset,rev,identity,payload in rows:groups.setdefault((asset,rev),[]).append({'id':identity,'payload':payload})
            for (asset,rev),inputs in groups.items():
                identity,observation=record(owner,asset,rev,inputs)
                if db.execute('SELECT 1 FROM context_nodes WHERE node_id=? AND active=0',(identity,)).fetchone():continue
                work.append((owner,asset,rev,inputs,identity,observation))
            if len(work)>=limit:break
    return work

def embedding_batches(native,model,texts,max_calls=9):
    """Bounded breadth-first bisection of input-specific rejection.
    Infrastructure/model failures propagate; never multiply a service outage."""
    pending=deque([texts]);valid={};rejected={};calls=0
    while pending and calls<max_calls:
        batch=pending.popleft()
        if not batch:continue
        calls+=1
        try:
            result=native.r.ollama('/api/embed',{'model':model,'input':batch,'truncate':False,'keep_alive':-1})
        except HTTPError as error:
            if error.code not in (413,422):raise
            if len(batch)==1:rejected[batch[0]]='input_rejected';continue
            middle=len(batch)//2
            pending.extend((batch[:middle],batch[middle:]))
            continue
        vectors=result.get('embeddings')
        if not isinstance(vectors,list) or len(vectors)!=len(batch):raise ValueError('Incomplete embedding response')
        for value,vector in zip(batch,vectors):
            try:
                v=native.normalized(vector)
                if len(v)!=SPACE['dimensions'] or not all(math.isfinite(x) for x in v) or abs(sum(x*x for x in v)-1)>.002:
                    raise ValueError('Invalid vector contract')
            except (TypeError,ValueError,OverflowError):
                rejected[value]='invalid_vector'
                continue
            valid[value]=v
    return valid,rejected

def defer_input(db,owner,asset,revision,identity,reason,now):
    attempts=1+int((db.execute('SELECT attempts FROM prepared_summary_failures WHERE id=?',(identity,)).fetchone() or [0])[0])
    jitter=int(hashlib.sha256((identity+str(attempts)).encode()).hexdigest()[:8],16)/0xffffffff
    delay=min(86400,900*2**min(attempts-1,7))*(.5+.5*jitter)
    db.execute("""INSERT INTO prepared_summary_failures VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET reason=excluded.reason,attempts=excluded.attempts,next_attempt=excluded.next_attempt""",
        (identity,owner,asset,revision,reason,attempts,now+delay))

def publish(native,work):
    if not work or native.maintenance:return 0
    if len(work)>24:raise ValueError('Bounded summary batch required')
    model,digest=native.embedding_space()
    if model!=SPACE['model'] or digest.removeprefix('sha256:')!=SPACE['digest']:raise ValueError('Canonical text model changed')
    texts=list(dict.fromkeys(item[-1]['value'] for item in work))
    by_text,rejected=embedding_batches(native,model,texts)
    if native.embedding_space()!=(model,digest):raise ValueError('Canonical text model changed during embedding')
    try:
        from .native_intelligence_inspection import prepared_caption_query,current_video_coverages
    except ImportError:
        from native_intelligence_inspection import prepared_caption_query,current_video_coverages
    written=0
    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
        if native.maintenance or not all(policy.get(k) for k in ('enabled','semantic_enrichment','prepared_media')):return 0
        groups={}
        for item in work:groups.setdefault(item[0],[]).append(item)
        for owner,items in groups.items():
            facts=current_video_coverages(db,owner,[(i[1],i[2]) for i in items])
            sql,args=prepared_caption_query(db,owner)
            if sql is None:continue
            for _,asset,rev,inputs,identity,observation in items:
                if native.maintenance:break
                if asset not in facts or facts[asset]['summary']:continue
                if db.execute("""SELECT 1 FROM indexing_progress WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped'""",(asset,rev,asset,rev,asset,rev)).fetchone():continue
                live=db.execute("SELECT id,payload FROM ("+sql+") WHERE asset_id=? AND revision=? ORDER BY seconds,id",args+[asset,rev]).fetchall()
                if [tuple(row) for row in live]!=[(i['id'],i['payload']) for i in inputs]:continue
                if record(owner,asset,rev,inputs)!=(identity,observation):continue
                if db.execute('SELECT 1 FROM context_nodes WHERE node_id=? AND active=0',(identity,)).fetchone():continue
                if db.execute("SELECT 1 FROM prepared_caption_summary_lineage WHERE owner=? AND asset_id=? AND revision=?",(owner,asset,rev)).fetchone():continue
                value=observation['value']
                if value in rejected:
                    defer_input(db,owner,asset,rev,identity,rejected[value],time.time())
                    continue
                if value not in by_text:continue # split budget exhausted; leave pending
                db.execute("INSERT INTO prepared_caption_summary_lineage VALUES(?,?,?,?,?,'active',?)",(identity,owner,asset,rev,canonical(inputs),time.time()))
                native.retrieval._write(db,identity,asset,rev,SPACE_JSON,'L0','apple_photos',observation,by_text[observation['value']])
                if not active(db,identity):raise ValueError('Summary lineage verification failed')
                db.execute('DELETE FROM prepared_summary_failures WHERE id=?',(identity,))
                written+=1
    if written:native.retrieval.reconcile()
    return written
