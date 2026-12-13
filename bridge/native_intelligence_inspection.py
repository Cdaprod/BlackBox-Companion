"""Bounded, current-revision inspection of one agent's authoritative publication paths.
No inference, writes, cross-agent evidence, global metrics or original media."""
from array import array
from contextlib import contextmanager
import sqlite3
import hashlib
import json
import math
import random
import time

MAX_RECORDS = 24
MAX_PREPARED_CAPTIONS = 24

def bound_prepared_candidate(identity,agent,asset,revision,stamp,derivative,review,raw):
    """Validate the exact immutable publication identity and review binding.
    SQLite REAL affinity can turn an integral published JSON timestamp into a
    float; accept only the original int/float representation whose digest matches.
    """
    try:
        from .frame_caption_admission import Candidate,PROMPT_DIGEST
    except ImportError:
        from frame_caption_admission import Candidate,PROMPT_DIGEST
    try:
        payload=json.loads(raw)
        stamps=[stamp]
        if type(stamp) is float and stamp.is_integer():stamps.append(int(stamp))
        for seconds in stamps:
            try:
                candidate=Candidate.parse({'id':payload['analysis_key'],'owner':agent,'asset':asset,
                    'revision':revision,'seconds':seconds,'derivative_sha256':derivative,
                    'producer':payload['producer'],'prompt_digest':PROMPT_DIGEST,'caption':payload['value']})
            except (ValueError,TypeError,KeyError,OverflowError):continue
            if candidate.record_id==identity and candidate.review_digest==review:return candidate
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):pass
    return None

def prepared_caption_query(db,agent,*,eligible_only=False):
    """One reusable authorization predicate for selected and aggregate reads.

    Admission receipts are historical publication authority, not a request to
    requalify a running model. Current activation/policy is not a revocation.
    Old schemas without both tables supply no prepared evidence.
    """
    tables=db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('prepared_caption_lineage','prepared_caption_admission_receipts')").fetchone()[0]
    if tables!=2:return None,[]
    try:
        from .frame_caption_admission import SPACE,PRODUCER
    except ImportError:
        from frame_caption_admission import SPACE,PRODUCER
    if not db.execute("SELECT 1 FROM pragma_function_list WHERE name='studio_prepared_bound' AND narg=8").fetchone():
        db.create_function('studio_prepared_bound',8,lambda *args: int(bound_prepared_candidate(*args) is not None),deterministic=True)
    sql="""SELECT r.id,r.asset_id,r.revision,r.space,r.vector,r.payload,
        p.local_id,p.seconds,p.derivative_sha256,p.review_digest,a.mode,a.qualification_digest
        FROM prepared_caption_lineage p
        CROSS JOIN prepared_caption_admission_receipts a ON a.id=p.id
        CROSS JOIN retrieval_records r ON r.id=p.id AND r.asset_id=p.asset_id AND r.revision=p.revision
        CROSS JOIN media_assets m ON m.id=p.asset_id AND m.revision=p.revision AND m.source='apple_photos'
        CROSS JOIN media_agents g ON g.id=p.owner AND g.revoked=0
        CROSS JOIN native_assets n ON n.agent_id=p.owner AND n.asset_id=p.asset_id AND n.local_id=p.local_id
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE p.owner=? AND p.state='active' AND coalesce(c.active,1)=1
        AND json_extract(n.payload,'$.revision')=p.revision
        AND json_extract(n.payload,'$.local_identifier')=p.local_id
        AND json_extract(n.payload,'$.media_type')='video'
        AND json_type(n.payload,'$.duration') IN ('integer','real')
        AND p.seconds>=0 AND p.seconds<=json_extract(n.payload,'$.duration')
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)
        AND length(p.derivative_sha256)=64 AND p.derivative_sha256 NOT GLOB '*[^0-9a-f]*'
        AND length(p.review_digest)=64 AND p.review_digest NOT GLOB '*[^0-9a-f]*'
        AND ((a.mode='reviewed' AND a.qualification_digest IS NULL) OR
             (a.mode='model_inferred' AND length(a.qualification_digest)=64 AND a.qualification_digest NOT GLOB '*[^0-9a-f]*'))
        AND r.provider='apple_photos' AND r.level='L3' AND r.space=?
        AND r.vector IS NOT NULL AND length(r.vector)=?
        AND length(r.payload)<=65536 AND json_valid(r.payload)
        AND length(r.id)=length(':prepared-caption-v1')+64
        AND substr(r.id,1,64) NOT GLOB '*[^0-9a-f]*'
        AND r.id=json_extract(r.payload,'$.analysis_key')||':prepared-caption-v1'
        AND json_extract(r.payload,'$.asset_id')=p.asset_id
        AND json_extract(r.payload,'$.content_revision')=p.revision
        AND json_extract(r.payload,'$.level')='L3'
        AND json_extract(r.payload,'$.predicate')='visible_frame_description'
        AND json_extract(r.payload,'$.epistemic_state')='inferred'
        AND json_extract(r.payload,'$.coverage')='sampled_frames'
        AND json_extract(r.payload,'$.representation')='thumbnail'
        AND json_extract(r.payload,'$.representation_revision')='prepared-sha256:'||p.derivative_sha256
        AND json_extract(r.payload,'$.start_seconds')=p.seconds AND json_extract(r.payload,'$.end_seconds')=p.seconds
        AND json_array_length(r.payload,'$.evidence_ids')=1
        AND json_extract(r.payload,'$.evidence_ids[0]')='sha256:'||p.derivative_sha256
        AND json_extract(r.payload,'$.producer')=?
        AND json_type(r.payload,'$.value')='text' AND length(trim(json_extract(r.payload,'$.value'))) BETWEEN 1 AND 400
        AND studio_prepared_bound(r.id,p.owner,p.asset_id,p.revision,p.seconds,p.derivative_sha256,p.review_digest,r.payload)=1"""
    if eligible_only:
        sql+=" AND (p.asset_id,p.revision) IN (SELECT id,revision FROM eligible)"
    return sql,[agent,json.dumps(SPACE,sort_keys=True),4*SPACE['dimensions'],PRODUCER]

