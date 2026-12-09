"""Review-bound, transactionally published prepared-frame caption observations.

This is an internal publication primitive, not a public endpoint or automatic
approval mechanism. It never treats model agreement as human confirmation.
"""
import base64
import hashlib
import json
import math
import re
import sqlite3
import time
from dataclasses import dataclass

ACTIVATION_KEY='prepared_caption_inference_v1'
VERSION="prepared-independent-frame-v1"
PRODUCER="mlx-community/Qwen3.5-2B-MLX-4bit:93760be4f1f69842a46bc13dbdc0f19e291392a3"
PROMPT="Describe only visible subjects, objects, setting, colors and composition in one concise sentence. Do not infer identity, location, continuous motion or unseen events. No JSON."
PROMPT_DIGEST=hashlib.sha256(PROMPT.encode()).hexdigest()
SPACE={"digest":"1b226e2802dbb772b5fc32a58f103ca1804ef7501331012de126ab22f67475ef","dimensions":384,"modality":"text","model":"all-minilm:22m","normalization":"l2","version":1}
SCHEMA="""CREATE TABLE IF NOT EXISTS prepared_caption_lineage(
id TEXT PRIMARY KEY, owner TEXT NOT NULL, asset_id TEXT NOT NULL,
revision TEXT NOT NULL, local_id TEXT NOT NULL, seconds REAL NOT NULL,
derivative_sha256 TEXT NOT NULL, review_digest TEXT NOT NULL,
state TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS prepared_caption_admission_receipts(id TEXT PRIMARY KEY,mode TEXT NOT NULL,qualification_digest TEXT,created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS prepared_caption_owner ON prepared_caption_lineage(owner,state);
CREATE INDEX IF NOT EXISTS prepared_caption_asset ON prepared_caption_lineage(asset_id,revision,state);"""

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)

def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()

@dataclass(frozen=True)
class Candidate:
    id:str
    owner:str
    asset:str
    revision:str
    seconds:float
    derivative_sha256:str
    producer:str
    prompt_digest:str
    caption:str

    @classmethod
    def parse(cls,row):
        if set(row)!=set(cls.__dataclass_fields__):raise ValueError("Unexpected candidate fields")
        c=cls(**row)
        if not all(isinstance(x,str) and 0<len(x)<=200 for x in (c.id,c.owner,c.asset,c.revision,c.derivative_sha256,c.producer,c.prompt_digest)):
            raise ValueError("Invalid source or model identity")
        if any(not re.fullmatch(r"[0-9a-f]{64}",x) for x in (c.id,c.asset,c.derivative_sha256,c.prompt_digest)):raise ValueError("Invalid digest")
        if c.producer!=PRODUCER or c.prompt_digest!=PROMPT_DIGEST:raise ValueError("Unqualified producer or prompt")
        if type(c.seconds) not in (int,float) or not math.isfinite(c.seconds) or c.seconds<0:raise ValueError("Invalid timestamp")
        if not isinstance(c.caption,str) or c.caption.strip()!=c.caption or not 5<=len(c.caption.split())<=60 or len(c.caption)>400 or any(ord(ch)<32 for ch in c.caption) or c.caption.startswith(('{','[','```')):
            raise ValueError("Invalid caption")
        expected=hashlib.sha256(json.dumps([VERSION,c.owner,c.asset,c.revision,c.seconds,c.derivative_sha256,c.producer,c.prompt_digest],separators=(',',':'),allow_nan=False).encode()).hexdigest()
        if c.id!=expected:raise ValueError("Candidate identity changed")
        return c

    @property
    def review_digest(self):
        return digest({"candidate":self.__dict__,"space":SPACE,"review_contract":"prepared-caption-review-v1"})

    @property
    def record_id(self):return self.id+":prepared-caption-v1"

    def observation(self):
        # Publication still validates the same Observation contract; the read-only
        # lineage inspector can reuse identity constants without loading Pydantic.
        try:
            from .media_intelligence import Observation
        except ImportError:
            from media_intelligence import Observation
        return Observation(asset_id=self.asset,content_revision=self.revision,analysis_key=self.id,
            representation="thumbnail",representation_revision="prepared-sha256:"+self.derivative_sha256,
            level="L3",start_seconds=self.seconds,end_seconds=self.seconds,
            predicate="visible_frame_description",value=self.caption,epistemic_state="inferred",
            evidence_ids=["sha256:"+self.derivative_sha256],coverage="sampled_frames",
            confidence=None,confidence_basis="unmeasured",producer=self.producer).model_dump()