def prepared_caption_evidence(db,agent,asset,local,revision):
    sql,args=prepared_caption_query(db,agent)
    if sql is None:return []
    rows=db.execute("SELECT * FROM ("+sql+") WHERE asset_id=? AND local_id=? AND revision=? ORDER BY seconds,id LIMIT ?",
        args+[asset,local,revision,MAX_PREPARED_CAPTIONS]).fetchall()
    result=[]
    for identity,_,_,raw_space,blob,raw,_,stamp,derivative,review,mode,qualification in rows:
        try:
            payload=json.loads(raw);space=json.loads(raw_space)
            candidate=bound_prepared_candidate(identity,agent,asset,revision,stamp,derivative,review,raw)
            if candidate is None:continue
            values=array('f');values.frombytes(blob)
            if len(values)!=space['dimensions'] or not all(math.isfinite(v) for v in values):continue
            signature=hashlib.sha256(json.dumps(space,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            result.append({'id':identity,'seconds':stamp,'caption':candidate.caption,'producer':candidate.producer,
                'admissionMode':mode,'qualificationDigest':qualification,
                'embedding':{'recordID':identity,'assetRevision':revision,'space':{
                    'model':space['model'],'revision':space['digest'],'signature':signature,'dimensions':space['dimensions']},
                    'coordinates':list(values)}})
        except (ValueError,TypeError,KeyError,OverflowError):continue
    return result


class InspectionBudgetExceeded(RuntimeError):
    pass

@contextmanager
def query_budget(db, seconds=2.0):
    """Read transaction with a bounded SQLite VM budget. No persistent changes."""
    deadline=time.monotonic()+seconds
    interrupted=False
    def expired():
        nonlocal interrupted
        interrupted=time.monotonic()>deadline
        return int(interrupted)
    db.set_progress_handler(expired,1000)
    try:
        db.execute('BEGIN')
        yield
    except sqlite3.OperationalError as error:
        # SQLite hides a nested query interruption behind a callback error.
        # Classify only our own expired budget, preserving other SQL failures.
        if not interrupted and 'interrupted' not in str(error).lower():raise
        raise InspectionBudgetExceeded('Intelligence inspection exceeded query budget') from error
    finally:
        db.set_progress_handler(None,0)
        # End this read snapshot explicitly, including on timeout.
        db.rollback()


def selected_poster_evidence(db,agent,asset,local,revision):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_poster_lineage'").fetchone():return None,None
    try:
        from .prepared_poster_worker import active_lineage
        from .prepared_poster_description import active_lineage as description_active
    except ImportError:
        from prepared_poster_worker import active_lineage
        from prepared_poster_description import active_lineage as description_active
    def embedding(key,space_raw,blob):
        space=json.loads(space_raw);dim=space['dimensions']
        values=array('f');values.frombytes(blob)
        if type(dim) is not int or len(values)!=dim or not all(math.isfinite(v) for v in values):return None
        return {'recordID':key,'assetRevision':revision,'space':{'model':space['model'],'revision':space.get('revision') or space.get('digest'),
            'signature':hashlib.sha256(json.dumps(space,sort_keys=True,separators=(',',':')).encode()).hexdigest(),'dimensions':dim},'coordinates':list(values)}
    rows=db.execute("""SELECT p.id,r.space,r.vector FROM prepared_poster_lineage p JOIN retrieval_records r ON r.id=p.id
        WHERE p.owner=? AND p.asset_id=? AND p.local_id=? AND p.revision=? AND p.state='active' ORDER BY p.id LIMIT 8""",
        (agent,asset,local,revision)).fetchall()
    for key,space,blob in rows:
        if not active_lineage(db,key):continue
        visual=embedding(key,space,blob)
        if visual is None:continue
        description=None
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_poster_description_lineage'").fetchone():
            row=db.execute("""SELECT d.id,r.space,r.vector,r.payload FROM prepared_poster_description_lineage d
                JOIN retrieval_records r ON r.id=d.id WHERE d.parent=? AND d.state='active'""",(key,)).fetchone()
            if row and description_active(db,row[0]):
                vector=embedding(*row[:3])
                if vector:description={'embedding':vector,'caption':json.loads(row[3])['value']}
        return visual,description
    return None,None

def selected_evidence(db, agent, local_identifier, revision):
    source = db.execute("""SELECT a.id,n.payload FROM native_assets n
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        JOIN media_assets a ON a.id=n.asset_id AND a.source='apple_photos'
        WHERE n.agent_id=? AND n.local_id=? AND a.revision=?
        AND json_extract(n.payload,'$.revision')=?
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id) LIMIT 1""",
        (agent,local_identifier,revision,revision)).fetchone()
    if source is None:
        return None
    # Restrict to direct visual records from completed jobs owned by this agent.
    rows = db.execute("""SELECT r.id,r.space,r.vector,r.payload
        FROM retrieval_records r
        JOIN media_analysis m ON m.key=substr(r.id,1,instr(r.id,':')-1)
            AND m.asset_id=r.asset_id AND m.revision=r.revision AND m.state='completed'
        JOIN native_jobs j ON j.key=m.key AND j.agent_id=?
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.asset_id=? AND r.revision=? AND r.provider='apple_photos'
        AND r.level='L3' AND r.id LIKE j.key||':visual:%'
        AND json_extract(j.payload,'$.local_identifier')=?
        AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0
        AND length(r.payload)<=65536 AND length(r.space)<=8192
        AND r.vector IS NOT NULL AND length(r.vector) BETWEEN 4 AND 16384
        AND coalesce(c.active,1)=1 ORDER BY r.id LIMIT ?""",
        (agent,source[0],revision,local_identifier,MAX_RECORDS)).fetchall()
    result = {'schemaVersion':1,'localIdentifier':local_identifier,'revision':revision,
              'embedding':None,'temporal':None,'relationships':None,'inferenceHistory':[],'preparedCaptions':[]}
    try:
        duration=json.loads(source[1]).get('duration')
    except (ValueError,TypeError,AttributeError):
        duration=None
    duration=duration if type(duration) in (int,float) and math.isfinite(duration) and duration>0 else None
    observations=[]
    for identity,space_raw,blob,payload_raw in rows:
        try:
            space=json.loads(space_raw); payload=json.loads(payload_raw)
            if not isinstance(space,dict) or not isinstance(payload,dict):continue
            dim=space.get('dimensions'); model=space.get('model'); version=space.get('revision') or space.get('digest')
            if type(dim) is not int or not 1<=dim<=4096 or len(blob)!=4*dim:continue
            if not isinstance(model,str) or not model or not isinstance(version,str) or not version:continue
            values=array('f');values.frombytes(blob)
            if len(values)!=dim or not all(math.isfinite(v) for v in values):continue
            if payload.get('coverage')!='sampled_frames' or payload.get('epistemic_state')!='observed':continue
            if result['embedding'] is None:
                signature=hashlib.sha256(json.dumps(space,sort_keys=True,separators=(',',':')).encode()).hexdigest()
                result['embedding']={'recordID':identity,'assetRevision':revision,'space':{
                    'model':model,'revision':version,'signature':signature,'dimensions':dim},
                    'coordinates':list(values)}
            stamp=payload.get('start_seconds')
            if duration is not None and type(stamp) in (int,float) and math.isfinite(stamp) and 0<=stamp<=duration:
                observations.append({'id':identity,'revision':revision,'start':stamp,'end':stamp,
                                     'kind':'sampledFrame','label':'Persisted direct visual evidence'})
        except (ValueError,TypeError,OverflowError):
            continue
    result['preparedCaptions']=prepared_caption_evidence(db,agent,source[0],local_identifier,revision)
    result['posterEmbedding'],result['posterDescription']=selected_poster_evidence(db,agent,source[0],local_identifier,revision)
    if duration is not None:
        for caption in result['preparedCaptions']:
            if 0<=caption['seconds']<=duration:
                observations.append({'id':caption['id'],'revision':revision,'start':caption['seconds'],'end':caption['seconds'],
                    'kind':'preparedCaption','label':caption['caption']+' · '+caption['admissionMode']})
        observations.extend(semantic_intervals(db,agent,source[0],local_identifier,revision,duration))
    result['inferenceHistory']=inference_history(db,agent,source[0],local_identifier,revision)
    if duration is not None and observations:
        result['temporal']={'revision':revision,'duration':duration,'observations':observations}
    result['relationships']=related_evidence(db,agent,source[0],revision)
    return result

def semantic_intervals(db,agent,asset,local,revision,duration):
    # Current, active retrieval observations; embeddings are not required.
    rows=db.execute("""SELECT r.id,r.payload,m.key FROM retrieval_records r
        JOIN media_analysis m ON m.key=substr(r.id,1,instr(r.id,':')-1)
            AND m.asset_id=r.asset_id AND m.revision=r.revision AND m.state='completed'
        JOIN native_jobs j ON j.key=m.key AND j.agent_id=?
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.asset_id=? AND r.revision=? AND r.provider='apple_photos'
        AND json_extract(j.payload,'$.local_identifier')=?
        AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0
        AND coalesce(c.active,1)=1 AND length(r.payload)<=65536
        AND r.id NOT LIKE '%:prepared-caption-v1'
        AND json_extract(r.payload,'$.predicate') IN ('visible_frame_description','sampled_visual_change','sampled_interval_description')
        ORDER BY r.id LIMIT 72""",(agent,asset,revision,local)).fetchall()
    observations=[]
    for identity,raw,key in rows:
        try:
            o=json.loads(raw)
            if o.get('asset_id')!=asset or o.get('content_revision')!=revision or o.get('analysis_key')!=key:continue
            if o.get('coverage')!='sampled_frames' or o.get('epistemic_state')!='inferred':continue
            evidence=o.get('evidence_ids')
            if not isinstance(evidence,list) or not 1<=len(evidence)<=32 or not all(isinstance(v,str) and v for v in evidence):continue
            start=o.get('start_seconds');end=o.get('end_seconds');label=o.get('value')
            if not all(type(v) in (float,int) and math.isfinite(v) for v in (start,end)) or not 0<=start<=end<=duration:continue
            if not isinstance(label,str) or not label.strip():continue
            predicate=o['predicate']
            kind={'visible_frame_description':'inferredFrame','sampled_visual_change':'inferredChange','sampled_interval_description':'inferredInterval'}[predicate]
            if kind=='inferredFrame' and start!=end:continue
            observations.append({'id':identity,'revision':revision,'start':start,'end':end,'kind':kind,'label':label[:1000]})
        except (ValueError,TypeError,AttributeError,KeyError):continue
    return observations

def inference_history(db,agent,asset,local,revision):
    # Last completed own-source reports, not a live runtime probe or global batch count.
    rows=db.execute("""SELECT m.key,m.updated,m.result FROM media_analysis m
        JOIN native_jobs j ON j.key=m.key AND j.agent_id=?
        WHERE m.asset_id=? AND m.revision=? AND m.state='completed'
        AND json_extract(j.payload,'$.local_identifier')=?
        AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0
        AND m.result IS NOT NULL AND length(m.result)<=262144 ORDER BY m.updated DESC,m.key LIMIT 16""",
        (agent,asset,revision,local)).fetchall()
    observations=[]
    def number(v):
        return v if type(v) in (float,int) and math.isfinite(v) and 0<=v<=86400000 else None
    for key,updated,raw in rows:
        try:
            report=json.loads(raw)
            if report.get('asset_id')!=asset or report.get('revision')!=revision:continue
            if type(updated) not in (float,int) or not math.isfinite(updated) or not 0<updated<=time.time()+5:continue
            space=report.get('space'); metrics=report.get('metrics') or {}
            if not isinstance(metrics,dict):continue
            kind=None; elapsed=None; batch=None; runtime=None
            if report.get('purpose')=='direct_perception' and isinstance(space,dict):
                model=space.get('model'); version=space.get('revision') or space.get('digest')
                runtime=space.get('runtime')
                execution=report.get('encoder_execution')
                if isinstance(execution,dict) and execution.get('checkpoint')==version:
                    runtime=' / '.join(str(execution[k]) for k in ('engine','device','precision') if isinstance(execution.get(k),str)) or runtime
                receipt=report.get('batch_receipt')
                if isinstance(receipt,dict):
                    timing=receipt.get('model_timing')
                    if isinstance(timing,dict):elapsed=number(timing.get('service_ms'))
                    if elapsed is not None:kind='encoderService'
                    # A shared batch is not an own-agent batch; omit its size.
                    if receipt.get('jobs')==1 and type(receipt.get('images')) is int and 1<=receipt['images']<=256:batch=receipt['images']
                if elapsed is None:
                    elapsed=number(metrics.get('encoding_and_transport_ms'));kind='encodingTransport'
            else:
                model=report.get('model');version=report.get('model_digest')
                runtime=report.get('inference_profile')
                seconds=number(metrics.get('inference_seconds'))
                if seconds is not None:elapsed=number(seconds*1000);kind='semanticWall'
            if not all(isinstance(v,str) and 0<len(v)<=512 for v in (model,version)):continue
            if elapsed is None or kind is None:continue
            observations.append({'id':key,'model':model,'revision':version,'runtime':runtime[:512] if isinstance(runtime,str) and runtime else None,
                'completedAt':updated,'kind':kind,'elapsedMilliseconds':elapsed,'batchImages':batch})
        except (ValueError,TypeError,AttributeError,OverflowError):continue
    return observations

def session_related_evidence(db,agent,asset,revision):
    """Resolve existing capture-session candidates without copying asset evidence."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='contextual_relationships' AND type='table'").fetchone():return []
    try:
        from .discovery_plans import RelationshipLedger,relationship_policy,relationship_scope,identity
    except ImportError:
        from discovery_plans import RelationshipLedger,relationship_policy,relationship_scope,identity
    policy=relationship_policy(db);scope=relationship_scope(policy)
    rows=db.execute("""SELECT id,payload FROM contextual_relationships
        WHERE state='current' AND kind IN ('recording_session_candidate','spatiotemporal_session_candidate')
        AND partition_key LIKE ? AND EXISTS(SELECT 1 FROM json_each(CASE WHEN json_valid(payload) THEN payload ELSE '{}' END,'$.sources') s
            WHERE json_extract(s.value,'$.asset_id')=? AND json_extract(s.value,'$.revision')=?)
        ORDER BY updated DESC,id LIMIT 4""",(scope+':%',asset,revision)).fetchall()
    def owned(target,rev):
        refs=db.execute("""SELECT n.local_id FROM native_assets n JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
            JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
            WHERE n.agent_id=? AND n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision
            AND json_extract(n.payload,'$.local_identifier')=n.local_id
            AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)""",
            (rev,agent,target)).fetchall()
        return refs[0][0] if len(refs)==1 else None
    if owned(asset,revision) is None:return []
    edges=[];seen=set()
    for key,raw in rows:
        try:
            payload=json.loads(raw)
            if identity(payload)!=key or not RelationshipLedger.valid(db,payload,policy):continue
            sources=payload['sources']
            origin=next(x['capture_time_ms'] for x in sources if x['asset_id']==asset and x['revision']==revision)
            # Closest chronological neighbors, not generic visual similarity.
            for source in sorted(sources,key=lambda x:(abs(x['capture_time_ms']-origin),x['asset_id'])):
                target,rev=source['asset_id'],source['revision']
                if target==asset or target in seen:continue
                local=owned(target,rev)
                if local is None:continue
                seen.add(target)
                edges.append({'id':hashlib.sha256((key+':'+asset+':'+target).encode()).hexdigest(),
                    'sourceRevision':revision,'targetRevision':rev,'targetLocalIdentifier':local,
                    'title':'Nearby recording · '+str(abs(source['capture_time_ms']-origin)//60000)+' min',
                    'predicate':'Inferred capture-session proximity · event not confirmed',
                    'evidenceIDs':[key,'capture:'+asset+':'+revision,'capture:'+target+':'+rev]})
                if len(edges)==8:return edges
        except (ValueError,KeyError,TypeError,StopIteration):continue
    return edges


def related_evidence(db,agent,asset,revision):
    visual=visual_related_evidence(db,agent,asset,revision)
    sessions=session_related_evidence(db,agent,asset,revision)
    if not sessions:return visual
    return {'sourceRevision':revision,'edges':(visual['edges'] if visual else [])+sessions}


def visual_related_evidence(db,agent,asset,revision):
    row=db.execute("SELECT payload FROM media_relationships WHERE id=?",('visual-neighbors:'+asset,)).fetchone()
    if row is None:return None
    try:
        relation=json.loads(row[0])
        if relation.get('revision')!=revision or relation.get('asset_id')!=asset or relation.get('kind')!='visual_neighbors':return None
        space=relation['space'];seed=relation['node_id'];neighbors=relation['neighbors']
        if not isinstance(space,str) or not isinstance(seed,str) or not isinstance(neighbors,list):return None
        def current(node,expected_asset,expected_revision):
            return db.execute("""SELECT 1 FROM retrieval_records r
                JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision AND a.source='apple_photos'
                JOIN media_analysis m ON m.key=substr(r.id,1,instr(r.id,':')-1)
                AND m.asset_id=r.asset_id AND m.revision=r.revision AND m.state='completed'
                JOIN native_jobs j ON j.key=m.key AND j.agent_id=?
                JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                LEFT JOIN context_nodes c ON c.node_id=r.id
                WHERE r.id=? AND r.asset_id=? AND r.revision=? AND r.space=?
                AND r.level='L3' AND r.provider='apple_photos' AND r.id LIKE j.key||':visual:%'
                AND r.vector IS NOT NULL AND coalesce(c.active,1)=1
                AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0
                AND EXISTS(SELECT 1 FROM native_assets n WHERE n.agent_id=j.agent_id
                    AND n.asset_id=a.id AND n.local_id=json_extract(j.payload,'$.local_identifier')
                    AND json_extract(n.payload,'$.revision')=a.revision)""",
                (agent,node,expected_asset,expected_revision,space)).fetchone() is not None
        if not current(seed,asset,revision):return None
        edges=[];seen=set()
        for n in neighbors[:5]:
            if not isinstance(n,dict):continue
            target=n.get('asset_id');rev=n.get('revision');node=n.get('node_id');score=n.get('similarity')
            if not all(isinstance(v,str) and v for v in (target,rev,node)):continue
            if target==asset or target in seen or type(score) not in (float,int) or not math.isfinite(score) or not .65<=score<=1:continue
            if not current(node,target,rev):continue
            references=db.execute("""SELECT n.local_id FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                WHERE n.agent_id=? AND n.asset_id=? AND json_extract(n.payload,'$.revision')=?
                AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)""",
                (agent,target,rev)).fetchall()
            target_local=references[0][0] if len(references)==1 else None
            seen.add(target)
            edges.append({'id':hashlib.sha256((seed+':'+node).encode()).hexdigest(),
                'sourceRevision':revision,'targetRevision':rev,'targetLocalIdentifier':target_local,'title':'Related recording · '+target[:12],
                'predicate':'Sampled same-space visual similarity · '+format(score,'.3f'),
                'evidenceIDs':[seed,node]})
        return {'sourceRevision':revision,'edges':edges}
    except (KeyError,ValueError,TypeError,AttributeError):return None

# Both authoritative paths share the same own-agent eligible video denominator.
def poster_cohort(db):
    # Backwards compatible: older bridges/fixtures have no poster schema.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_poster_lineage'").fetchone():return None
    try:
        from .prepared_poster_worker import identity,SPACE_JSON
    except ImportError:
        from prepared_poster_worker import identity,SPACE_JSON
    if not db.execute("SELECT 1 FROM pragma_function_list WHERE name='studio_poster_identity' AND narg=5").fetchone():
        db.create_function('studio_poster_identity',5,identity,deterministic=True)
    cohort="""posters AS MATERIALIZED (
        SELECT p.id,p.asset_id,p.created FROM prepared_poster_lineage p
        JOIN eligible e ON e.id=p.asset_id AND e.revision=p.revision
        JOIN media_agents g ON g.id=p.owner AND g.revoked=0
        JOIN native_assets n ON n.agent_id=p.owner AND n.asset_id=p.asset_id AND n.local_id=p.local_id
        JOIN retrieval_records r ON r.id=p.id AND r.asset_id=p.asset_id AND r.revision=p.revision
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE p.owner=? AND p.state='active' AND coalesce(c.active,1)=1
        AND json_extract(n.payload,'$.revision')=p.revision
        AND json_extract(n.payload,'$.local_identifier')=p.local_id
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)
        AND r.space=? AND r.level='L0' AND r.provider='apple_photos' AND length(r.vector)=1024
        AND json_extract(r.payload,'$.predicate')='poster_image_embedding'
        AND json_extract(r.payload,'$.coverage')='poster_only'
        AND json_type(r.payload,'$.start_seconds') IS NULL AND json_type(r.payload,'$.end_seconds') IS NULL
        AND json_extract(r.payload,'$.representation_revision')='prepared-sha256:'||p.derivative_sha256
        AND json_extract(r.payload,'$.evidence_ids[0]')='sha256:'||p.derivative_sha256
        AND p.id=studio_poster_identity(p.owner,p.asset_id,p.revision,p.local_id,p.derivative_sha256)
    ) """
    return cohort,[SPACE_JSON]

def eligible_cohort(db, agent, asset=None, revision=None):
    policy_row=db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()
    if policy_row is None:raise ValueError('Indexing policy unavailable')
    policy=json.loads(policy_row[0])
    eligible="""SELECT DISTINCT a.id,a.revision FROM native_assets n
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        JOIN media_assets a ON a.id=n.asset_id AND a.source='apple_photos'
        WHERE n.agent_id=? AND json_extract(n.payload,'$.revision')=a.revision
        AND json_extract(n.payload,'$.media_type')='video'
        AND CAST(json_extract(n.payload,'$.duration') AS REAL)>0"""
    args=[agent]
    if not policy.get('include_screen_media',False):
        eligible+=" AND coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screen_recording','screenshot')"
    if policy.get('asset_ids'):
        eligible+=" AND a.id IN ("+",".join("?" for _ in policy['asset_ids'])+")"
        args.extend(policy['asset_ids'])
    if asset is not None:
        eligible+=" AND a.id=? AND a.revision=?"
        args.extend([asset,revision])
    return eligible,args

def evidence_cohort(db,agent,eligible,args):
    # Materialize the eligible references and authoritative jobs once.
    # Keep only lightweight identities until the bounded vector sample is read.
    cte="""WITH eligible AS MATERIALIZED ("""+eligible+"""), owned_jobs AS MATERIALIZED (
        SELECT m.key,m.asset_id,m.revision,m.state,m.updated,j.lease_until FROM eligible e
        CROSS JOIN media_analysis m ON m.asset_id=e.id AND m.revision=e.revision
        CROSS JOIN native_jobs j ON j.key=m.key
        WHERE j.agent_id=?
        AND EXISTS(SELECT 1 FROM native_assets n WHERE n.agent_id=j.agent_id
            AND n.asset_id=m.asset_id AND n.local_id=json_extract(j.payload,'$.local_identifier')
            AND json_extract(n.payload,'$.revision')=m.revision)
        AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0
    ), owned AS MATERIALIZED (
        SELECT r.id,r.asset_id,CASE
            WHEN r.level='L3' AND r.id LIKE j.key||':visual:%' THEN 'L3 visual'
            WHEN r.level='L3' AND json_extract(r.payload,'$.predicate')='visible_frame_description' THEN 'L3 text'
            WHEN r.level='L0' AND json_extract(r.payload,'$.predicate')='sampled_video_description' THEN 'L0'
            WHEN r.level='L1' AND json_extract(r.payload,'$.predicate')='sampled_interval_description' THEN 'L1'
            WHEN r.level='L2' AND json_extract(r.payload,'$.predicate')='sampled_visual_change' THEN 'L2'
            ELSE NULL END AS kind
        FROM eligible e CROSS JOIN retrieval_records r ON r.asset_id=e.id AND r.revision=e.revision
        JOIN owned_jobs j ON j.key=substr(r.id,1,instr(r.id,':')-1)
        AND j.asset_id=r.asset_id AND j.revision=r.revision AND j.state='completed'
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.provider='apple_photos' AND r.vector IS NOT NULL AND coalesce(c.active,1)=1
        AND r.id NOT LIKE '%:prepared-caption-v1'
    ) """
    params=args+[agent]
    prepared_sql,prepared_args=prepared_caption_query(db,agent,eligible_only=True)
    if prepared_sql is None:
        cte+=", prepared AS MATERIALIZED (SELECT id,asset_id,'' AS revision,'' AS payload,0 AS seconds FROM owned WHERE 0)"
    else:
        cte+=", prepared AS MATERIALIZED (SELECT p.id,p.asset_id,p.revision,p.payload,p.seconds FROM ("+prepared_sql+") p WHERE (p.asset_id,p.revision) IN (SELECT id,revision FROM eligible))"
        params+=prepared_args
    try:
        from .prepared_caption_summary import cohort as summary_cohort
    except ImportError:
        from prepared_caption_summary import cohort as summary_cohort
    clause,summary_args=summary_cohort(db,agent)
    cte+=","+clause
    params+=summary_args
    cte+=", combined AS MATERIALIZED (SELECT id,asset_id,kind FROM owned UNION ALL SELECT id,asset_id,'L3 text' FROM prepared UNION ALL SELECT id,asset_id,'L0' FROM summaries) "
    # Coverage is a partition of current video revisions, never a sum of
    # overlapping vector counts. Poster description admission is checked using
    # the same exact lineage validator as selected evidence and search.
    poster=poster_cohort(db)
    if poster:
        clause,space_params=poster
        cte+=","+clause
        params += [agent]+space_params
    else:cte+=", posters AS MATERIALIZED (SELECT id,asset_id,0 AS created FROM owned WHERE 0) "
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_poster_description_lineage'").fetchone():
        try:
            from .prepared_poster_description import payload_matches,SPACE_JSON
        except ImportError:
            from prepared_poster_description import payload_matches,SPACE_JSON
        if not db.execute("SELECT 1 FROM pragma_function_list WHERE name='studio_description_payload' AND narg=7").fetchone():
            db.create_function('studio_description_payload',7,payload_matches,deterministic=True)
        cte+=""", descriptions AS MATERIALIZED (
            SELECT DISTINCT p.asset_id FROM posters p JOIN prepared_poster_description_lineage d ON d.parent=p.id
            JOIN prepared_poster_lineage parent ON parent.id=p.id AND parent.owner=d.owner
                AND parent.asset_id=d.asset_id AND parent.revision=d.revision
            JOIN media_assets source ON source.id=d.asset_id AND source.revision=d.revision AND source.source='apple_photos'
            JOIN retrieval_records r ON r.id=d.id AND r.asset_id=d.asset_id AND r.revision=d.revision
            LEFT JOIN context_nodes c ON c.node_id=r.id
            WHERE d.state='active' AND coalesce(c.active,1)=1
                AND r.space=? AND r.level='L0' AND r.provider='apple_photos' AND length(r.vector)=1536
                AND studio_description_payload(d.id,d.parent,d.input_sha256,d.qualification,
                    d.payload_digest,r.payload,parent.derivative_sha256)=1) """
        params.append(SPACE_JSON)
    else:cte+=", descriptions AS MATERIALIZED (SELECT asset_id FROM posters WHERE 0) "
    cte+=""", flags AS MATERIALIZED (
        SELECT e.*,
            EXISTS(SELECT 1 FROM posters p WHERE p.asset_id=e.id) AS poster,
            EXISTS(SELECT 1 FROM descriptions d WHERE d.asset_id=e.id) AS description,
            EXISTS(SELECT 1 FROM combined c WHERE c.asset_id=e.id AND c.kind IN ('L3 visual','L3 text','L1','L2')) AS sampled,
            EXISTS(SELECT 1 FROM combined c WHERE c.asset_id=e.id AND c.kind='L0') AS summary
        FROM eligible e
    ) """
    return cte,params

def current_video_coverages(db,agent,refs):
    """Bounded page of scoped current-revision facts, one materialization."""
    if not refs:return {}
    if len(refs)>256:raise ValueError('Coverage page exceeds bound')
    eligible,args=eligible_cohort(db,agent)
    eligible+=" AND (a.id,a.revision) IN (VALUES "+",".join("(?,?)" for _ in refs)+")"
    args.extend(v for ref in refs for v in ref)
    cte,params=evidence_cohort(db,agent,eligible,args)
    rows=db.execute(cte+"SELECT id,poster,description,sampled,summary FROM flags",params).fetchall()
    return {row[0]:dict(zip(('poster','description','sampled','summary'),map(bool,row[1:]))) for row in rows}

def current_video_coverage(db,agent,asset,revision):
    '''Read the same scoped current-revision facts used by the Studio.
    Absence of an eligible reference is not a missing-evidence claim.
    Activation and acquisition policy remain separate from evidence truth.
    '''
    eligible,args=eligible_cohort(db,agent,asset,revision)
    cte,params=evidence_cohort(db,agent,eligible,args)
    rows=db.execute(cte+"SELECT poster,description,sampled,summary FROM flags",params).fetchall()
    row=rows[0] if rows else None
    if row is None:return None
    return dict(zip(('poster','description','sampled','summary'),map(bool,row)))

def caption_timestamp_covered(db,agent,asset,revision,seconds):
    """A timestamp is covered only by a currently admitted frame caption."""
    return caption_timestamps_covered(db,agent,asset,revision,[seconds])[0]

def caption_timestamps_covered(db,agent,asset,revision,seconds):
    """Check one source's requested slots using one authorization snapshot."""
    if not seconds:return []
    if len(seconds)>24 or any(type(s) not in (int,float) or not math.isfinite(s) or s<0 for s in seconds):
        raise ValueError('Bounded finite caption timestamps required')
    eligible,args=eligible_cohort(db,agent,asset,revision)
    cte,params=evidence_cohort(db,agent,eligible,args)
    slots=','.join('('+str(i)+',?)' for i in range(len(seconds)))
    rows=db.execute(cte+", requested(position,seconds) AS (VALUES "+slots+") "+"""SELECT EXISTS(
        SELECT 1 FROM combined c JOIN retrieval_records r ON r.id=c.id
        WHERE c.kind='L3 text' AND json_type(r.payload,'$.start_seconds') IN ('integer','real')
        AND abs(json_extract(r.payload,'$.start_seconds')-t.seconds)<.001)
        FROM requested t ORDER BY position""",params+list(seconds)).fetchall()
    return [bool(r[0]) for r in rows]

COVERAGE_HISTORY_SCHEMA="""CREATE TABLE IF NOT EXISTS intelligence_coverage_history(
    owner TEXT NOT NULL,scope TEXT NOT NULL,bucket INTEGER NOT NULL,observed REAL NOT NULL,
    payload TEXT NOT NULL,PRIMARY KEY(owner,scope,bucket))"""

def coverage_scope(db):
    policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
    scope={'contract':'current-video-evidence-v1','include_screen_media':bool(policy.get('include_screen_media')),
           'asset_ids':sorted(set(policy.get('asset_ids',[])))}
    return hashlib.sha256(json.dumps(scope,sort_keys=True).encode()).hexdigest()

def coverage_counts(db,agent):
    eligible,args=eligible_cohort(db,agent)
    cte,params=evidence_cohort(db,agent,eligible,args)
    row=db.execute(cte+"""SELECT count(*),coalesce(sum(poster OR description OR sampled OR summary),0),
        coalesce(sum(poster),0),coalesce(sum(description),0),coalesce(sum(sampled),0),coalesce(sum(summary),0)
        FROM flags""",params).fetchone()
    return dict(zip(('eligible','withEvidence','poster','description','sampled','summary'),row))

def scoped_vector_count(db,agent):
    """Persisted active vector rows from current, policy-eligible owner videos."""
    eligible,args=eligible_cohort(db,agent)
    return db.execute("WITH eligible AS MATERIALIZED ("+eligible+""")
        SELECT count(*) FROM retrieval_records r
        JOIN eligible e ON e.id=r.asset_id AND e.revision=r.revision
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.provider='apple_photos' AND r.vector IS NOT NULL AND coalesce(c.active,1)=1""",
        args).fetchone()[0]