def source(db,c):
    row=db.execute("""SELECT n.local_id,n.payload FROM native_assets n
        JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        WHERE a.id=? AND a.source='apple_photos' AND n.agent_id=?
        AND json_extract(n.payload,'$.revision')=?
        AND json_extract(n.payload,'$.media_type')='video'
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id
            AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)""",
        (c.revision,c.asset,c.owner,c.revision)).fetchone()
    if not row:return None
    local,payload=row
    p=json.loads(payload)
    if p.get("local_identifier")!=local:return None
    duration=p.get("duration")
    if type(duration) not in (int,float) or not math.isfinite(duration) or not 0<=c.seconds<=duration:return None
    policy=json.loads(db.execute("SELECT payload FROM indexing_policy WHERE id=1").fetchone()[0])
    if not (policy.get("enabled") and policy.get("semantic_enrichment") and policy.get("prepared_media")):return None
    if policy.get("asset_ids") and c.asset not in policy["asset_ids"]:return None
    if not policy.get("include_screen_media") and p.get("capture_kind") in ("screenshot","screen_recording"):return None
    if db.execute("""SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
        UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND kind='understanding' AND state='stopped'""",
        (c.asset,c.revision,c.asset,c.revision)).fetchone():return None
    return local

def matches_prepared(native,c):
    # Only check the exact owner-bound immutable derivative; the caller
    # separately checks authoritative source identity in the main transaction.
    if not native.prepared.budget:return False
    with native.prepared.db() as db:
        row=db.execute("""SELECT data FROM prepared WHERE owner=? AND asset=? AND revision=?
            AND kind='frames' AND state='ready' AND bytes>0""",(c.owner,c.asset,c.revision)).fetchone()
        if not row or not row[0]:return False
        frames=json.loads(row[0])
        matched=[f for f in frames if f.get("seconds")==c.seconds]
        if len(matched)!=1:return False
        return hashlib.sha256(base64.b64decode(matched[0]["jpeg"],validate=True)).hexdigest()==c.derivative_sha256

def active_lineage(db,identity):
    # This predicate is safe on an older database during the overlay upgrade.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_caption_lineage'").fetchone():return False
    return bool(db.execute("""SELECT 1 FROM prepared_caption_lineage p
        JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision
        JOIN media_agents g ON g.id=p.owner AND g.revoked=0
        JOIN native_assets n ON n.asset_id=p.asset_id AND n.agent_id=p.owner
        AND n.local_id=p.local_id AND json_extract(n.payload,'$.revision')=p.revision
        WHERE p.id=? AND p.state='active'
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)""",(identity,)).fetchone())

def invalidate_owner(db,retrieval,owner):
    try:
        from .prepared_caption_summary import invalidate
    except ImportError:
        from prepared_caption_summary import invalidate
    invalidate(db,retrieval,owner=owner)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_caption_lineage'").fetchone():return
    rows=db.execute("SELECT id FROM prepared_caption_lineage WHERE owner=? AND state='active'",(owner,)).fetchall()
    for identity, in rows:
        retrieval._deactivate(db,identity)
        db.execute("UPDATE prepared_caption_lineage SET state='source_changed' WHERE id=?",(identity,))

def supersede_inferred_frame(db,retrieval,asset,revision,observation):
    """A later deep L3 vector supersedes lightweight model evidence at that time."""
    if observation.get('predicate')!='visible_frame_description' or observation.get('level')!='L3':return
    if observation.get('producer')==PRODUCER:return
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_caption_admission_receipts'").fetchone():return
    rows=db.execute("""SELECT p.id FROM prepared_caption_lineage p
        JOIN prepared_caption_admission_receipts a ON a.id=p.id AND a.mode='model_inferred'
        WHERE p.asset_id=? AND p.revision=? AND p.state='active' AND abs(p.seconds-?)<.001""",
        (asset,revision,observation['start_seconds'])).fetchall()
    try:
        from .prepared_caption_summary import invalidate
    except ImportError:
        from prepared_caption_summary import invalidate
    for identity, in rows:
        invalidate(db,retrieval,parent=identity)
        retrieval._deactivate(db,identity)
        db.execute("UPDATE prepared_caption_lineage SET state='superseded' WHERE id=?",(identity,))

def publish_reviewed(native,rows,approved_digests,*,confirmed=False):
    """Internal call only. Exact reviewed digests, never a model-score auto-grant.

    Re-embed the approved caption strings with the canonical local text encoder.
    Hold no main DB write transaction during inference. Each publication group
    is atomic; authorization and evidence are rechecked before canonical writes.
    """
    if confirmed is not True:raise ValueError("Explicit review admission required")
    if not isinstance(rows,list) or not 1<=len(rows)<=72:raise ValueError("Bounded candidate batch required")
    candidates=[Candidate.parse(row) for row in rows]
    if len({c.id for c in candidates})!=len(candidates):raise ValueError("Duplicate candidate identity")
    if not isinstance(approved_digests,list) or len(approved_digests)!=len(candidates) or set(approved_digests)!={c.review_digest for c in candidates}:raise ValueError("Review digest mismatch")
    return _publish(native,candidates,'reviewed',None)

def active_qualification(db):
    row=db.execute('SELECT value FROM retrieval_metadata WHERE key=?',(ACTIVATION_KEY,)).fetchone()
    return row[0] if row else None

def qualification_digest(report):
    if not isinstance(report,dict) or set(report)!={'checkpoint','sample_count','valid','matched_top1','mean_paired_cosine','mean_shuffled_cosine'}:
        raise ValueError('Caption qualification contract changed')
    if (report['checkpoint']!=PRODUCER.rsplit(':',1)[1] or type(report['sample_count']) is not int
        or report['sample_count']<24 or report['valid']!=report['sample_count']
        or type(report['matched_top1']) is not int or not .9<=report['matched_top1']/report['sample_count']<=1
        or any(type(report[k]) not in (int,float) or not math.isfinite(report[k]) or not -1<=report[k]<=1 for k in ('mean_paired_cosine','mean_shuffled_cosine'))
        or report['mean_paired_cosine']-report['mean_shuffled_cosine']<.3):
        raise ValueError('Caption model qualification insufficient')
    return digest(report)

def publish_inferred(native,candidates,response):
    """Only the internal worker calls this after authenticated host inference.

    The existing semantic indexing policy authorizes inferred observations,
    not human confirmation. This path requires a separately commissioned
    feature flag and verifies the host's qualified producer and evidence order.
    """
    import os
    if os.getenv('MEDIA_PREPARED_CAPTION_INFERENCE','0')!='1':raise ValueError('Prepared caption inference disabled')
    q=qualification_digest(response.get('qualification'))
    with native.r.db() as db:
        if active_qualification(db)!=q:raise ValueError('Prepared caption activation absent or changed')
    if response.get('qualification_digest')!=q or response.get('contract')!='independent-frame-caption-v1' or response.get('producer')!=PRODUCER or response.get('prompt_digest')!=PROMPT_DIGEST:
        raise ValueError('Caption service identity changed')
    if not isinstance(candidates,list) or not 1<=len(candidates)<=24:raise ValueError('Bounded inference cohort required')
    if response.get('frame_sha256')!=[x['derivative_sha256'] for x in candidates] or not isinstance(response.get('captions'),list) or len(response['captions'])!=len(candidates):
        raise ValueError('Caption evidence order changed')
    parsed=[]
    for x,caption in zip(candidates,response['captions']):
        if caption is None:continue
        parsed.append(Candidate.parse({**x,'caption':caption}))
    if len({x.id for x in parsed})!=len(parsed):raise ValueError('Duplicate inference identity')
    if not parsed:return {'published':0,'already_present':0,'space':SPACE}
    return _publish(native,parsed,'model_inferred',q)