def coverage_history(db,agent,now,*,include_vector_only=False):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='intelligence_coverage_history'").fetchone():return []
    rows=db.execute("""SELECT observed,payload FROM intelligence_coverage_history
        WHERE owner=? AND scope=? AND observed>=? AND observed<=? ORDER BY observed DESC LIMIT 121""",
        (agent,coverage_scope(db),now-7200,now)).fetchall()
    points=[{'observedAt':at,**json.loads(raw)} for at,raw in reversed(rows)]
    if include_vector_only:return points
    return [point for point in points if all(k in point for k in ('eligible','withEvidence','poster','description','sampled','summary'))]

def overview(db, agent):
    try:from .vector_throughput import observed_vector_rate
    except ImportError:from vector_throughput import observed_vector_rate
    now=time.time()
    eligible,args=eligible_cohort(db,agent)
    cte,params=evidence_cohort(db,agent,eligible,args)
    # One statement shares the materialized cohorts across all aggregate
    # and sample queries; do not rebuild the full catalog on each subquery.
    rows=db.execute(cte+"""
        SELECT 'eligible',NULL,count(*) FROM eligible
        UNION ALL SELECT 'coverage',kind,count(DISTINCT asset_id) FROM combined WHERE kind IS NOT NULL GROUP BY kind
        UNION ALL SELECT 'partition',CASE WHEN sampled THEN 'sampled' WHEN summary THEN 'summary' WHEN description THEN 'posterDescription' WHEN poster THEN 'posterVisual' ELSE 'missing' END,count(*) FROM flags GROUP BY 2
        UNION ALL SELECT 'facet','poster',coalesce(sum(poster),0) FROM flags
        UNION ALL SELECT 'facet','description',coalesce(sum(description),0) FROM flags
        UNION ALL SELECT 'facet','sampled',coalesce(sum(sampled),0) FROM flags
        UNION ALL SELECT 'facet','summary',coalesce(sum(summary),0) FROM flags

        UNION ALL SELECT 'coverage','L3 union',count(DISTINCT asset_id) FROM combined WHERE kind IN ('L3 visual','L3 text')
        UNION ALL SELECT 'jobs',CASE WHEN state='sampling' AND coalesce(lease_until,0)<=? THEN 'expired_sampling' ELSE state END,count(*)
            FROM owned_jobs WHERE state IN ('queued','sampling','running') GROUP BY 2
        UNION ALL SELECT 'visual',id,NULL FROM (
            SELECT o.id FROM owned o JOIN retrieval_records r ON r.id=o.id
            WHERE o.kind='L3 visual' AND length(r.vector) BETWEEN 4 AND 16384 ORDER BY o.id LIMIT 256)
        UNION ALL SELECT 'caption',id,NULL FROM (SELECT id FROM prepared ORDER BY id LIMIT 256)
        UNION ALL SELECT 'posterStats',NULL,json_array(count(DISTINCT asset_id),count(*),
            coalesce(sum(created>? AND created<=?),0)) FROM posters
        UNION ALL SELECT 'posterSample',id,NULL FROM (SELECT id FROM posters ORDER BY id LIMIT 256)
        """,params+[now,now-3600,now]).fetchall()
    total=0;counts={};jobs={};visual_ids=[];caption_ids=[];poster_ids=[];partition={};facets={};poster_counts=None
    for category,key,value in rows:
        if category=='eligible':total=value
        elif category=='coverage':counts[key]=value
        elif category=='jobs':jobs[key]=value
        elif category=='partition':partition[key]=value
        elif category=='facet':facets[key]=value
        elif category=='visual':visual_ids.append(key)
        elif category=='caption':caption_ids.append(key)
        elif category=='posterStats':poster_counts=json.loads(value)
        elif category=='posterSample':poster_ids.append(key)
    def vectors(ids):
        if not ids:return []
        return db.execute("SELECT id,space,vector FROM retrieval_records WHERE id IN ("+",".join("?" for _ in ids)+") ORDER BY id",ids).fetchall()
    sample=vectors(visual_ids);caption_sample=vectors(caption_ids)
    poster=None
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_poster_lineage'").fetchone():
        poster={'present':poster_counts[0],'eligible':total,'vectors':poster_counts[1],
            'committedLastHour':poster_counts[2],'projection':project_sample(vectors(poster_ids),now,agent)}
    history=coverage_history(db,agent,now,include_vector_only=True)
    coverage_points=[point for point in history if all(k in point for k in ('eligible','withEvidence','poster','description','sampled','summary'))]
    return {'schemaVersion':1,'observedAt':now,'eligibleVideos':total,
        'coverage':[{'layer':key,'present':counts.get(key,0),'eligible':total} for key in ('L0','L1','L2','L3 visual','L3 text','L3 union')],
        'stages':[{'id':'queue','title':'Shared waiting queue (source or inference admission)','active':None,'queued':jobs.get('queued',0)},
                  {'id':'sampling','title':'Native source sampling (one lease at a time)','active':jobs.get('sampling',0),'queued':None},
                  {'id':'running','title':'Bridge analysis (reported running)','active':jobs.get('running',0),'queued':None},
                  {'id':'expired_sampling','title':'Expired source leases awaiting recovery','active':None,'queued':jobs.get('expired_sampling',0)}],
        'projection':project_sample(sample,now,agent),'captionProjection':project_sample(caption_sample,now,agent),
        'posterEvidence':poster,
        'unifiedCoverage':{'contract':'current-video-evidence-v1','eligible':total,
            'missing':partition.get('missing',0),'withEvidence':total-partition.get('missing',0),
            'tiers':[{'id':k,'count':partition.get(k,0)} for k in ('missing','posterVisual','posterDescription','summary','sampled')],
            'facets':[{'id':k,'count':facets.get(k,0)} for k in ('poster','description','summary','sampled')],
            'history':coverage_points},
        'vectorThroughput':observed_vector_rate(history,now)}