def _publish(native,candidates,mode,qualification):
    with native.r.db() as db:
        for c in candidates:
            if not source(db,c):raise ValueError("Source authorization or policy changed")
            if not matches_prepared(native,c):raise ValueError("Prepared evidence changed")
    model,model_digest=native.embedding_space()
    if model!=SPACE["model"] or model_digest.removeprefix('sha256:')!=SPACE["digest"]:raise ValueError("Canonical text model changed")
    text=list(dict.fromkeys(c.caption for c in candidates))
    response=native.r.ollama('/api/embed',{'model':model,'input':text,'truncate':False,'keep_alive':-1})
    vectors=[native.normalized(v) for v in response['embeddings']]
    if len(vectors)!=len(text) or any(len(v)!=SPACE["dimensions"] for v in vectors):raise ValueError("Canonical text dimension mismatch")
    by_text=dict(zip(text,vectors));space=json.dumps(SPACE,sort_keys=True)
    if native.embedding_space()!=(model,model_digest):raise ValueError("Canonical text model changed during embedding")
    published=0;existing=0
    if mode=='model_inferred' and native.maintenance:raise ValueError('Index maintenance started')
    with native.r.db() as db:
        db.executescript(SCHEMA)
        db.execute('BEGIN IMMEDIATE')
        if mode=='model_inferred' and active_qualification(db)!=qualification:raise ValueError('Prepared caption activation absent or changed')
        for c in candidates:
            if mode=='model_inferred' and native.maintenance:raise ValueError('Index maintenance started')
            local=source(db,c)
            if not local:raise ValueError("Source authorization or policy changed")
            if not matches_prepared(native,c):raise ValueError("Prepared evidence changed")
            prior=db.execute("SELECT review_digest,state FROM prepared_caption_lineage WHERE id=?",(c.record_id,)).fetchone()
            if prior:
                if tuple(prior)!=(c.review_digest,'active'):raise ValueError("Existing lineage changed")
                row=db.execute("SELECT vector FROM retrieval_records WHERE id=? AND revision=? AND space=?",(c.record_id,c.revision,space)).fetchone()
                if not row or row[0] is None:raise ValueError("Existing record incomplete")
                existing+=1;continue
            if db.execute("SELECT 1 FROM context_nodes WHERE node_id=? AND active=0",(c.record_id,)).fetchone():raise ValueError("Record deactivated")
            # Existing deeper evidence at this exact timestamp takes precedence.
            if db.execute("""SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes x ON x.node_id=r.id
                WHERE r.asset_id=? AND r.revision=? AND r.vector IS NOT NULL AND coalesce(x.active,1)=1
                AND json_extract(r.payload,'$.predicate')='visible_frame_description'
                AND abs(json_extract(r.payload,'$.start_seconds')-?)<.001""",(c.asset,c.revision,c.seconds)).fetchone():raise ValueError("Frame already covered")
            observation=c.observation()
            payload=canonical(observation)
            oid=hashlib.sha256(payload.encode()).hexdigest()
            db.execute("INSERT OR IGNORE INTO semantic_observations VALUES(?,?,?,?,?,?)",
                (oid,c.asset,c.id,c.seconds,c.seconds,payload))
            db.execute("INSERT INTO prepared_caption_lineage VALUES(?,?,?,?,?,?,?,?,?,?)",
                (c.record_id,c.owner,c.asset,c.revision,local,c.seconds,c.derivative_sha256,c.review_digest,'active',time.time()))
            db.execute('INSERT INTO prepared_caption_admission_receipts VALUES(?,?,?,?)',(c.record_id,mode,qualification,time.time()))
            native.retrieval._write(db,c.record_id,c.asset,c.revision,space,'L3','apple_photos',observation,by_text[c.caption])
            published+=1
    native.retrieval.reconcile()
    return {"published":published,"already_present":existing,"space":SPACE}