def project_sample(rows,now,agent):
    # Bounded deterministic sample, one exact stored space; no cross-space geometry.
    groups={}
    for identity,space_raw,blob in rows:
        try:
            space=json.loads(space_raw)
            dim=space.get('dimensions');model=space.get('model');revision=space.get('revision') or space.get('digest')
            if type(dim) is not int or not 3<=dim<=4096 or len(blob)!=4*dim:continue
            if not isinstance(model,str) or not model or not isinstance(revision,str) or not revision:continue
            values=array('f');values.frombytes(blob)
            if not all(math.isfinite(v) for v in values):continue
            signature=hashlib.sha256(json.dumps(space,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            group=groups.setdefault(signature,({'model':model,'revision':revision,'signature':signature,'dimensions':dim},[]))
            group[1].append((identity,values))
        except (ValueError,TypeError,AttributeError,OverflowError):
            continue
    if not groups:return None
    signature,(space,records)=max(groups.items(),key=lambda item:(len(item[1][1]),item[0]))
    rng=random.Random(int(signature[:16],16));axes=[]
    for _ in range(3):
        axis=[rng.gauss(0,1) for _ in range(space['dimensions'])]
        for previous in axes:
            dot=sum(x*y for x,y in zip(axis,previous))
            axis=[x-dot*y for x,y in zip(axis,previous)]
        norm=math.sqrt(sum(x*x for x in axis))
        if norm<=1e-12:return None
        axes.append([x/norm for x in axis])
    points=[]
    for identity,values in records:
        position=[sum(x*y for x,y in zip(axis,values)) for axis in axes]
        if not all(math.isfinite(x) and abs(x)<=1_000_000 for x in position):continue
        opaque=hashlib.sha256((agent+':'+identity).encode()).hexdigest()
        points.append({'id':opaque,'position':position,'theme':None})
    if not points:return None
    return {'projectionID':'gaussian-v1:'+signature,'space':space,'method':'Seeded orthonormal Gaussian projection; bounded record-ID sample, not corpus population',
            'observedAt':now,'population':len(records),'points':points}
