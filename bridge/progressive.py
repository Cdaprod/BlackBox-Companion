"""Durable, opt-in global video indexing. Discovery never implicitly starts vision."""
import asyncio
import json
import hashlib
import logging
import math
import os
import random
import sqlite3
import time
from typing import Literal
try:
    from .native_reference import acquisition_retry_at
    from .temporal_depth import TemporalDepth
    from .prepared_caption_worker import PreparedCaptionWorker
    from .prepared_poster_worker import PreparedPosterWorker
    from .prepared_poster_description import PreparedPosterDescriptionWorker
    from . import recovery_graph
    from .native_intelligence_inspection import InspectionBudgetExceeded
except ImportError:
    from native_reference import acquisition_retry_at
    from temporal_depth import TemporalDepth
    from prepared_caption_worker import PreparedCaptionWorker
    from prepared_poster_worker import PreparedPosterWorker
    from prepared_poster_description import PreparedPosterDescriptionWorker
    import recovery_graph
    from native_intelligence_inspection import InspectionBudgetExceeded
from fastapi import HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field

try:
    from .metadata_proposals import description_rows, reconcile_descriptions, decoded, sampled_context, understanding_gaps, HYDRATION_POLICY
except ImportError:
    from metadata_proposals import description_rows, reconcile_descriptions, decoded, sampled_context, understanding_gaps, HYDRATION_POLICY

class IndexingPolicy(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:bool=False
    include_screen_media:bool=False
    include_images:bool=False # Still images are opt-in for automatic perception.
    semantic_enrichment:bool=False
    concept_tags:bool=True
    temporal_depth:bool=False
    prepared_media:bool=False
    enrichment_interval_seconds:int=Field(default=60,ge=0,le=3600)
    mode:Literal['perception','understanding']='perception'
    # Explicit selection may opt into still images; otherwise videos are the default.
    asset_ids:list[str]=Field(default_factory=list,max_length=1000)

class RetryIndexing(BaseModel):
    asset_ids:list[str]=Field(min_length=1,max_length=1000)

class ProgressiveIndexing:
    def __init__(self,native):
        self.n=native;self.r=native.r;self.checked_at=0.;self.configuration_error=None;self.lifecycle_checked_at=0.
        self._semantic_hint_scope=None;self._semantic_hint_cursor=('','');self._semantic_live_cursor=('','')
        self.frontier_metrics={'attempted':0,'empty':0}
        self._local_preference_turn=0
        self._semantic_acquisition_turn=0
        self._frontier_coverage_cursor=('','')
        self.coverage_metrics={'state':'not_started'}
        self.summary_backfill_metrics={'runs':0,'published':0,'errors':0,'failure_streak':0,'last':None}
        self._summary_backfill_after=0.
        self.recovery_metrics={'state':'not_started','last':None}
        self.prepared_captions=PreparedCaptionWorker(native)
        self.prepared_posters=PreparedPosterWorker(native)
        self.prepared_poster_descriptions=PreparedPosterDescriptionWorker(native)
        with self.r.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS indexing_policy(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT);
CREATE TABLE IF NOT EXISTS indexing_progress(asset_id TEXT,revision TEXT,state TEXT,attempts INTEGER,next_attempt REAL,job_key TEXT,error TEXT,updated REAL,PRIMARY KEY(asset_id,revision));
CREATE INDEX IF NOT EXISTS indexing_pending ON indexing_progress(state,next_attempt);''')
            db.executescript('''CREATE TABLE IF NOT EXISTS semantic_enrichment(asset_id TEXT,revision TEXT,state TEXT,attempts INTEGER DEFAULT 0,job_key TEXT,next_attempt REAL DEFAULT 0,PRIMARY KEY(asset_id,revision));
CREATE TABLE IF NOT EXISTS enrichment_admission(id INTEGER PRIMARY KEY CHECK(id=1),updated REAL);''')
            db.execute('CREATE TABLE IF NOT EXISTS indexing_configuration(id INTEGER PRIMARY KEY CHECK(id=1),signature TEXT)')
            db.execute('INSERT OR IGNORE INTO indexing_policy VALUES(1,?)',(IndexingPolicy().model_dump_json(),))
            db.executescript(recovery_graph.SCHEMA)

        self.depth=TemporalDepth(native)
        with self.r.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS semantic_frame_repairs(asset_id TEXT,revision TEXT,origin_key TEXT,state TEXT,attempts INTEGER,job_key TEXT,next_attempt REAL,PRIMARY KEY(asset_id,revision,origin_key))')
            db.execute("UPDATE semantic_frame_repairs SET state='retry_pending' WHERE state='starting'")
            db.executescript("""CREATE TABLE IF NOT EXISTS intelligence_manifest(asset_id TEXT,revision TEXT,scope TEXT,checked REAL,payload TEXT,PRIMARY KEY(asset_id,revision));
                CREATE TABLE IF NOT EXISTS manifest_cursor(id INTEGER PRIMARY KEY CHECK(id=1),scope TEXT,cursor TEXT,cycles INTEGER);
                INSERT OR IGNORE INTO manifest_cursor VALUES(1,'','',0);
                CREATE TABLE IF NOT EXISTS lane_admission(lane TEXT PRIMARY KEY,turn INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS video_sequence_jobs(asset_id TEXT,revision TEXT,state TEXT,attempts INTEGER,job_key TEXT,next_attempt REAL,PRIMARY KEY(asset_id,revision));
                CREATE TABLE IF NOT EXISTS manifest_repairs(asset_id TEXT,revision TEXT,kind TEXT,origin_key TEXT,state TEXT,attempts INTEGER,job_key TEXT,next_attempt REAL,PRIMARY KEY(asset_id,revision,kind,origin_key));
                CREATE TABLE IF NOT EXISTS motion_probe_jobs(asset_id TEXT,revision TEXT,state TEXT,attempts INTEGER,job_key TEXT,next_attempt REAL,PRIMARY KEY(asset_id,revision));""")

    async def motion_step(self,policy):
        """Independent bounded three-frame motion probes; no continuous-action claims."""
        with self.r.db() as db:
            db.execute("UPDATE motion_probe_jobs SET state='retry_pending' WHERE state='starting' AND next_attempt<=?",(time.time(),))
            for asset,rev,attempt,key,state,raw in db.execute("""SELECT p.asset_id,p.revision,p.attempts,p.job_key,m.state,m.result
                FROM motion_probe_jobs p JOIN media_analysis m ON m.key=p.job_key WHERE p.state='queued'""").fetchall():
                if key in self.n.active_batches:continue
                if state=='completed':
                    state='measured' if decoded(raw).get('measured_pairs',0)>0 else 'insufficient_evidence'
                elif state in ('error','interrupted','cancelled'):
                    state='stopped' if state=='cancelled' else 'failed' if attempt>=3 else 'retry_pending'
                else:continue
                db.execute('UPDATE motion_probe_jobs SET state=?,next_attempt=? WHERE asset_id=? AND revision=?',(state,time.time()+120,asset,rev))
            query,args=self.depth.eligible(policy)
            row=db.execute("""SELECT e.id,e.revision,e.duration FROM ("""+query+""") e LEFT JOIN motion_probe_jobs p ON p.asset_id=e.id AND p.revision=e.revision
                WHERE e.duration>=0.3 AND (p.asset_id IS NULL OR (p.state='retry_pending' AND p.attempts<3 AND p.next_attempt<=?))
                ORDER BY e.id LIMIT 1""",args+[time.time()]).fetchone()
            if not row:return False
            asset,rev,duration=row
            db.execute("""INSERT INTO motion_probe_jobs VALUES(?,?,'starting',1,NULL,?)
                ON CONFLICT(asset_id,revision) DO UPDATE SET state='starting',attempts=attempts+1,next_attempt=excluded.next_attempt""",(asset,rev,time.time()+180))
        width=min(.9,duration);start=(duration-width)/2;end=start+width
        try:
            job=await self.n.analyze(asset,purpose='quality',quality_start=start,quality_end=end,motion_probe=True)
            with self.r.db() as db:db.execute("UPDATE motion_probe_jobs SET state='queued',job_key=? WHERE asset_id=? AND revision=?",(job['key'],asset,rev))
        except Exception:
            with self.r.db() as db:db.execute("UPDATE motion_probe_jobs SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'retry_pending' END,next_attempt=? WHERE asset_id=? AND revision=?",(time.time()+120,asset,rev))
        return True

    async def video_sequence_step(self,policy):
        if os.getenv('MEDIA_VIDEO_SEQUENCES','0')!='1' or not self.n.perception.video_capable:return False
        with self.r.db() as db:
            db.execute("UPDATE video_sequence_jobs SET state='retry_pending' WHERE state='starting' AND next_attempt<=?",(time.time(),))
            for asset,rev,attempt,key,state in db.execute("""SELECT p.asset_id,p.revision,p.attempts,p.job_key,m.state
                FROM video_sequence_jobs p JOIN media_analysis m ON m.key=p.job_key WHERE p.state='queued'""").fetchall():
                if key in self.n.active_batches:continue
                if state=='completed':
                    found=db.execute("""SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                        WHERE r.id=? AND r.asset_id=? AND r.revision=? AND r.vector IS NOT NULL AND coalesce(c.active,1)=1""",(key+':sequence',asset,rev)).fetchone()
                    state='completed' if found else 'review_required'
                elif state in ('error','interrupted','cancelled'):
                    state='stopped' if state=='cancelled' else 'failed' if attempt>=2 else 'retry_pending'
                else:continue
                db.execute('UPDATE video_sequence_jobs SET state=?,next_attempt=? WHERE asset_id=? AND revision=?',(state,time.time()+120,asset,rev))
            query,args=self.depth.eligible(policy)
            row=db.execute("""SELECT e.id,e.revision,e.duration FROM ("""+query+""") e LEFT JOIN video_sequence_jobs p ON p.asset_id=e.id AND p.revision=e.revision
                WHERE e.duration>=.3 AND (p.asset_id IS NULL OR (p.state='retry_pending' AND p.attempts<2 AND p.next_attempt<=?))
                ORDER BY e.id LIMIT 1""",args+[time.time()]).fetchone()
            if not row:return False
            asset,rev,duration=row
            db.execute("""INSERT INTO video_sequence_jobs VALUES(?,?,'starting',1,NULL,?)
                ON CONFLICT(asset_id,revision) DO UPDATE SET state='starting',attempts=attempts+1,next_attempt=excluded.next_attempt""",(asset,rev,time.time()+180))
        end=duration/math.ceil(duration/20)
        try:
            job=await self.n.analyze(asset,purpose='perception',depth_window=(0,end),video_sequence=True)
            with self.r.db() as db:db.execute("UPDATE video_sequence_jobs SET state='queued',job_key=? WHERE asset_id=? AND revision=?",(job['key'],asset,rev))
        except Exception:
            with self.r.db() as db:db.execute("UPDATE video_sequence_jobs SET state=CASE WHEN attempts>=2 THEN 'failed' ELSE 'retry_pending' END,next_attempt=? WHERE asset_id=? AND revision=?",(time.time()+120,asset,rev))
        return True

    def manifest_page(self,policy,asset_id=None,limit=64):
        """Reconcile evidence, not receipts. Scope and revision are explicit."""
        scope=self.lifecycle_scope(policy.model_dump())
        query,args=self.depth.eligible(policy,online=False)
        with self.r.db() as db:
            saved=db.execute('SELECT scope,cursor,cycles FROM manifest_cursor WHERE id=1').fetchone()
            cursor,cycles=(saved[1],saved[2]) if saved[0]==scope else ('',0)
            if asset_id is not None:
                rows=db.execute("SELECT e.id,e.revision,e.duration FROM ("+query+") e WHERE e.id=?",args+[asset_id]).fetchall()
            else:
                rows=db.execute("SELECT e.id,e.revision,e.duration FROM ("+query+") e WHERE e.id>? ORDER BY e.id LIMIT ?",args+[cursor,limit]).fetchall()
            if not rows:
                if asset_id is None:
                    db.execute('PRAGMA busy_timeout=10000')
                    db.execute("UPDATE manifest_cursor SET scope=?,cursor='',cycles=? WHERE id=1 AND scope=? AND cursor=?",(scope,cycles+1,saved[0],saved[1]))
                return []
            ids=[r[0] for r in rows]
            marks=','.join('?' for _ in ids)
            counts={}
            for a,r,kind,total,synced in db.execute("""SELECT r.asset_id,r.revision,CASE
                WHEN r.level='L0' AND json_extract(r.payload,'$.predicate')='sampled_video_description' THEN 'L0'
                WHEN r.level='L1' AND json_extract(r.payload,'$.predicate')='sampled_interval_description' THEN 'L1'
                WHEN r.level='L1' AND json_extract(r.payload,'$.predicate')='sampled_video_sequence_embedding' THEN 'video_sequence'
                WHEN r.level='L2' AND json_extract(r.payload,'$.predicate')='sampled_visual_change' THEN 'L2'
                WHEN r.level='L3' AND r.id LIKE '%:visual:%' THEN 'L3_visual'
                WHEN r.level='L3' AND json_extract(r.payload,'$.predicate')='visible_frame_description' THEN 'L3_text'
                ELSE 'other' END,count(*),sum(CASE WHEN r.synced=1 THEN 1 ELSE 0 END)
                FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision
                LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.vector IS NOT NULL AND coalesce(c.active,1)=1
                AND r.asset_id IN ("""+marks+") GROUP BY 1,2,3",ids):
                counts.setdefault((a,r),{})[kind]={'vectors':total,'synced':synced}
            jobs={}
            for a,r,kind,state,n in db.execute("SELECT asset_id,revision,kind,state,count(*) FROM temporal_depth_jobs WHERE asset_id IN ("+marks+") GROUP BY 1,2,3,4",ids):
                jobs.setdefault((a,r,kind),{})[state]=n
            progress={}
            for table,kind in [('indexing_progress','visual'),('semantic_enrichment','semantic')]:
                for a,r,state in db.execute("SELECT asset_id,revision,state FROM "+table+" WHERE asset_id IN ("+marks+")",ids):
                    progress.setdefault((a,r),{})[kind]=state
            motion={(a,r):state for a,r,state in db.execute("SELECT asset_id,revision,state FROM motion_probe_jobs WHERE asset_id IN ("+marks+")",ids)}
            sequences={(a,r):state for a,r,state in db.execute("SELECT asset_id,revision,state FROM video_sequence_jobs WHERE asset_id IN ("+marks+")",ids)}
            # This manifest exposes authoritative own-agent coverage alongside
            # historical lane diagnostics, not an inferred sum of vectors.
            try:
                from .native_intelligence_inspection import current_video_coverages
            except ImportError:
                from native_intelligence_inspection import current_video_coverages
            coverage_by_asset={};grouped={}
            for a,r,owner in db.execute("SELECT DISTINCT a.id,a.revision,n.agent_id FROM media_assets a JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE a.id IN ("+marks+")",ids).fetchall():
                grouped.setdefault(owner,[]).append((a,r))
            for owner,refs in grouped.items():
                facts=current_video_coverages(db,owner,refs)
                for a,r in refs:
                    if a in facts:coverage_by_asset.setdefault((a,r),[]).append(facts[a])
            metadata={}
            for a,r,w,h in db.execute("""SELECT a.id,a.revision,max(CAST(json_extract(n.payload,'$.width') AS INTEGER)),max(CAST(json_extract(n.payload,'$.height') AS INTEGER))
                FROM media_assets a JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE a.id IN ("""+marks+") GROUP BY 1,2",ids):
                metadata[(a,r)]=(w,h)
            audio=set()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcripts'").fetchone():
                audio={(a,r) for a,r in db.execute("SELECT asset_id,revision FROM transcripts WHERE state='completed' AND asset_id IN ("+marks+")",ids)}
        prepared=self.n.prepared.states_for([{'asset_id':a,'revision':r,'source':'apple_photos','media_type':'video'} for a,r,_ in rows])
        result=[]
        for asset,rev,duration in rows:
            key=(asset,rev);available=counts.get(key,{})
            fields={}
            for layer in ('L0','L1','L2','L3_visual','L3_text'):
                evidence=available.get(layer,{'vectors':0,'synced':0})
                fields[layer]={**evidence,'state':'available' if evidence['vectors'] else 'missing_or_unobserved' if layer=='L2' else 'missing'}
            windows=math.ceil(duration/20)
            temporal={}
            for kind in ('perception','understanding'):
                states=jobs.get((asset,rev,kind),{})
                temporal[kind]={'expected':windows,'completed':states.get('completed',0),'states':states,
                    'unregistered':max(0,windows-sum(states.values()))}
            w,h=metadata.get(key,(0,0))
            result.append({'asset_id':asset,'revision':rev,'scope':scope,'checked_at':time.time(),'layers':fields,
                'evidence_coverage':{'contract':'current-video-evidence-v1','facets':{k:any(f[k] for f in coverage_by_asset.get(key,[])) for k in ('poster','description','sampled','summary')},'scoped_references':len(coverage_by_asset.get(key,[]))},
                'temporal':temporal,'technical':{'resolution':'available' if w and h else 'missing','width':w,'height':h,'duration_seconds':duration,
                    'stream_codec':'not_observed','audio_track':'not_observed'},
                'presentation':prepared.get(asset,{'poster':'disabled','frames':'disabled'}),
                'jobs':progress.get(key,{}),'audio_transcript':'available' if key in audio else 'separate_authorization_required',
                'video_sequence':{**available.get('video_sequence',{'vectors':0,'synced':0}),'state':sequences.get(key,'pending' if self.n.perception.video_capable else 'encoder_not_commissioned')},
                'sampled_motion_probe':motion.get(key,'pending'),'continuous_motion':'not_verified','rights':'operator_review_required'})
        written=[]
        with self.r.db() as db:
            db.execute('PRAGMA busy_timeout=10000')
            db.execute('BEGIN IMMEDIATE')
            for item in result:
                changed=db.execute("""INSERT INTO intelligence_manifest SELECT ?,?,?,?,?
                    WHERE EXISTS(SELECT 1 FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
                    JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE a.id=? AND a.revision=? AND json_extract(n.payload,'$.revision')=a.revision)
                    ON CONFLICT(asset_id,revision) DO UPDATE SET scope=excluded.scope,checked=excluded.checked,payload=excluded.payload""",
                    (item['asset_id'],item['revision'],scope,item['checked_at'],json.dumps(item),item['asset_id'],item['revision'])).rowcount
                if changed:
                    written.append(item)
                    if asset_id is None and policy.mode=='perception':
                        # A completed baseline with no direct vectors is a repairable contradiction.
                        # Never replace a valid vector, reset retries or reopen operator stops.
                        if item['layers']['L3_visual']['vectors']==0 and item['jobs'].get('visual')=='indexed':
                            prior=db.execute("SELECT job_key FROM indexing_progress WHERE asset_id=? AND revision=? AND state='indexed'",(item['asset_id'],item['revision'])).fetchone()
                            if prior and prior[0]:
                                db.execute("INSERT OR IGNORE INTO manifest_repairs VALUES(?,?, 'visual',?, 'pending',0,NULL,0)",(item['asset_id'],item['revision'],prior[0]))
            if asset_id is None:db.execute('UPDATE manifest_cursor SET scope=?,cursor=?,cycles=? WHERE id=1 AND scope=? AND cursor=?',(scope,rows[-1][0],cycles,saved[0],saved[1]))
        return written

    def configure(self,body):
        # Every scope remains private unless separately shared. This setting confers no rights.
        for asset in body.asset_ids:self.r.get(asset)
        with self.r.db() as db:
            if 'prepared_media' not in body.model_fields_set:
                old=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
                body=body.model_copy(update={'prepared_media':bool(old.get('prepared_media'))})
            db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(body.model_dump_json(),))
        self.checked_at=0 # Policy changes must validate the new space before admitting work.
        self.lifecycle_checked_at=0
        return self.status()

    @staticmethod
    def lifecycle_scope(policy):
        fields={k:policy[k] for k in ('mode','include_screen_media','include_images','semantic_enrichment','concept_tags','temporal_depth','prepared_media','asset_ids')}
        fields['asset_ids']=sorted(set(fields['asset_ids']))
        fields['hydration_policy']=HYDRATION_POLICY
        return hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()

    def lifecycle(self,db,policy,eligible_ids,args):
        # Completion is scoped to current authorized revisions; do not conflate a
        # missing observation with an exhausted retry or an operator review.
        sql="""WITH eligible AS ("""+eligible_ids+"""), coverage AS (
            SELECT a.id,p.state AS visual,s.state AS semantic,CASE WHEN s.next_attempt<0 THEN -1 ELSE 0 END AS assessed,
            EXISTS(SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                WHERE r.asset_id=a.id AND r.revision=a.revision AND r.level='L3'
                AND r.id LIKE '%:visual:%' AND r.vector IS NOT NULL AND coalesce(c.active,1)=1) AS has_visual,
            EXISTS(SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                WHERE r.asset_id=a.id AND r.revision=a.revision AND r.level='L0' AND r.vector IS NOT NULL
                AND json_extract(r.payload,'$.predicate')='sampled_video_description' AND coalesce(c.active,1)=1) AS has_text,
            EXISTS(SELECT 1 FROM retrieval_records r WHERE r.asset_id=a.id AND r.revision=a.revision
                AND r.vector IS NOT NULL AND r.synced=0) AS sync_pending,
            EXISTS(SELECT 1 FROM media_relationships m JOIN retrieval_records seed ON seed.id=json_extract(m.payload,'$.node_id')
                LEFT JOIN context_nodes c ON c.node_id=seed.id WHERE m.id='visual-neighbors:'||a.id
                AND json_extract(m.payload,'$.revision')=a.revision AND seed.asset_id=a.id AND seed.revision=a.revision
                AND seed.vector IS NOT NULL AND coalesce(c.active,1)=1) AS has_relationship
            FROM eligible e JOIN media_assets a ON a.id=e.id
            LEFT JOIN indexing_progress p ON p.asset_id=a.id AND p.revision=a.revision
            LEFT JOIN semantic_enrichment s ON s.asset_id=a.id AND s.revision=a.revision
        ) SELECT visual,semantic,assessed,has_visual,has_text,sync_pending,has_relationship,COUNT(*)
        FROM coverage GROUP BY 1,2,3,4,5,6,7"""
        counts={'eligible':0,'ready':0,'pending':0,'exceptions':0,'visual_pending':0,
                'semantic_pending':0,'relationship_pending':0,'text_vector_missing':0,'sync_pending':0}
        full=policy['mode']=='perception' and policy['semantic_enrichment'] and not policy['include_images'] and not policy['asset_ids']
        for visual,semantic,next_attempt,has_visual,has_text,sync_pending,related,n in db.execute(sql,args):
            counts['eligible']+=n
            visual_pending=visual not in ('indexed','failed','stopped')
            visual_blocked=visual in ('failed','stopped') or (visual=='indexed' and not has_visual)
            semantic_pending=bool(full and not visual_blocked and (semantic not in ('completed','review_required','failed','stopped') or semantic=='completed' and (next_attempt or 0)>=0))
            semantic_blocked=bool(full and semantic in ('review_required','failed','stopped'))
            relation_pending=bool(full and has_visual and not related)
            text_missing=bool(full and semantic in ('completed','review_required') and not has_text)
            pending=visual_pending or semantic_pending or relation_pending or bool(sync_pending)
            blocked=visual_blocked or semantic_blocked or text_missing
            for key,condition in (('visual_pending',visual_pending),('semantic_pending',semantic_pending),('relationship_pending',relation_pending),('text_vector_missing',text_missing),('sync_pending',sync_pending)):
                if condition:counts[key]+=n
            counts['pending' if pending else 'exceptions' if blocked else 'ready']+=n
        scope=self.lifecycle_scope(policy)
        row=db.execute("SELECT value FROM retrieval_metadata WHERE key='hydration_initial_checkpoint'").fetchone()
        checkpoint=decoded(row[0]) if row else {}
        if checkpoint.get('scope')!=scope:checkpoint={}
        if not full:phase='partial_scope'
        elif not policy['enabled']:phase='paused'
        elif counts['pending']:phase='incremental_catchup' if checkpoint else 'initial_backfill'
        elif counts['exceptions']:phase='caught_up_with_exceptions'
        else:phase='incremental'
        return {'phase':phase,'scope':scope,'counts':counts,'initial_checkpoint':checkpoint or None,
                'completion_basis':'current video revisions; visual index, assessed semantic richness, text vector, sync and neighbor assessment; review exceptions are not completed',
                'automatic_scope_complete':bool(full and not counts['pending'] and not counts['exceptions'])}

    def checkpoint_if_drained(self):
        if time.monotonic()-self.lifecycle_checked_at<60:return
        self.lifecycle_checked_at=time.monotonic()
        result=self.status()['hydration_lifecycle']
        if result['phase'] not in ('incremental','caught_up_with_exceptions') or result['initial_checkpoint']:return
        with self.r.db() as db:
            db.execute("INSERT OR REPLACE INTO retrieval_metadata VALUES('hydration_initial_checkpoint',?)",
                       (json.dumps({'scope':result['scope'],'completed_at':time.time(),'counts':result['counts']}),))

    @staticmethod
    def eligible_query(policy):
        # Count distinct current references in the actual background policy, not the entire Photos catalog.
        query="""SELECT COUNT(DISTINCT a.id) FROM media_assets a JOIN native_assets n ON n.asset_id=a.id JOIN media_agents agent ON agent.id=n.agent_id AND agent.revoked=0 WHERE json_extract(n.payload,'$.revision')=a.revision AND json_type(n.payload,'$.capture_kind') IS NOT NULL"""
        args=[]
        if not policy.get('include_screen_media',False):query+=" AND json_extract(n.payload,'$.capture_kind') NOT IN ('screenshot','screen_recording')"
        if policy.get('mode')=='understanding' or (not policy.get('include_images',False) and not policy.get('asset_ids')):query+=" AND coalesce(json_extract(n.payload,'$.media_type'),'video')='video'"
        if policy.get('asset_ids'):
            query+=' AND a.id IN ('+','.join('?' for _ in policy['asset_ids'])+')';args.extend(policy['asset_ids'])
        return query,args

    def eligible_count(self):
        with self.r.db() as db:
            policy=IndexingPolicy.model_validate_json(db.execute("SELECT payload FROM indexing_policy WHERE id=1").fetchone()[0]).model_dump()
            query,args=self.eligible_query(policy)
            return db.execute(query,args).fetchone()[0]

    def status(self):
        with self.r.db() as db:
            policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0]).model_dump()
            states=dict(db.execute('SELECT state,count(*) FROM indexing_progress p JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision GROUP BY state'))
            display_states=dict(db.execute("SELECT CASE WHEN p.state='indexed' THEN 'completed' WHEN p.state='queued' AND m.state IN ('sampling','running') THEN 'processing' WHEN p.state='queued' AND m.state='error' THEN 'failed' ELSE p.state END,count(*) FROM indexing_progress p JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision LEFT JOIN media_analysis m ON m.key=p.job_key GROUP BY 1"))
            enrichment_display=dict(db.execute("SELECT CASE WHEN s.state='queued' AND m.state IN ('sampling','running') THEN 'processing' WHEN s.state='queued' AND m.state='error' THEN 'failed' ELSE s.state END,count(*) FROM semantic_enrichment s JOIN media_assets a ON a.id=s.asset_id AND a.revision=s.revision LEFT JOIN media_analysis m ON m.key=s.job_key GROUP BY 1"))
            enrichment=dict(db.execute('SELECT state,count(*) FROM semantic_enrichment s JOIN media_assets a ON a.id=s.asset_id AND a.revision=s.revision GROUP BY state'))
            query,args=self.eligible_query(policy)
            eligible=db.execute(query,args).fetchone()[0]
            eligible_ids=query.replace('SELECT COUNT(DISTINCT a.id)','SELECT DISTINCT a.id')
            eligible_states=dict(db.execute("SELECT coalesce(p.state,'pending'),count(*) FROM ("+eligible_ids+") e JOIN media_assets a ON a.id=e.id LEFT JOIN indexing_progress p ON p.asset_id=e.id AND p.revision=a.revision GROUP BY 1",args))
            lifecycle=self.lifecycle(db,policy,eligible_ids,args)
            depth=self.depth.summary(db,IndexingPolicy.model_validate(policy))
            lifecycle['temporal_depth']=depth
            layer_query,layer_args=self.depth.eligible(IndexingPolicy.model_validate(policy),online=False)
            layer_rows=db.execute("WITH eligible AS ("+layer_query+") SELECT r.level,count(distinct r.asset_id),count(*) FROM retrieval_records r JOIN eligible e ON e.id=r.asset_id AND e.revision=r.revision WHERE r.vector IS NOT NULL GROUP BY r.level",layer_args).fetchall()
            layer_counts={level:(assets,vectors) for level,assets,vectors in layer_rows}
            target=(depth['videos']*80+99)//100
            lifecycle['layer_coverage']={'target_percent':80,'eligible_videos':depth['videos'],'target_assets':target,
                'basis':'current revision vector presence only; not full layer completeness',
                'layers':{level:{'assets':layer_counts.get(level,(0,0))[0],'vectors':layer_counts.get(level,(0,0))[1],
                    'target_met':bool(target and layer_counts.get(level,(0,0))[0]>=target)} for level in ('L0','L1','L2','L3')}}
            if policy['temporal_depth'] and depth['videos_complete']<depth['videos']:
                lifecycle['automatic_scope_complete']=False
                if lifecycle['phase'] in ('incremental','caught_up_with_exceptions'):
                    lifecycle['phase']='temporal_backfill' if depth['completed_jobs']+depth['blocked_jobs']<depth['expected_jobs'] else 'caught_up_with_exceptions'

        lifecycle['prepared_media']=self.n.prepared.summary() if policy.get('prepared_media') else {'enabled':False}
        if policy.get('prepared_media') and lifecycle['prepared_media'].get('both_ready',0)<eligible:
            lifecycle['automatic_scope_complete']=False
        return {'hydration_lifecycle':lifecycle,'eligible_asset_count':eligible,'eligible_states':eligible_states,'display_states':display_states,'semantic_enrichment':{'display_states':enrichment_display,'states':enrichment,'admission_interval_seconds':policy.get('enrichment_interval_seconds',60),'eligibility':'all eligible videos after completed perception; assessed gaps and production selections prioritized','hydration_policy':HYDRATION_POLICY,'review_required_meaning':'one bounded versioned hydration attempt or conflicting evidence; no automatic repeated inference'},'policy':policy,'states':states,'configuration_error':self.configuration_error,'stage':'direct_visual_indexing' if policy.get('mode','perception')=='perception' else 'sampled_global_video_understanding','max_queued_jobs':3 if self.n.pipeline_enabled else 1,'pipeline':self.n.pipeline_status(),'max_attempts':3,'pause_behavior':'stops new jobs; current jobs may finish','image_visual_indexing':'local_representation_requires_native_v4'}

    async def refresh_configuration(self):
        if time.monotonic()-self.checked_at<60:return not self.configuration_error
        self.checked_at=time.monotonic()
        try:
            profile=os.getenv('PHOTOS_VISION_PROFILE','container')
            model=os.getenv('NATIVE_OLLAMA_MODEL','qwen3.5:9b') if profile=='host' else os.getenv('OLLAMA_MODEL','qwen3-vl:2b-instruct')
            with self.r.db() as db:policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            if policy.mode=='perception':
                space=await asyncio.to_thread(self.n.perception.call,'/space')
                signature=json.dumps({'mode':policy.mode,'space':space,'version':'direct-frames-v1'},sort_keys=True)
            else:
                tags=await asyncio.to_thread(self.n.vision,profile,'/api/tags')
                digest=next(m['digest'] for m in tags['models'] if m['name']==model)
                signature=json.dumps({'mode':policy.mode,'profile':profile,'model':model,'digest':digest,'version':self.n.analysis_version},sort_keys=True)
            with self.r.db() as db:
                previous=db.execute('SELECT signature FROM indexing_configuration WHERE id=1').fetchone()
                if previous and previous[0]!=signature:
                    db.execute('UPDATE indexing_progress SET state="retry_pending",attempts=0,next_attempt=0,job_key=NULL WHERE state NOT IN ("stale","stopped")')
                db.execute('INSERT OR REPLACE INTO indexing_configuration VALUES(1,?)',(signature,))
            self.configuration_error=None
            return True
        except Exception:
            self.configuration_error='Configured local encoder unavailable; indexing will retry'
            return False

    async def enrich(self,policy,prefer_manifest_gaps=False,preferred_asset=None,prefer_retry=False):
        if not policy.semantic_enrichment or policy.mode!='perception':return False
        with self.r.db() as db:
            # Recover exhausted legacy acquisition-only attempts once; current owner/revision evidence is required.
            for asset,revision,key,error in db.execute("""SELECT p.asset_id,p.revision,m.key,m.error FROM semantic_enrichment p
                JOIN media_analysis m ON m.key=p.job_key AND m.asset_id=p.asset_id AND m.revision=p.revision
                JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision
                WHERE p.state='failed' AND m.state='error' LIMIT 64""").fetchall():
                retry_at=acquisition_retry_at(db,key,error,time.time())
                if retry_at is not None:
                    db.execute("UPDATE semantic_enrichment SET state='retry_pending',attempts=min(2,max(0,attempts-1)),next_attempt=? WHERE asset_id=? AND revision=? AND state='failed'",(retry_at,asset,revision))
            rows=db.execute('SELECT s.asset_id,s.revision,m.state,m.result,m.key,m.error FROM semantic_enrichment s JOIN media_analysis m ON m.key=s.job_key WHERE s.state="queued"').fetchall()
            for asset,revision,state,raw,key,error in rows:
                if state=='completed' and key not in self.n.active_batches:
                    gaps=understanding_gaps(sampled_context(db,asset,revision))['gaps']
                    upgraded=decoded(raw).get('hydration_policy')==HYDRATION_POLICY
                    keyword_only=bool(gaps and all(g.startswith('keywords_') for g in gaps) and not decoded(raw).get('keyword_hydration'))
                    state='review_required' if gaps and upgraded and not keyword_only else 'completed'
                    db.execute('UPDATE semantic_enrichment SET state=?,next_attempt=? WHERE asset_id=? AND revision=?',(state,-1 if (upgraded and not keyword_only) or not gaps else 0,asset,revision))
                elif state=='error' and (retry_at:=acquisition_retry_at(db,key,error,time.time())) is not None:
                    db.execute("UPDATE semantic_enrichment SET state='retry_pending',attempts=max(0,attempts-1),next_attempt=? WHERE asset_id=? AND revision=?",(retry_at,asset,revision))
                elif state in ('error','cancelled','interrupted'):
                    db.execute('UPDATE semantic_enrichment SET state=CASE WHEN ?="cancelled" THEN "stopped" WHEN attempts>=3 THEN "failed" ELSE "retry_pending" END,next_attempt=?+min(600,60*max(1,attempts)) WHERE asset_id=? AND revision=?',(state,time.time(),asset,revision))
            db.execute('UPDATE semantic_enrichment SET state="stale" WHERE NOT EXISTS(SELECT 1 FROM media_assets a WHERE a.id=semantic_enrichment.asset_id AND a.revision=semantic_enrichment.revision)')
            last=db.execute('SELECT updated FROM enrichment_admission WHERE id=1').fetchone()
            if last and time.time()-last[0]<policy.enrichment_interval_seconds:return False
            managed=self.n.managed_semantic_candidate(db,preferred_asset) if not prefer_retry else None
            query="""SELECT DISTINCT a.id,a.revision FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
JOIN media_agents agent ON agent.id=n.agent_id AND agent.revoked=0 AND agent.last_seen>?
LEFT JOIN semantic_enrichment s ON s.asset_id=a.id AND s.revision=a.revision
WHERE json_extract(n.payload,'$.revision')=a.revision
AND coalesce(json_extract(n.payload,'$.media_type'),'video')='video'
AND json_type(n.payload,'$.capture_kind') IS NOT NULL
AND NOT EXISTS(SELECT 1 FROM source_acquisition_failures f WHERE f.agent_id=n.agent_id AND f.asset_id=a.id AND f.revision=a.revision AND f.next_attempt>?)
AND (s.asset_id IS NULL OR (s.state='retry_pending' AND s.attempts<3 AND s.next_attempt<=?) OR (s.state='completed' AND s.next_attempt>=0))"""
            args=[time.time()-45,time.time(),time.time()]
            if os.getenv('MEDIA_INDEPENDENT_SEMANTICS','0')!='1':
                query+=" AND EXISTS(SELECT 1 FROM media_analysis m WHERE m.asset_id=a.id AND m.revision=a.revision AND m.state='completed' AND json_extract(m.result,'$.purpose')='direct_perception')"
            if not policy.include_screen_media:query+=" AND json_extract(n.payload,'$.capture_kind') NOT IN ('screenshot','screen_recording')"
            if policy.asset_ids:
                marks=','.join('?' for _ in policy.asset_ids)
                query+=' AND a.id IN ('+marks+')';args.extend(policy.asset_ids)
            # The manifest is a scheduling hint, not authority. Reserve only a
            # bounded share of semantic turns for high-yield shared short jobs.
            # Recheck live vectors, current revision, stops and concurrent work.
            row=managed[:2] if managed else self.demand_candidate(db,query+" AND NOT EXISTS(SELECT 1 FROM retrieval_records r WHERE r.asset_id=a.id AND r.revision=a.revision AND r.vector IS NOT NULL AND json_extract(r.payload,'$.predicate')='sampled_video_description')",args,'semantic') if not preferred_asset and not prefer_retry else None
            if prefer_retry:
                row=db.execute(query+" AND s.state='retry_pending' ORDER BY s.next_attempt,a.id LIMIT 1",args).fetchone()
            if row is None and preferred_asset:
                row=db.execute(query+" AND a.id=? AND NOT EXISTS(SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.asset_id=a.id AND r.revision=a.revision AND r.vector IS NOT NULL AND coalesce(c.active,1)=1 AND json_extract(r.payload,'$.predicate')='sampled_video_description') LIMIT 1",args+[preferred_asset]).fetchone()
            if row is None and prefer_manifest_gaps and policy.temporal_depth and os.getenv('MEDIA_SHARED_SHORT_SEMANTICS','0')=='1':
                scope=self.lifecycle_scope(policy.model_dump())
                if self._semantic_hint_scope!=scope:
                    self._semantic_hint_scope=scope;self._semantic_hint_cursor=('','');self._semantic_live_cursor=('','')
                page=db.execute("""SELECT asset_id,revision,scope,payload FROM intelligence_manifest
                    WHERE (asset_id,revision)>(?,?) ORDER BY asset_id,revision LIMIT 64""",self._semantic_hint_cursor).fetchall()
                self._semantic_hint_cursor=tuple(page[-1][:2]) if page else ('','')
                hints=[]
                for candidate,rev,saved_scope,raw in page:
                    if saved_scope!=scope:continue
                    hint=decoded(raw);layers=hint.get('layers',{})
                    if not isinstance(layers,dict):continue
                    l0,l1=layers.get('L0',{}),layers.get('L1',{})
                    duration=hint.get('technical',{}).get('duration_seconds') if isinstance(hint.get('technical'),dict) else None
                    if type(duration) not in (int,float) or not 0<duration<=20:continue
                    if isinstance(l0,dict) and isinstance(l1,dict) and l0.get('vectors')==0 and l1.get('vectors')==0:
                        hints.append((candidate,rev))
                def find_short_gap(hints):
                    if not hints:return None
                    marks=','.join('(?,?)' for _ in hints)
                    return db.execute(query+""" AND (a.id,a.revision) IN (VALUES """+marks+""")
                        AND CAST(json_extract(n.payload,'$.duration') AS REAL)>0
                        AND CAST(json_extract(n.payload,'$.duration') AS REAL)<=20
                        AND NOT EXISTS(SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                            WHERE r.asset_id=a.id AND r.revision=a.revision AND r.vector IS NOT NULL AND coalesce(c.active,1)=1
                            AND json_extract(r.payload,'$.predicate') IN ('sampled_video_description','sampled_interval_description'))
                        AND NOT EXISTS(SELECT 1 FROM temporal_depth_jobs t WHERE t.asset_id=a.id AND t.revision=a.revision
                            AND t.kind='understanding' AND t.slot=0 AND (t.state!='pending' OR t.job_key IS NOT NULL))
                        AND NOT EXISTS(SELECT 1 FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                            WHERE m.asset_id=a.id AND m.revision=a.revision AND m.state IN ('queued','sampling','running','completed')
                            AND json_extract(j.payload,'$.purpose')='understanding')
                        ORDER BY a.id LIMIT 1""",args+[value for pair in hints for value in pair]).fetchone()
                row=find_short_gap(hints)
                if row is None:
                    # The manifest is deliberately eventual and can be empty,
                    # stale, or between pages. Recover a bounded live cohort
                    # instead of consuming a dual-gap turn on arbitrary work.
                    # Keyset traversal prevents repeated scans of covered rows.
                    live_sql=query+""" AND CAST(json_extract(n.payload,'$.duration') AS REAL)>0
                        AND CAST(json_extract(n.payload,'$.duration') AS REAL)<=20
                        AND (a.id,a.revision)>(?,?) ORDER BY a.id,a.revision LIMIT 128"""
                    page=db.execute(live_sql,args+list(self._semantic_live_cursor)).fetchall()
                    if not page and self._semantic_live_cursor!=('',''):
                        self._semantic_live_cursor=('','')
                        page=db.execute(live_sql,args+['','']).fetchall()
                    # Advance only through candidates that were considered.
                    # All earlier rows will be revisited on the next full sweep.
                    row=find_short_gap(page)
                    if row:self._semantic_live_cursor=tuple(row)
                    elif page:self._semantic_live_cursor=tuple(page[-1])
                    else:self._semantic_live_cursor=('','')
            # Reserve ordinary turns for lower-cost discovery, but keep a
            # periodic oldest-due retry and fall back if fresh work is exhausted.
            # Existing cooldown predicates remain in every query.
            if row is None:
                ordering=""" ORDER BY CASE WHEN EXISTS(SELECT 1 FROM media_analysis h WHERE h.asset_id=a.id AND h.revision!=a.revision AND h.state='completed' AND json_extract(h.result,'$.observations[0].predicate')='sampled_video_description') THEN 0 ELSE 1 END, CASE WHEN s.state='completed' THEN 0 ELSE 1 END, CASE WHEN EXISTS(SELECT 1 FROM virtual_clips c
                    WHERE json_valid(c.payload) AND CAST(json_extract(c.payload,'$.asset_id') AS TEXT)=a.id
                    AND CAST(json_extract(c.payload,'$.revision') AS TEXT)=a.revision) THEN 0 ELSE 1 END,
                    a.id LIMIT 1"""
                if not prefer_retry:
                    self._semantic_acquisition_turn+=1
                    if self._semantic_acquisition_turn%4==0:
                        row=db.execute(query+" AND s.state='retry_pending' ORDER BY s.next_attempt,a.id LIMIT 1",args).fetchone()
                    else:
                        fresh=query+""" AND NOT EXISTS(SELECT 1 FROM source_acquisition_failures f
                            WHERE f.agent_id=n.agent_id AND f.asset_id=a.id AND f.revision=a.revision
                            AND f.reason='source_network_required')"""
                        row=db.execute(fresh+ordering,args).fetchone()
                if row is None:row=db.execute(query+ordering,args).fetchone()
            if not row:return False
            asset,revision=row
            # Inspect actual evidence rather than treating a job receipt as completeness.
            context=sampled_context(db,asset,revision)
            gaps=understanding_gaps(context)['gaps']
            evidence=description_rows(db,asset,revision)
            prior_key=None;upgraded=False;keyword_attempted=False
            for _,raw in evidence:
                key=decoded(raw).get('analysis_key')
                if not isinstance(key,str):continue
                job=db.execute("""SELECT m.key,m.result FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                    JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                    JOIN native_assets n ON n.agent_id=j.agent_id AND n.asset_id=m.asset_id
                    WHERE m.key=? AND m.asset_id=? AND m.revision=? AND m.state='completed'
                    AND coalesce(json_extract(j.payload,'$.purpose'),'understanding')='understanding'
                    AND json_extract(n.payload,'$.revision')=m.revision
                    AND n.local_id=json_extract(j.payload,'$.local_identifier')""",(key,asset,revision)).fetchone()
                if job:
                    prior_key=job[0]
                    saved=decoded(job[1])
                    upgraded=upgraded or saved.get('hydration_policy')==HYDRATION_POLICY
                    keyword_attempted=keyword_attempted or saved.get('keyword_hydration',{}).get('policy')==HYDRATION_POLICY
            keyword_only=bool(prior_key and gaps and all(g.startswith('keywords_') for g in gaps) and not keyword_attempted)
            if prior_key and not keyword_only and (not gaps or upgraded or 'description_conflict' in gaps):
                state='review_required' if gaps else 'completed'
                # -1 denotes assessed under this policy; no repeated scan of rich rows.
                db.execute('INSERT INTO semantic_enrichment VALUES(?,?,?,0,?,-1) ON CONFLICT(asset_id,revision) DO UPDATE SET state=excluded.state,job_key=excluded.job_key,next_attempt=-1',(asset,revision,state,prior_key))
                return True
            if keyword_only and self.n.inflight:return False
            upgrade=True
            previous_enrichment=db.execute('SELECT state,attempts,job_key,next_attempt FROM semantic_enrichment WHERE asset_id=? AND revision=?',(asset,revision)).fetchone() if managed else None
            db.execute('INSERT INTO semantic_enrichment VALUES(?,?,"starting",1,NULL,0) ON CONFLICT(asset_id,revision) DO UPDATE SET state="starting",attempts=attempts+1',(asset,revision))
            db.execute('INSERT OR REPLACE INTO enrichment_admission VALUES(1,?)',(time.time(),))
        try:
            if keyword_only:
                await self.n.hydrate_keywords(asset,revision,prior_key)
                with self.r.db() as db:
                    remaining=understanding_gaps(sampled_context(db,asset,revision))['gaps']
                    db.execute('UPDATE semantic_enrichment SET state=?,job_key=?,next_attempt=? WHERE asset_id=? AND revision=?',('review_required' if remaining and upgraded else 'completed',prior_key,-1 if not remaining or upgraded else 0,asset,revision))
                return True
            kwargs={'purpose':'understanding','hydrate':True,'expected_revision':revision}
            if managed:kwargs.update(expected_owner=managed[2],managed_samples_only=True)
            if policy.temporal_depth and os.getenv('MEDIA_SHARED_SHORT_SEMANTICS','0')=='1':kwargs['shared_semantics']=True
            job=await self.n.analyze(asset,**kwargs)
            with self.r.db() as db:
                if policy.temporal_depth:self.depth.link_shared_semantic(db,asset,revision,job['key'])
                state='queued'
                if job['state']=='completed':
                    gaps=understanding_gaps(sampled_context(db,asset,revision))['gaps']
                    state='review_required' if gaps and upgrade and not all(g.startswith('keywords_') for g in gaps) else 'completed'
                db.execute('UPDATE semantic_enrichment SET state=?,job_key=?,next_attempt=? WHERE asset_id=? AND revision=?',(state,job['key'],-1 if state=='review_required' or state=='completed' and not gaps else 0,asset,revision))
        except Exception:
            with self.r.db() as db:
                if managed:
                    # Cache expiry or admission races must not consume source attempts.
                    if previous_enrichment:
                        db.execute("UPDATE semantic_enrichment SET state=?,attempts=?,job_key=?,next_attempt=? WHERE asset_id=? AND revision=? AND state='starting'",(*previous_enrichment,asset,revision))
                    else:db.execute("DELETE FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='starting'",(asset,revision))
                else:db.execute('UPDATE semantic_enrichment SET state=CASE WHEN attempts>=3 THEN "failed" ELSE "retry_pending" END,next_attempt=? WHERE asset_id=? AND revision=?',(time.time()+60,asset,revision))
        return True

    def reconcile_indexing_progress(self):
        # Keep catalog-wide reconciliation off the asynchronous HTTP loop.
        # Each invocation owns its SQLite connection and transaction.
        with self.r.db() as db:enabled=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])['enabled']
        with self.r.db() as db:
            self.n.reconcile_recent_acquisition(db,time.time())
            # Recover exhausted legacy acquisition-only attempts once; current owner/revision evidence is required.
            for asset,revision,key,error in db.execute("""SELECT p.asset_id,p.revision,m.key,m.error FROM indexing_progress p
                JOIN media_analysis m ON m.key=p.job_key AND m.asset_id=p.asset_id AND m.revision=p.revision
                JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision
                WHERE p.state='failed' AND m.state='error' LIMIT 64""").fetchall():
                retry_at=acquisition_retry_at(db,key,error,time.time())
                if retry_at is not None:
                    db.execute("UPDATE indexing_progress SET state='retry_pending',attempts=min(2,max(0,attempts-1)),next_attempt=? WHERE asset_id=? AND revision=? AND state='failed'",(retry_at,asset,revision))
            rows=db.execute('SELECT p.asset_id,p.revision,m.state,m.error,m.key FROM indexing_progress p JOIN media_analysis m ON m.key=p.job_key WHERE p.state="queued"').fetchall()
            for asset,revision,state,error,key in rows:
                if state=='completed':db.execute('UPDATE indexing_progress SET state="indexed",error=NULL,updated=? WHERE asset_id=? AND revision=?',(time.time(),asset,revision))
                elif state=='error' and (retry_at:=acquisition_retry_at(db,key,error,time.time())) is not None:
                    db.execute("UPDATE indexing_progress SET state='retry_pending',attempts=max(0,attempts-1),next_attempt=?,error=?,updated=? WHERE asset_id=? AND revision=?",(retry_at,error,time.time(),asset,revision))
                elif state in ('error','cancelled','interrupted'):
                    db.execute('UPDATE indexing_progress SET state=CASE WHEN ?="cancelled" THEN "stopped" WHEN attempts>=3 THEN "failed" ELSE "retry_pending" END,error=?,next_attempt=?+min(600,60*max(1,attempts)),updated=? WHERE asset_id=? AND revision=?',(state,error,time.time(),time.time(),asset,revision))
            db.execute('UPDATE indexing_progress SET state="stale" WHERE state!="stale" AND NOT EXISTS(SELECT 1 FROM media_assets a WHERE a.id=indexing_progress.asset_id AND a.revision=indexing_progress.revision)')
            policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            if not policy.enabled:return
            if not self.n.retrieval.governor.background_allowed():return
            if not self.n.pipeline_enabled:
                if db.execute('SELECT count(*) FROM media_analysis WHERE state IN ("queued","sampling","running") AND updated>?',(time.time()-900,)).fetchone()[0]>=1:return
                if self.n.inflight:return
            return policy

    async def step(self):
        reconciliation=asyncio.create_task(asyncio.to_thread(self.reconcile_indexing_progress))
        try:policy=await asyncio.shield(reconciliation)
        except asyncio.CancelledError:
            await reconciliation
            raise
        if policy is None:return
        enabled=policy.enabled
        enrich_policy=policy
        if self.n.pipeline_enabled:
            await self.pipeline_step(policy);return
        if policy.temporal_depth and policy.mode=='perception':
            if not await self.refresh_configuration():return
            with self.r.db() as db:
                turn=db.execute('SELECT turn FROM indexing_lane WHERE id=1').fetchone()[0]
                db.execute('UPDATE indexing_lane SET turn=turn+1 WHERE id=1')
            lane=turn%6
            if lane==5 and policy.prepared_media and await self.n.prepared.frame_step():return
            if lane==2 and await self.enrich(policy):
                self.n.retrieval.governor.background_started();return
            if lane==3 and await self.depth.step(policy):
                self.n.retrieval.governor.background_started();return
            if lane==4:
                if await self.n.perception.quality.advance() or await self.propose_next() or (policy.concept_tags and await asyncio.to_thread(self.n.tags.backfill)) or await asyncio.to_thread(self.n.production.hydrate_related,policy):
                    self.n.retrieval.governor.background_started();return
            if await self.base_step(policy):return
            if await self.enrich(policy) or await self.depth.step(policy):
                self.n.retrieval.governor.background_started();return
            await asyncio.to_thread(self.checkpoint_if_drained);return
        if await self.n.perception.quality.advance():
            self.n.retrieval.governor.background_started();return
        if await self.propose_next():return
        if policy.concept_tags and await asyncio.to_thread(self.n.tags.backfill):
            self.n.retrieval.governor.background_started();return
        if enabled and not await self.refresh_configuration():return
        if await asyncio.to_thread(self.n.production.hydrate_related,policy):
            self.n.retrieval.governor.background_started();return
        if await self.enrich(enrich_policy):
            self.n.retrieval.governor.background_started();return
        if not await self.base_step(policy):await asyncio.to_thread(self.checkpoint_if_drained)

    async def repair_frame_descriptions(self,policy):
        """One bounded versioned repair of incomplete saved semantic batches; preserve original evidence."""
        with self.r.db() as db:
            rows=db.execute("""SELECT f.asset_id,f.revision,f.origin_key,f.attempts,m.state,m.result,m.key
                FROM semantic_frame_repairs f JOIN media_analysis m ON m.key=f.job_key
                WHERE f.state='queued'""").fetchall()
            for asset,rev,origin,attempt,state,raw,key in rows:
                if key in self.n.active_batches:continue
                if state=='completed':
                    valid=db.execute("""SELECT count(*) FROM retrieval_records WHERE asset_id=? AND revision=? AND id LIKE ?
                        AND vector IS NOT NULL AND json_extract(payload,'$.predicate')='visible_frame_description'""",(asset,rev,key+':%')).fetchone()[0]
                    db.execute("UPDATE semantic_frame_repairs SET state=?,next_attempt=? WHERE asset_id=? AND revision=? AND origin_key=?",('completed' if valid>=3 else 'review_required',0,asset,rev,origin))
                    if valid>=3:
                        db.execute("UPDATE temporal_depth_jobs SET state='queued',job_key=? WHERE asset_id=? AND revision=? AND job_key=? AND kind='understanding' AND state='review_required'",(key,asset,rev,origin))
                elif state in ('error','interrupted','cancelled'):
                    db.execute("UPDATE semantic_frame_repairs SET state=?,next_attempt=? WHERE asset_id=? AND revision=? AND origin_key=?",('stopped' if state=='cancelled' else 'failed' if attempt>=2 else 'retry_pending',time.time()+120,asset,rev,origin))
            scope,args=self.depth.eligible(policy)
            # Only one existing incomplete job per asset/window. Never revisit verified complete evidence.
            query="""WITH eligible AS ("""+scope+""")
                SELECT e.id,e.revision,m.key,j.payload FROM eligible e
                JOIN media_analysis m ON m.asset_id=e.id AND m.revision=e.revision
                JOIN native_jobs j ON j.key=m.key
                JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                LEFT JOIN semantic_frame_repairs f ON f.asset_id=e.id AND f.revision=e.revision AND f.origin_key=m.key
                WHERE m.state='completed' AND json_extract(j.payload,'$.purpose')='understanding'
                AND json_type(m.result,'$.observations')='array' AND coalesce(json_extract(m.result,'$.frame_observation_count'),0)<3
                AND json_extract(j.payload,'$.sampling.frame_repair') IS NULL
                AND NOT EXISTS(SELECT 1 FROM media_analysis other JOIN native_jobs nj ON nj.key=other.key
                    WHERE other.asset_id=e.id AND other.revision=e.revision AND other.state='completed'
                    AND json_extract(nj.payload,'$.purpose')='understanding'
                    AND coalesce(json_extract(nj.payload,'$.sampling.window_start'),-1)=coalesce(json_extract(j.payload,'$.sampling.window_start'),-1)
                    AND coalesce(json_extract(nj.payload,'$.sampling.window_end'),-1)=coalesce(json_extract(j.payload,'$.sampling.window_end'),-1)
                    AND coalesce(json_extract(other.result,'$.frame_observation_count'),0)>=3)
                AND (f.origin_key IS NULL OR (f.state='retry_pending' AND f.attempts<2 AND f.next_attempt<=?))
                ORDER BY m.key LIMIT 1"""
            row=db.execute(query,args+[time.time()]).fetchone()
            if not row:return False
            asset,rev,origin,raw=row
            db.execute("""INSERT INTO semantic_frame_repairs VALUES(?,?,?,'starting',1,NULL,0)
                ON CONFLICT(asset_id,revision,origin_key) DO UPDATE SET state='starting',attempts=attempts+1""",(asset,rev,origin))
        try:
            sampling=json.loads(raw)['sampling']
            window=(sampling['window_start'],sampling['window_end']) if sampling.get('temporal_depth') else None
            job=await self.n.analyze(asset,purpose='understanding',hydrate=window is None,depth_window=window,repair_frames=True)
            with self.r.db() as db:
                db.execute("UPDATE semantic_frame_repairs SET state='queued',job_key=? WHERE asset_id=? AND revision=? AND origin_key=?",(job['key'],asset,rev,origin))
        except Exception:
            with self.r.db() as db:
                db.execute("UPDATE semantic_frame_repairs SET state=CASE WHEN attempts>=2 THEN 'failed' ELSE 'retry_pending' END,next_attempt=? WHERE asset_id=? AND revision=? AND origin_key=?",(time.time()+120,asset,rev,origin))
        return True

    async def repair_manifest_visual(self,policy):
        """Bounded revision-safe reanalysis of a baseline that has lost its visual vectors."""
        with self.r.db() as db:
            db.execute("UPDATE manifest_repairs SET state='retry_pending' WHERE state='starting' AND next_attempt<=?",(time.time(),))
            for asset,rev,origin,attempt,key,state in db.execute("""SELECT f.asset_id,f.revision,f.origin_key,f.attempts,f.job_key,m.state
                FROM manifest_repairs f JOIN media_analysis m ON m.key=f.job_key WHERE f.kind='visual' AND f.state='queued'""").fetchall():
                if key in self.n.active_batches:continue
                if state=='completed':
                    count=db.execute("""SELECT count(*) FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                        WHERE r.asset_id=? AND r.revision=? AND r.id LIKE ? AND r.vector IS NOT NULL AND coalesce(c.active,1)=1""",(asset,rev,key+':visual:%')).fetchone()[0]
                    state='completed' if count>=3 else 'review_required'
                elif state in ('error','interrupted','cancelled'):
                    state='stopped' if state=='cancelled' else 'failed' if attempt>=2 else 'retry_pending'
                else:continue
                db.execute("UPDATE manifest_repairs SET state=?,next_attempt=? WHERE asset_id=? AND revision=? AND kind='visual' AND origin_key=?",(state,time.time()+120,asset,rev,origin))
            query,args=self.depth.eligible(policy)
            row=db.execute("""SELECT e.id,e.revision,f.origin_key FROM ("""+query+""") e JOIN manifest_repairs f ON f.asset_id=e.id AND f.revision=e.revision
                WHERE f.kind='visual' AND f.state IN ('pending','retry_pending') AND f.attempts<2 AND f.next_attempt<=?
                AND NOT EXISTS(SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                  WHERE r.asset_id=e.id AND r.revision=e.revision AND r.id LIKE '%:visual:%' AND r.vector IS NOT NULL AND coalesce(c.active,1)=1)
                ORDER BY f.next_attempt,e.id LIMIT 1""",args+[time.time()]).fetchone()
            if not row:return False
            asset,rev,origin=row
            db.execute("UPDATE manifest_repairs SET state='starting',attempts=attempts+1,next_attempt=? WHERE asset_id=? AND revision=? AND kind='visual' AND origin_key=?",(time.time()+180,asset,rev,origin))
        try:
            job=await self.n.analyze(asset,purpose='perception',repair_visual=True)
            with self.r.db() as db:db.execute("UPDATE manifest_repairs SET state='queued',job_key=? WHERE asset_id=? AND revision=? AND kind='visual' AND origin_key=?",(job['key'],asset,rev,origin))
        except Exception:
            with self.r.db() as db:db.execute("UPDATE manifest_repairs SET state=CASE WHEN attempts>=2 THEN 'failed' ELSE 'retry_pending' END,next_attempt=? WHERE asset_id=? AND revision=? AND kind='visual' AND origin_key=?",(time.time()+120,asset,rev,origin))
        return True

    def lane_turn(self,lane):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO lane_admission VALUES(?,0)',(lane,))
            turn=db.execute('SELECT turn FROM lane_admission WHERE lane=?',(lane,)).fetchone()[0]
            db.execute('UPDATE lane_admission SET turn=turn+1 WHERE lane=?',(lane,))
        return turn

    async def pipeline_step(self,policy):
        """Bounded queue prefetch; one lease at a time, distinct inference lanes."""
        if self.n.maintenance or self.n.keyword_busy:return
        if os.getenv('MEDIA_VECTOR_GAP_PRIORITY','0')=='1':self.n.recover_expired_work()
        await self.n.perception.refresh_batch_capability()
        if self.n.perception.admission_limit()==0:return
        if self.n.reuse_ready():return
        with self.r.db() as db:
            pending=db.execute("""SELECT m.key,m.state,j.payload FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                WHERE m.state IN ('queued','sampling','running') AND m.updated>?""",(time.time()-900,)).fetchall()
        if len(pending)>=5:return
        queued=[self.n.batch_lane(json.loads(raw)) for _,state,raw in pending if state=='queued']
        if len(queued)>=3:return
        active=set(self.n.active_batches.values())|{self.n.batch_lane(json.loads(raw)) for _,state,raw in pending if state!='queued'}
        # Permit a bounded second visual prefetch only for an actual rendezvous.
        # Other lanes retain their queued slots and age priority.
        with self.r.db() as db:
            turn=db.execute('SELECT turn FROM indexing_lane WHERE id=1').fetchone()[0]
            db.execute('UPDATE indexing_lane SET turn=turn+1 WHERE id=1')
        ready=await self.refresh_configuration()
        vector_priority=os.getenv('MEDIA_VECTOR_GAP_PRIORITY','0')=='1'
        choices=['visual','semantic','preparation']
        if vector_priority:
            # Breadth-first discovery: most videos still have no searchable
            # content. Reserve five visual turns, two semantic turns and one
            # preparation turn, with idle-lane fallback and no new concurrency.
            first=('visual','visual','semantic','visual','visual','semantic','visual','preparation')[turn%8]
            choices=[first]+[lane for lane in choices if lane!=first]
            if first!='preparation':
                choices.sort(key=lambda lane:(lane=='preparation',lane in active))
        else:
            choices=choices[turn%3:]+choices[:turn%3]
            choices.sort(key=lambda lane: lane in active)
        partners={}
        if vector_priority:
            for _,state,raw in pending:
                p=json.loads(raw);sampling=p.get('sampling',{})
                if (state in ('queued','sampling','running') and 0<p.get('duration',0)<=20
                    and sampling.get('fractions')==[.14,.50,.84] and sampling.get('max_edge')==768
                    and sampling.get('representation')=='fast' and not sampling.get('network_access')
                    and not any(sampling.get(k) for k in ('browser_only','temporal_depth','video_sequence','window_start','frame_repair'))):
                    lane=self.n.batch_lane(p)
                    if lane in ('visual','semantic'):partners.setdefault(lane,p['asset_id'])
        if self.n.perception.can_coalesce and self.n.perception.batch_waiter and queued.count('visual')==0 and len(active)==1 and 'visual' in active:
            choices.remove('visual');choices.insert(0,'visual')
        for lane in choices:
            if lane in queued:continue
            lane_turn=self.lane_turn(lane)
            if lane=='preparation':
                if vector_priority and 'preparation' in active:continue
                if policy.temporal_depth and os.getenv('MEDIA_MOTION_PROBES','0')=='1' and lane_turn%(8 if vector_priority else 3)==0 and await self.motion_step(policy):return
                if policy.prepared_media and await self.n.prepared.frame_step():return
            elif lane=='visual' and ready and policy.mode=='perception':
                # Three of four visual turns first explore a different unseen
                # source revision. Every fourth preserves depth/repair fairness.
                if vector_priority and lane_turn%4!=3:
                    if await self.base_step(policy,frontier_only=True):
                        self.frontier_metrics['attempted']+=1
                        return
                    self.frontier_metrics['empty']+=1
                if os.getenv('MEDIA_INTELLIGENCE_MANIFEST','0')=='1' and lane_turn%(4 if vector_priority else 8)==0 and await self.repair_manifest_visual(policy):return
                if policy.temporal_depth and lane_turn%6==2 and await self.video_sequence_step(policy):return
                if policy.temporal_depth and lane_turn%4==0 and await self.depth.step(policy,'perception'):return
                if vector_priority:
                    if await self.base_step(policy,preferred_asset=partners.get('semantic'),prefer_retry=lane_turn%4==1):return
                elif await self.base_step(policy):return
                if policy.temporal_depth and await self.depth.step(policy,'perception'):return
            elif lane=='semantic':
                if policy.mode=='understanding':
                    if ready and await self.base_step(policy):return
                elif policy.semantic_enrichment:
                    if vector_priority:
                        # Two dual-gap turns, two temporal turns, one explicit
                        # repair, one due retry, and two partner/general turns.
                        # Each unsuccessful special turn falls through.
                        phase=lane_turn%8
                        if phase==3 and await self.repair_frame_descriptions(policy):return
                        if phase in (1,5) and policy.temporal_depth and await self.depth.step(policy,'understanding'):return
                        if await self.enrich(policy,prefer_manifest_gaps=phase in (0,4),
                                preferred_asset=partners.get('visual'),prefer_retry=phase==7):return
                    else:
                        repair_period=3 if os.getenv('MEDIA_STRICT_FRAME_EVIDENCE','0')=='1' else 8
                        if lane_turn%repair_period==0 and await self.repair_frame_descriptions(policy):return
                        if policy.temporal_depth and lane_turn%4==0 and await self.depth.step(policy,'understanding'):return
                        if os.getenv('MEDIA_MANIFEST_SEMANTIC_PRIORITY','0')=='1' and lane_turn%4==1:
                            if await self.enrich(policy,prefer_manifest_gaps=True):return
                        elif await self.enrich(policy):return
                    if policy.temporal_depth and await self.depth.step(policy,'understanding'):return
        if not pending and not self.n.inflight:
            if await self.n.perception.quality.advance() or await self.propose_next() or (policy.concept_tags and await asyncio.to_thread(self.n.tags.backfill)):return
            await asyncio.to_thread(self.checkpoint_if_drained)

    async def propose_next(self):
        # Creative reconciliation traverses persisted evidence and may perform
        # multiple SQLite reads. Do not occupy the HTTP event loop.
        task=asyncio.create_task(asyncio.to_thread(self.n.production.propose_next))
        try:return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def prepared_caption_step(self,policy,worker=None):
        worker=worker or self.prepared_captions
        if not (policy.enabled and policy.semantic_enrichment and policy.prepared_media and worker.enabled()):
            return False
        n=self.n
        if n.maintenance or n.keyword_busy:return False
        if not await asyncio.to_thread(worker.recovery_due):
            worker.metrics['scheduler_state']='cooldown'
            return False
        cursor=worker.cursor
        turn=getattr(worker,'selection_turn',None)
        selection=getattr(worker,'_pending_reservation',None)
        if selection is None:
            selection=await asyncio.to_thread(worker.select)
        if not selection[0]:
            # A bounded page or recent-only scan is not a catalog-wide miss.
            more=bool(any(worker.cursor) or worker.metrics.get('last_scan',{}).get('recent'))
            worker.metrics['scheduler_state']='scan_progress' if more else 'sweep_empty'
            worker.next_attempt=time.monotonic()+(2 if more else 20)
            return False
        started=reserved=False
        try:
            if n.maintenance or n.keyword_busy or not worker.enabled():return False
            try:
                resident=await asyncio.to_thread(n.vision,'host','/api/ps')
            except Exception:
                worker.metrics['scheduler_state']='residency_unavailable'
                worker.next_attempt=time.monotonic()+10
                return False
            if resident.get('models'):
                worker.metrics['scheduler_state']='resident_model'
                worker.next_attempt=time.monotonic()+5
                return False
            if n.maintenance or n.keyword_busy or not worker.enabled():return False
            n.keyword_busy=True;reserved=True
            began=time.monotonic()
            # Let an existing native probe drain; block new claims.
            deadline=began+30
            worker.metrics['scheduler_state']='draining_native_work'
            while True:
                if n.maintenance or not worker.enabled() or not n.retrieval.governor.background_allowed():
                    worker.metrics['scheduler_state']='reservation_yield'
                    return False
                with self.r.db() as db:
                    active=db.execute("""SELECT 1 FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                        WHERE m.state='running' OR (m.state='sampling' AND j.lease_until>?) LIMIT 1""",(time.time(),)).fetchone()
                if not active and not n.active_batches:break
                if time.monotonic()>=deadline:
                    worker.next_attempt=time.monotonic()+5
                    worker.metrics['scheduler_state']='reservation_timeout'
                    worker.metrics['reservation_deferrals']=worker.metrics.get('reservation_deferrals',0)+1
                    return False
                await asyncio.sleep(.25)
            worker.metrics['last_reservation_seconds']=time.monotonic()-began
            worker.metrics['scheduler_state']='inference'
            started=True
            worker._pending_reservation=None
            task=asyncio.create_task(asyncio.to_thread(worker.run,selection))
            try:return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
        finally:
            if not started:
                if n.maintenance or not worker.enabled():
                    worker._pending_reservation=None
                    worker.cursor=cursor
                    if turn is not None:worker.selection_turn=turn
                else:
                    worker._pending_reservation=selection
            else:worker.metrics['scheduler_state']='cooldown'
            if reserved:n.keyword_busy=False

    async def prepared_poster_step(self,policy):
        """Bounded private poster indexing; no native source job is created."""
        worker=self.prepared_posters;n=self.n
        if not (policy.enabled and policy.prepared_media and policy.mode=='perception' and worker.enabled()):return False
        if n.maintenance or n.keyword_busy or time.monotonic()<worker.next_attempt:return False
        cursor=worker.cursor
        worker.metrics['scheduler_state']='selecting'
        selection=await asyncio.to_thread(worker.select)
        if not selection:
            more=bool(any(worker.cursor))
            worker.metrics['scheduler_state']='scan_progress' if more else 'sweep_empty'
            worker.next_attempt=time.monotonic()+(2 if more else 20)
            return False
        if n.maintenance or n.keyword_busy or not worker.enabled():
            worker.cursor=cursor
            worker.metrics['scheduler_state']='reservation_busy'
            return False
        n.keyword_busy=True
        started=False
        try:
            worker.metrics['scheduler_state']='draining_native_work'
            deadline=time.monotonic()+5
            while True:
                if n.maintenance:return False
                with self.r.db() as db:
                    active=db.execute("""SELECT 1 FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                        WHERE m.state='running' OR (m.state='sampling' AND j.lease_until>?) LIMIT 1""",(time.time(),)).fetchone()
                if not active and not n.active_batches:break
                if time.monotonic()>=deadline:
                    worker.next_attempt=time.monotonic()+5
                    worker.metrics['reservation_deferrals']=worker.metrics.get('reservation_deferrals',0)+1
                    return False
                await asyncio.sleep(.25)
            started=True
            worker.metrics['scheduler_state']='inference'
            task=asyncio.create_task(asyncio.to_thread(worker.run,selection))
            try:return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
        finally:
            if not started:worker.cursor=cursor
            worker.metrics['scheduler_state']='cooldown' if started else 'reservation_deferred'
            n.keyword_busy=False

    def current_policy(self):
        with self.r.db() as db:
            return IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])

    async def legacy_poster_loop(self):
        """Legacy dedicated cadence, retained for diagnostic comparison."""
        worker=self.prepared_posters
        while True:
            worker.metrics['scheduler_tick_at']=time.time()
            try:
                if self.n.maintenance:worker.metrics['scheduler_state']='maintenance'
                elif time.monotonic()<worker.next_attempt:pass
                elif not self.n.retrieval.governor.background_allowed():
                    worker.metrics['scheduler_state']='foreground_yield'
                else:
                    policy=await asyncio.to_thread(self.current_policy)
                    if not (policy.enabled and policy.prepared_media and policy.mode=='perception'):
                        worker.metrics['scheduler_state']='policy_disabled'
                    elif not await asyncio.to_thread(worker.enabled):
                        worker.metrics['scheduler_state']='not_activated'
                    elif self.n.keyword_busy:
                        worker.metrics['scheduler_state']='reservation_busy'
                    else:await self.prepared_poster_step(policy)
            except asyncio.CancelledError:raise
            except Exception as error:
                worker.metrics['scheduler_state']='scheduler_error'
                worker.metrics['scheduler_error_type']=type(error).__name__
                worker.next_attempt=time.monotonic()+10
                logging.getLogger(__name__).warning('Poster scheduling pending',exc_info=True)
            await asyncio.sleep(1)

    async def poster_description_loop(self):
        """Independent qualified text enrichment; share the native inference reservation."""
        worker=self.prepared_poster_descriptions
        while True:
            worker.metrics['scheduler_tick_at']=time.time()
            try:
                if self.n.maintenance:worker.metrics['scheduler_state']='maintenance'
                elif self.n.keyword_busy:worker.metrics['scheduler_state']='reservation_busy'
                elif not self.n.retrieval.governor.background_allowed():worker.metrics['scheduler_state']='foreground_yield'
                else:
                    policy=await asyncio.to_thread(self.current_policy)
                    if not (policy.enabled and policy.semantic_enrichment and policy.prepared_media):
                        worker.metrics['scheduler_state']='policy_disabled'
                    elif not await asyncio.to_thread(worker.enabled):
                        worker.metrics['scheduler_state']='not_activated'
                    else:
                        worker.metrics['scheduler_state']='ready_or_cooldown'
                        await self.prepared_caption_step(policy,worker)
            except asyncio.CancelledError:raise
            except Exception as error:
                worker.metrics['scheduler_state']='scheduler_error'
                worker.metrics['scheduler_error_type']=type(error).__name__
                worker.next_attempt=time.monotonic()+10
                logging.getLogger(__name__).warning('Poster description scheduling pending',exc_info=True)
            await asyncio.sleep(1)

    async def repair_recovery_step(self,policy,*,speech=False):
        n=self.n
        if n.maintenance or n.inflight:return 0
        n.keyword_busy=True
        try:
            if speech:
                try:from .transcription import repair_speech_vectors
                except ImportError:from transcription import repair_speech_vectors
                work=lambda:repair_speech_vectors(n,policy)
            else:work=lambda:n.repair_vectors(policy)
            task=asyncio.create_task(asyncio.to_thread(work))
            try:return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
        finally:n.keyword_busy=False

    def recovery_choice(self,policy,now,monotonic):
        available=set()
        if policy.semantic_enrichment and not self.n.inflight:
            available.add('repair')
        if policy.prepared_media:
            if policy.mode=='perception' and monotonic>=self.prepared_posters.next_attempt and self.prepared_posters.enabled():
                available.add('poster')
            if policy.semantic_enrichment:
                if not self.n.inflight and monotonic>=self._summary_backfill_after:available.add('summary')
                if monotonic>=self.prepared_captions.next_attempt and self.prepared_captions.enabled():
                    available.add('caption')
                if monotonic>=self.prepared_poster_descriptions.next_attempt and self.prepared_poster_descriptions.enabled():
                    available.add('description')
        with self.r.db() as db:
            if policy.semantic_enrichment and not self.n.inflight and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcripts'").fetchone():
                if db.execute("SELECT 1 FROM transcripts WHERE state='completed' LIMIT 1").fetchone():
                    available.add('speech')
            history=recovery_graph.stats(db)
        return recovery_graph.choose(available,history,now)

    def record_recovery(self,route,published,elapsed,failed,deferral_reason='unclassified'):
        with self.r.db() as db:
            recovery_graph.record(db,route,published,elapsed,failed,deferral_reason=deferral_reason)
            return recovery_graph.stats(db)

    async def recovery_step(self,policy):
        n=self.n
        if not policy.enabled or n.maintenance or n.keyword_busy:return False
        chosen=await asyncio.to_thread(self.recovery_choice,policy,time.time(),time.monotonic())
        if not chosen:
            self.recovery_metrics['state']='no_due_route'
            return False
        if n.maintenance or n.keyword_busy:return False
        route=chosen['route']
        if route in ('summary','repair','speech') and n.inflight:return False
        metrics={'summary':self.summary_backfill_metrics,'caption':self.prepared_captions.metrics,
            'poster':self.prepared_posters.metrics,'description':self.prepared_poster_descriptions.metrics}.get(route)
        if metrics is not None:metrics['scheduler_state']='admission_pending'
        before=metrics.get('published',0) if metrics is not None else 0
        errors=metrics.get('errors',0) if metrics is not None else 0
        started=time.monotonic();published=0;failed=False
        self.recovery_metrics.update(state='executing',last=chosen)
        try:
            if route=='repair':published=await self.repair_recovery_step(policy)
            elif route=='speech':published=await self.repair_recovery_step(policy,speech=True)
            elif route=='summary':await self.prepared_summary_step(policy)
            elif route=='caption':await self.prepared_caption_step(policy)
            elif route=='poster':await self.prepared_poster_step(policy)
            elif route=='description':await self.prepared_caption_step(policy,self.prepared_poster_descriptions)
        except asyncio.CancelledError:raise
        except Exception:
            failed=True
            logging.getLogger(__name__).warning('Recovery route deferred: %s',route,exc_info=True)
        if metrics is not None:
            published=max(0,metrics.get('published',0)-before)
            failed=failed or metrics.get('errors',0)>errors
        reason='unclassified'
        if not published and not failed and metrics is not None:
            state=metrics.get('scheduler_state')
            if state in ('scan_progress','sweep_empty','no_candidates'):reason=state
            elif state in ('reservation_deferred','reservation_yield','reservation_timeout','reservation_busy','resident_model','residency_unavailable','admission_pending'):reason='reservation_blocked'
            else:reason='no_publication'
        history=await asyncio.to_thread(self.record_recovery,route,int(published or 0),time.monotonic()-started,failed,reason)
        self.recovery_metrics.update(state='published' if published else ('failed' if failed else 'deferred'),
            last={**chosen,'published':published or 0,'failed':failed,'deferral_reason':reason if not published and not failed else None},routes=history)
        return bool(published)

    async def poster_loop(self):
        """Shared recovery arbitration, independent of relationship reconciliation."""
        while True:
            now=time.time()
            for worker in (self.prepared_posters,self.prepared_poster_descriptions,self.prepared_captions):
                worker.metrics['scheduler_tick_at']=now
            try:
                if self.n.maintenance:self.recovery_metrics['state']='maintenance'
                elif not self.n.retrieval.governor.background_allowed():self.recovery_metrics['state']='foreground_yield'
                elif not self.n.keyword_busy:
                    policy=await asyncio.to_thread(self.current_policy)
                    await self.recovery_step(policy)
            except asyncio.CancelledError:raise
            except Exception as error:
                self.recovery_metrics['state']='scheduler_error'
                self.recovery_metrics['error_type']=type(error).__name__
                logging.getLogger(__name__).warning('Recovery graph pending',exc_info=True)
                await asyncio.sleep(5)
            await asyncio.sleep(1)

    async def editorial_loop(self):
        while True:
            try:
                if not self.n.maintenance and self.n.retrieval.governor.background_allowed():
                    await asyncio.to_thread(self.n.production.editorial.step,32)
            except asyncio.CancelledError:raise
            except Exception:logging.getLogger(__name__).warning('Editorial reconciliation pending',exc_info=True)
            await asyncio.sleep(5)

    async def prepared_summary_step(self,policy):
        n=self.n
        if not (policy.enabled and policy.semantic_enrichment and policy.prepared_media):return
        if n.maintenance or n.keyword_busy or n.inflight or time.monotonic()<self._summary_backfill_after:return
        try:
            from .prepared_caption_summary import select,publish
        except ImportError:
            from prepared_caption_summary import select,publish
        work=await asyncio.to_thread(select,n)
        if not work:
            self.summary_backfill_metrics['scheduler_state']='no_candidates'
            self._summary_backfill_after=time.monotonic()+60
            return
        if n.maintenance or n.keyword_busy or n.inflight:return
        n.keyword_busy=True
        try:
            task=asyncio.create_task(asyncio.to_thread(publish,n,work))
            try:written=await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            self.summary_backfill_metrics['scheduler_state']='publication'
            self.summary_backfill_metrics['runs']+=1
            self.summary_backfill_metrics['published']+=written
            self.summary_backfill_metrics['last']={'selected':len(work),'published':written,'at':time.time()}
            self.summary_backfill_metrics['failure_streak']=0
            self._summary_backfill_after=time.monotonic()+(5 if written else 30)
        except Exception as error:
            metrics=self.summary_backfill_metrics
            metrics['errors']+=1
            metrics['failure_streak']+=1
            delay=random.uniform(.5,1)*min(300,10*2**min(metrics['failure_streak']-1,5))
            metrics['last_error_type']=type(error).__name__
            metrics['retry_delay_seconds']=round(delay,2)
            self._summary_backfill_after=time.monotonic()+delay
            logging.getLogger(__name__).warning('Summary backfill deferred',exc_info=True)
        finally:n.keyword_busy=False

    async def relationship_loop(self):
        while True:
            try:
                with self.r.db() as db:policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
                if policy.enabled and not self.n.maintenance and self.n.retrieval.governor.background_allowed():
                    if policy.temporal_depth:
                        await asyncio.to_thread(self.depth.reconcile_visual_reuse_page,policy)
                    if os.getenv('MEDIA_HISTORICAL_SHORT_SEMANTICS','0')=='1':
                        with self.r.db() as db:
                            activated=db.execute("SELECT 1 FROM retrieval_metadata WHERE key='historical_short_semantics_v1' AND value='enabled'").fetchone()
                        if activated:await asyncio.to_thread(self.depth.reconcile_historical_semantics,policy)
                    if os.getenv('MEDIA_INTELLIGENCE_MANIFEST','0')=='1':
                        await asyncio.to_thread(self.manifest_page,policy)
                    await asyncio.to_thread(self.n.production.hydrate_related,policy)
                    await asyncio.to_thread(self.n.production.relationship_ledger.step)
                    await asyncio.to_thread(self.n.production.replenish_project_demand)
            except asyncio.CancelledError:raise
            except Exception:logging.getLogger(__name__).warning('Relationship reconciliation pending',exc_info=True)
            await asyncio.sleep(5)

    def record_coverage(self):
        """Periodic durable measurement, independent of UI and inference."""
        try:
            from .native_intelligence_inspection import COVERAGE_HISTORY_SCHEMA,coverage_scope,coverage_counts,scoped_vector_count,query_budget
        except ImportError:
            from native_intelligence_inspection import COVERAGE_HISTORY_SCHEMA,coverage_scope,coverage_counts,scoped_vector_count,query_budget
        now=time.time();bucket=int(now//60)
        with self.r.db() as db:
            db.execute(COVERAGE_HISTORY_SCHEMA)
            scope=coverage_scope(db)
            owners=[r[0] for r in db.execute("SELECT id FROM media_agents WHERE revoked=0 ORDER BY id")]
        written=0;partial=0;latest=None
        for owner in owners:
            with self.r.db() as db:
                if db.execute("SELECT 1 FROM intelligence_coverage_history WHERE owner=? AND scope=? AND bucket=?",(owner,scope,bucket)).fetchone():continue
                with query_budget(db,seconds=5):
                    if coverage_scope(db)!=scope:continue
                    measured=time.time()
                    counts={'vectorCount':scoped_vector_count(db,owner)}
                try:
                    with query_budget(db,seconds=5):
                        if coverage_scope(db)!=scope:continue
                        counts.update(coverage_counts(db,owner))
                except InspectionBudgetExceeded:
                    partial+=1
            with self.r.db() as db:
                if coverage_scope(db)!=scope or not db.execute("SELECT 1 FROM media_agents WHERE id=? AND revoked=0",(owner,)).fetchone():continue
                inserted=db.execute("INSERT OR IGNORE INTO intelligence_coverage_history VALUES(?,?,?,?,?)",(owner,scope,int(measured//60),measured,json.dumps(counts))).rowcount
                written+=inserted
                if inserted:latest=measured
        with self.r.db() as db:
            db.execute("DELETE FROM intelligence_coverage_history WHERE observed<?",(now-7*86400,))
        self.coverage_metrics={**self.coverage_metrics,'state':('vector_only' if partial else 'measured') if written else 'no_new_sample','snapshots_written':written,'partial_snapshots':partial}
        if latest is not None:self.coverage_metrics['last_observed']=latest
        return written

    async def coverage_loop(self):
        failure_streak=0
        while True:
            retry_delay=60
            try:
                if not self.n.maintenance and self.n.retrieval.governor.background_allowed():
                    task=asyncio.create_task(asyncio.to_thread(self.record_coverage))
                    try:await asyncio.shield(task)
                    except asyncio.CancelledError:
                        await task
                        raise
                    failure_streak=0
                else:self.coverage_metrics['state']='deferred'
            except asyncio.CancelledError:raise
            except Exception as error:
                self.coverage_metrics['state']='measurement_deferred'
                self.coverage_metrics['error_type']=type(error).__name__
                if isinstance(error,InspectionBudgetExceeded):
                    failure_streak=min(4,failure_streak+1)
                    retry_delay=min(900,60*2**failure_streak)
                    self.coverage_metrics['retry_delay_seconds']=retry_delay
                else:failure_streak=0
            await asyncio.sleep(retry_delay)

    def frontier_coverage_candidate(self,db,query,args):
        """Bounded fallback over current references, retaining retry guards."""
        try:
            from .native_intelligence_inspection import current_video_coverages
        except ImportError:
            from native_intelligence_inspection import current_video_coverages
        rows=db.execute(query+" AND (a.id,a.revision)>(?,?) ORDER BY a.id,a.revision LIMIT 64",
                        args+list(self._frontier_coverage_cursor)).fetchall()
        if not rows:
            self._frontier_coverage_cursor=('','')
            rows=db.execute(query+" ORDER BY a.id,a.revision LIMIT 64",args).fetchall()
        if not rows:return None
        owners={};sources={};now=time.time()
        for asset,rev in rows:
            for owner,duration,observed,attempts,reason in db.execute("""SELECT n.agent_id,
                CAST(json_extract(n.payload,'$.duration') AS REAL),coalesce(o.observed,0),
                coalesce(f.attempts,0),coalesce(f.reason,'')
                FROM native_assets n JOIN media_agents g ON g.id=n.agent_id
                LEFT JOIN source_local_observations o ON o.agent_id=n.agent_id AND o.asset_id=n.asset_id AND o.revision=?
                LEFT JOIN source_acquisition_failures f ON f.agent_id=n.agent_id AND f.asset_id=n.asset_id AND f.revision=?
                WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=? AND g.revoked=0 AND g.last_seen>?
                AND coalesce(f.next_attempt,0)<=?""",(rev,rev,asset,rev,now-45,now)):
                owners.setdefault(owner,[]).append((asset,rev))
                sources[(owner,asset)]=(duration,observed,attempts,reason)
        facts={}
        for owner,refs in owners.items():
            for asset,coverage in current_video_coverages(db,owner,refs).items():
                facts.setdefault(asset,[]).append((owner,coverage))
        # Query only cache metadata for the bounded page, not JPEG payloads.
        cached=set()
        captions=self.prepared_captions.enabled()
        if captions:
            with self.n.prepared.db() as cache:
                marks=','.join('(?,?)' for _ in rows)
                cached={tuple(r) for r in cache.execute("SELECT owner,asset,revision FROM prepared WHERE kind='frames' AND state='ready' AND bytes>0 AND (asset,revision) IN (VALUES "+marks+")",[v for row in rows for v in row])}
        ranked=[]
        for asset,rev in rows:
            current=facts.get(asset,[])
            if not current or any(x['sampled'] or x['summary'] for _,x in current):continue
            for owner,coverage in current:
                duration,observed,attempts,reason=sources[(owner,asset)]
                if not duration:continue
                plan=recovery_graph.asset_plan(coverage,duration=duration,local_observed=observed>now-86400,
                    failures=attempts,network_required=reason=='source_network_required',
                    cached_frames=(owner,asset,rev) in cached,caption_enabled=captions)
                if plan:
                    # Offer real cache routes by selected path cost, never by
                    # the more expensive acquisition fallback cost.
                    ranked.append((recovery_graph.frontier_priority(plan,cache_offer=True),asset,rev,owner,plan))
        if ranked:
            # Offer at most four exact revision-bound cache routes per page.
            # Do not lease their original media on that turn. If an offer was
            # already made, finite local fallback remains available.
            offered=set()
            for _,asset,rev,owner,plan in sorted(ranked,key=lambda item:item[:4]):
                if len(offered)>=4:break
                if plan['route']=='cached_frame_caption' and self.prepared_captions.offer_priority(asset,owner,rev):
                    offered.add((asset,rev))
            if offered:
                self.frontier_metrics['cache_first_offers']=self.frontier_metrics.get('cache_first_offers',0)+len(offered)
            # Unaccepted cache opportunities still require actual local-only
            # acquisition. Reprice them before choosing the native fallback.
            remaining=[(recovery_graph.frontier_priority(r[4],cache_offer=False),*r[1:])
                       for r in ranked if (r[1],r[2]) not in offered]
            if remaining:
                _,asset,rev,owner,plan=min(remaining,key=lambda item:item[:4])
                self._frontier_coverage_cursor=(asset,rev)
                self.frontier_metrics['last_asset_route']={'preferred':'local_probe','local_cost':round(plan['local_cost'],3),
                    'alternatives_considered':len(ranked),'breadth':plan['breadth']}
                return asset,rev
        self._frontier_coverage_cursor=tuple(rows[-1]) if len(rows)==64 else ('','')
        return None

    def demand_candidate(self,db,query,args,lane):
        turns=getattr(self,'_demand_turns',{})
        turn=turns.get(lane,0);turns[lane]=turn+1;self._demand_turns=turns
        # At most one priority turn in four; all existing eligibility predicates
        # stay in the caller query, including cooldown, stops and queued work.
        if turn%4:return None
        return db.execute(query+""" AND EXISTS(SELECT 1 FROM intelligence_demand d
            WHERE d.owner=n.agent_id AND d.asset_id=a.id AND d.revision=a.revision AND d.expires>?)
            ORDER BY (SELECT max(d.strength) FROM intelligence_demand d WHERE d.owner=n.agent_id
                AND d.asset_id=a.id AND d.revision=a.revision AND d.expires>?) DESC,a.id LIMIT 1""",
            args+[time.time(),time.time()]).fetchone()

    def reserve_base_candidate(self,policy,preferred_asset=None,prefer_retry=False,frontier_only=False):
        """Select a current source on a worker-owned SQLite connection."""
        with self.r.db() as db:
            policy_snapshot=db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0]
            # Page durable references. A disconnected source does not delete indexed knowledge.
            query='''SELECT DISTINCT a.id,a.revision FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
JOIN media_agents agent ON agent.id=n.agent_id AND agent.revoked=0 AND agent.last_seen>?
LEFT JOIN indexing_progress p ON p.asset_id=a.id AND p.revision=a.revision
WHERE json_extract(n.payload,'$.revision')=a.revision
AND json_type(n.payload,'$.capture_kind') IS NOT NULL
AND NOT EXISTS(SELECT 1 FROM source_acquisition_failures f WHERE f.agent_id=n.agent_id AND f.asset_id=a.id AND f.revision=a.revision AND f.next_attempt>?)
AND (p.asset_id IS NULL OR (p.state='retry_pending' AND p.attempts<3 AND p.next_attempt<=?))'''
            args=[time.time()-45,time.time(),time.time()]
            if not policy.include_screen_media:query+=" AND coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording')"
            if policy.mode=='understanding' or (not policy.include_images and not policy.asset_ids):query+=" AND COALESCE(json_extract(n.payload,'$.media_type'),'video')='video'"
            if policy.asset_ids:
                query+=' AND a.id IN ('+','.join('?' for _ in policy.asset_ids)+')';args.extend(policy.asset_ids)
            if frontier_only:
                # The shared owned-evidence contract is authoritative; raw vectors
                # may be orphaned or unowned.
                query+=""" AND coalesce(json_extract(n.payload,'$.media_type'),'video')='video'
                    AND (a.id,a.revision) NOT IN (SELECT asset_id,revision FROM media_analysis
                        WHERE state IN ('queued','sampling','running','cancelled'))
                    AND (a.id,a.revision) NOT IN (SELECT asset_id,revision FROM semantic_enrichment WHERE state='stopped')
                    AND (a.id,a.revision) NOT IN (SELECT asset_id,revision FROM temporal_depth_jobs WHERE state='stopped')"""
            demand=self.demand_candidate(db,query,args,'base') if not preferred_asset and not prefer_retry else None
            # Prefer discovery over repeatedly probing revisions already
            # known to require iCloud. Keep one unrestricted frontier turn
            # in four, and fall back when the fresh cohort is exhausted.
            # This is a selection preference, never a source authorization.
            if demand is None and not prefer_retry and not preferred_asset and self._local_preference_turn%4!=3:
                fresh=query+""" AND NOT EXISTS(SELECT 1 FROM source_acquisition_failures f
                    WHERE f.agent_id=n.agent_id AND f.asset_id=a.id AND f.revision=a.revision
                    AND f.reason='source_network_required')"""
                if db.execute(fresh+" LIMIT 1",args).fetchone():
                    query=fresh
                    self.frontier_metrics['fresh_source_turns']=self.frontier_metrics.get('fresh_source_turns',0)+1
            row=demand
            if prefer_retry:row=db.execute(query+" AND p.state='retry_pending' ORDER BY p.next_attempt,a.id LIMIT 1",args).fetchone()
            if row is None and preferred_asset:
                row=db.execute(query+" AND a.id=? LIMIT 1",args+[preferred_asset]).fetchone()
            if row is None:
                self._local_preference_turn+=1
                if self._local_preference_turn%4==1:
                    # Recent captures receive one bounded turn, not exclusive priority.
                    row=db.execute(query+""" AND json_type(n.payload,'$.creation_date_ms')='integer'
                        AND json_extract(n.payload,'$.creation_date_ms') BETWEEN ? AND ?
                        ORDER BY json_extract(n.payload,'$.creation_date_ms') DESC,a.id LIMIT 1""",
                        args+[int((time.time()-7*86400)*1000),int(time.time()*1000)]).fetchone()
                if row is None and self._local_preference_turn%2==0:
                    row=db.execute(query+""" AND EXISTS(SELECT 1 FROM source_local_observations o
                        WHERE o.agent_id=n.agent_id AND o.asset_id=a.id AND o.revision=a.revision
                        AND o.observed>?) ORDER BY COALESCE(p.updated,0),a.id LIMIT 1""",args+[time.time()-86400]).fetchone()
                if row is None:
                    row=self.frontier_coverage_candidate(db,query,args) if frontier_only else db.execute(query+" ORDER BY COALESCE(p.updated,0),a.id LIMIT 1",args).fetchone()
            if row and frontier_only:
                try:
                    from .native_intelligence_inspection import current_video_coverage
                except ImportError:
                    from native_intelligence_inspection import current_video_coverage
                asset,revision=row
                facts=[current_video_coverage(db,owner,asset,revision) for owner, in db.execute(
                    "SELECT DISTINCT agent_id FROM native_assets WHERE asset_id=? AND json_extract(payload,'$.revision')=?",(asset,revision)).fetchall()]
                facts=[f for f in facts if f is not None]
                if not facts or any(f['sampled'] or f['summary'] for f in facts):
                    row=self.frontier_coverage_candidate(db,query,args)
            if not row:return None
            return row[0],row[1],policy_snapshot

    async def base_step(self,policy,preferred_asset=None,prefer_retry=False,frontier_only=False):
        # Frontier coverage traverses authoritative evidence cohorts and must
        # never block the HTTP event loop. Drain the worker on cancellation.
        reservation=asyncio.create_task(asyncio.to_thread(self.reserve_base_candidate,
            policy,preferred_asset,prefer_retry,frontier_only))
        try:row=await asyncio.shield(reservation)
        except asyncio.CancelledError:
            await reservation
            raise
        if row is None:return False
        asset,revision,policy_snapshot=row
        # A policy edit or source invalidation during selection must not
        # reserve stale work. Cancellation before this point writes no lease.
        with self.r.db() as db:
            db.execute('PRAGMA busy_timeout=250')
            try:db.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as error:
                if 'locked' not in str(error).lower() and 'busy' not in str(error).lower():raise
                return False
            if db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0]!=policy_snapshot:return False
            if self.n.maintenance or self.n.keyword_busy:return False
            now=time.time()
            if not db.execute("""SELECT 1 FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 AND g.last_seen>?
                WHERE a.id=? AND a.revision=? AND json_extract(n.payload,'$.revision')=a.revision
                AND json_type(n.payload,'$.capture_kind') IS NOT NULL
                AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording'))
                AND (? OR coalesce(json_extract(n.payload,'$.media_type'),'video')='video')
                AND NOT EXISTS(SELECT 1 FROM source_acquisition_failures f WHERE f.agent_id=n.agent_id
                    AND f.asset_id=a.id AND f.revision=a.revision AND f.next_attempt>?)""",
                (now-45,asset,revision,policy.include_screen_media,
                 policy.mode!='understanding' and not frontier_only and (policy.include_images or bool(policy.asset_ids)),now)).fetchone():return False
            if frontier_only and db.execute("""SELECT 1 FROM media_analysis WHERE asset_id=? AND revision=? AND state IN ('queued','sampling','running','cancelled')
                UNION ALL SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
                UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped' LIMIT 1""",
                (asset,revision,asset,revision,asset,revision)).fetchone():return False
            if not db.execute('''INSERT INTO indexing_progress VALUES(?,?,"starting",1,?,NULL,NULL,?)
                ON CONFLICT(asset_id,revision) DO UPDATE SET state="starting",attempts=attempts+1,updated=excluded.updated
                WHERE indexing_progress.state="retry_pending" AND indexing_progress.attempts<3
                AND indexing_progress.next_attempt<=?''',(asset,revision,now+60,now,now)).rowcount:return False
        self.n.retrieval.governor.background_started()
        try:
            job=await self.n.analyze(asset,purpose='perception' if policy.mode=='perception' else 'understanding',expected_revision=revision)
            state='indexed' if job['state']=='completed' else 'queued'
            with self.r.db() as db:db.execute('UPDATE indexing_progress SET state=?,job_key=?,error=NULL,updated=? WHERE asset_id=? AND revision=?',(state,job['key'],time.time(),asset,revision))
        except Exception:
            with self.r.db() as db:db.execute('UPDATE indexing_progress SET state=CASE WHEN attempts>=3 THEN "failed" ELSE "retry_pending" END,error="Source or local model unavailable",next_attempt=?,updated=? WHERE asset_id=? AND revision=?',(time.time()+60,time.time(),asset,revision))

        return True

    async def run(self):
        with self.r.db() as db:
            db.execute('UPDATE indexing_progress SET state="retry_pending" WHERE state="starting"')
            db.execute('UPDATE semantic_enrichment SET state="retry_pending" WHERE state="starting"')
        relationships=asyncio.create_task(self.relationship_loop()) if self.n.pipeline_enabled else None
        editorial=asyncio.create_task(self.editorial_loop()) if self.n.pipeline_enabled else None
        posters=asyncio.create_task(self.poster_loop()) if self.n.pipeline_enabled else None
        coverage=asyncio.create_task(self.coverage_loop()) if self.n.pipeline_enabled else None
        try:
            while True:
                try:await self.step()
                except asyncio.CancelledError:raise
                except Exception:logging.getLogger(__name__).warning('Indexing admission pending',exc_info=True)
                await asyncio.sleep(2)
        finally:
            background=[task for task in (relationships,editorial,posters,coverage) if task is not None]
            for task in background:task.cancel()
            if background:await asyncio.gather(*background,return_exceptions=True)

def install(app,indexer,require_auth):
    @app.get('/api/media/index/manifest/{asset_id}')
    def manifest(req:Request,asset_id:str):
        require_auth(req)
        with indexer.r.db() as db:policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
        rows=indexer.manifest_page(policy,asset_id)
        if not rows:raise HTTPException(404,'Current scoped video not found')
        return rows[0]

    @app.get('/api/media/index/manifest')
    def manifest_summary(req:Request):
        require_auth(req)
        with indexer.r.db() as db:
            policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            scope=indexer.lifecycle_scope(policy.model_dump())
            q,args=indexer.depth.eligible(policy,online=False)
            total=db.execute("SELECT count(*) FROM ("+q+")",args).fetchone()[0]
            row=db.execute("SELECT count(*),min(m.checked),max(m.checked) FROM ("+q+") e JOIN intelligence_manifest m ON m.asset_id=e.id AND m.revision=e.revision AND m.scope=?",args+[scope]).fetchone()
            cursor=db.execute('SELECT scope,cycles FROM manifest_cursor WHERE id=1').fetchone()
        return {'eligible':total,'reconciled':row[0],'oldest_check':row[1],'newest_check':row[2],
            'cycles':cursor[1] if cursor[0]==scope else 0,'basis':'revision-bound snapshots; not complete intelligence'}

    @app.get('/api/media/index/performance')
    def performance(req:Request):
        require_auth(req)
        # Bound receipt-store lock waits without hiding unexpected SQL errors.
        try:
            with indexer.r.db() as db:
                db.execute('PRAGMA busy_timeout=250')
                rows=db.execute("SELECT images,jobs,forward_passes,elapsed_ms FROM visual_batch_receipts WHERE created>? ORDER BY created DESC LIMIT 1000",(time.time()-3600,)).fetchall()
        except sqlite3.OperationalError as error:
            if 'locked' not in str(error).lower() and 'busy' not in str(error).lower():raise
            rows=None
        try:demand=indexer.n.demand_metrics() if rows is not None else {'state':'busy'}
        except sqlite3.OperationalError as error:
            if 'locked' not in str(error).lower() and 'busy' not in str(error).lower():raise
            demand={'state':'busy'}
        # Read-only, aggregate PhotoKit broker observability. Never expose owner,
        # asset, local identifier or source response credentials in telemetry.
        clock=time.monotonic()
        broker=getattr(indexer.n,'thumbnails',None)
        thumbnail={'state':'unavailable'}
        if broker is not None:
            with broker.lock:
                entries=list(broker.requests.values())
                thumbnail={'state':'available','queued':sum(x.state=='queued' for x in entries),
                    'claimed':sum(x.state=='claimed' for x in entries),
                    'expired_claims':sum(x.state=='claimed' and x.lease_until<=clock for x in entries),
                    'stale_queued':sum(x.state=='queued' and clock-x.created>240 for x in entries),
                    'cached_images':len(broker.images),'negative_cache_entries':len(broker.misses),
                    'max_pending':broker.max_pending,
                    'claim_calls_since_restart':broker.claim_calls,
                    'items_claimed_since_restart':broker.items_claimed,
                    'last_claim_age_seconds':max(0,round(clock-broker.claim_last_at)) if broker.claim_last_at is not None else None,
                    'measurement':'in-memory broker aggregate; no source bytes or physical network traffic'}
        prepared=getattr(indexer.n,'prepared',None)
        poster_recovery={'state':'disabled'}
        if prepared is not None and prepared.budget:
            try:
                with prepared.db() as cache:
                    counts=dict(cache.execute("SELECT state,count(*) FROM prepared WHERE kind='poster' GROUP BY state"))
                    recovered,latest=cache.execute('SELECT count(*),max(recovered) FROM prepared_poster_legacy_recovery').fetchone()
                poster_recovery={'state':'available','poster_states':counts,'legacy_recovered':recovered,
                    'last_recovery_age_seconds':max(0,round(time.time()-latest)) if latest else None,
                    'measurement':'retry records are historical; blocked does not prove current iCloud unavailability'}
            except sqlite3.OperationalError as error:
                if 'locked' not in str(error).lower() and 'busy' not in str(error).lower():raise
                poster_recovery={'state':'busy'}
        return {'window_seconds':3600,'receipt_telemetry_state':'available' if rows is not None else 'busy',
            'receipts':len(rows) if rows is not None else None,'images':sum(r[0] for r in rows) if rows is not None else None,'jobs':sum(r[1] for r in rows) if rows is not None else None,
            'coalesced_requests':sum(r[1]>1 for r in rows) if rows is not None else None,'forward_passes':sum(r[2] for r in rows) if rows is not None else None,
            'mean_request_ms':sum(r[3] for r in rows)/len(rows) if rows else None,
            'host_health':indexer.n.perception.host_health,'active_batch_limit':indexer.n.perception.admission_limit(),
            'demand':demand,
            'maintenance':indexer.n.maintenance,'prepared_captions':dict(indexer.prepared_captions.metrics),
            'prepared_posters':dict(indexer.prepared_posters.metrics),
            'prepared_poster_descriptions':dict(indexer.prepared_poster_descriptions.metrics),
            'prepared_summaries':dict(indexer.summary_backfill_metrics),
            'recovery_graph':dict(indexer.recovery_metrics),
            'discovery_frontier':dict(indexer.frontier_metrics),'coverage_measurement':dict(indexer.coverage_metrics),
            'thumbnail_broker':thumbnail,'poster_recovery':poster_recovery}

    @app.post('/api/media/index/prepared-captions/activation')
    def prepared_caption_activation(req:Request,enabled:bool,qualification:str|None=None):
        require_auth(req)
        try:return indexer.prepared_captions.activate(enabled,qualification)
        except (ValueError,OSError,RuntimeError):raise HTTPException(409,'Prepared caption activation unavailable')

    @app.post('/api/media/index/prepared-posters/activation')
    def prepared_poster_activation(req:Request,enabled:bool,space_digest:str|None=None):
        require_auth(req)
        try:return indexer.prepared_posters.activate(enabled,space_digest)
        except (ValueError,OSError,RuntimeError):raise HTTPException(409,'Prepared poster activation unavailable')

    @app.post('/api/media/index/prepared-poster-descriptions/activation')
    def prepared_poster_description_activation(req:Request,enabled:bool,qualification:str|None=None):
        require_auth(req)
        try:return indexer.prepared_poster_descriptions.activate(enabled,qualification)
        except (ValueError,OSError,RuntimeError):raise HTTPException(409,'Prepared poster description activation unavailable')

    @app.post('/api/media/index/maintenance')
    def maintenance(req:Request,enabled:bool):
        require_auth(req)
        indexer.n.maintenance=enabled
        return {'maintenance':enabled,'active_batches':len(indexer.n.active_batches),'keyword_busy':indexer.n.keyword_busy,
            'note':'Only native analysis admission paused; explicit playback and other independent operations have separate lifecycle checks.'}

    @app.post('/api/media/index/historical-semantics/activate')
    def activate_historical_semantics(req:Request):
        require_auth(req)
        if os.getenv('MEDIA_HISTORICAL_SHORT_SEMANTICS','0')!='1':raise HTTPException(409,'Historical semantic projection is not configured')
        with indexer.r.db() as db:
            db.execute("INSERT OR REPLACE INTO retrieval_metadata VALUES('historical_short_semantics_v1','enabled')")
        return {'enabled':True,'basis':'validated historical sampled evidence; no new model inference'}

    @app.get('/api/media/index/layers')
    def layers(req:Request):
        require_auth(req)
        with indexer.r.db() as db:
            policy=IndexingPolicy.model_validate_json(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            query,args=indexer.depth.eligible(policy,online=False)
            total=db.execute('SELECT count(*) FROM ('+query+')',args).fetchone()[0]
            rows=db.execute("""WITH eligible AS ("""+query+""")
                SELECT CASE
                    WHEN r.level='L0' AND json_extract(r.payload,'$.predicate')='sampled_video_description' THEN 'L0'
                    WHEN r.level='L1' AND json_extract(r.payload,'$.predicate')='sampled_interval_description' THEN 'L1'
                    WHEN r.level='L2' AND json_extract(r.payload,'$.predicate')='sampled_visual_change' THEN 'L2'
                    WHEN r.level='L3' AND r.id LIKE '%:visual:%' THEN 'L3_visual'
                    WHEN r.level='L3' AND json_extract(r.payload,'$.predicate')='visible_frame_description' THEN 'L3_text'
                    ELSE 'other' END AS kind,count(distinct r.asset_id),count(*)
                FROM retrieval_records r JOIN eligible e ON e.id=r.asset_id AND e.revision=r.revision
                WHERE r.vector IS NOT NULL GROUP BY kind""",args).fetchall()
            counts={k:(a,v) for k,a,v in rows}
            target=(total*80+99)//100
            return {'eligible_videos':total,'target_assets':target,'target_percent':80,
                'basis':'current revision evidence presence, not continuous action or complete interval coverage',
                'layers':{k:{'assets':counts.get(k,(0,0))[0],'vectors':counts.get(k,(0,0))[1],
                    'remaining_to_target':max(0,target-counts.get(k,(0,0))[0])}
                    for k in ('L0','L1','L2','L3_visual','L3_text')}}

    @app.get('/api/media/index/hydration/{asset_id}')
    def hydrate_detail(req:Request,asset_id:str):
        require_auth(req)
        try:
            from .metadata_proposals import hydration_status
        except ImportError:
            from metadata_proposals import hydration_status
        with indexer.r.db() as db:
            row=db.execute("""SELECT a.revision,n.payload FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                WHERE a.id=? AND json_extract(n.payload,'$.revision')=a.revision
                AND json_extract(n.payload,'$.media_type')='video' ORDER BY g.last_seen DESC LIMIT 1""",(asset_id,)).fetchone()
            if not row:raise HTTPException(404,'Current authorized video not found')
            revision,raw=row
            source=json.loads(raw)
            context=sampled_context(db,asset_id,revision)
            fields=hydration_status(db,asset_id,revision,context)
            timeline=indexer.depth.detail(db,asset_id,revision,float(source.get('duration') or 0))
            fields['fields']['temporal_window_vectors']='available' if timeline and all(w[k]['state']=='completed' for w in timeline for k in ('perception','understanding')) else 'pending_or_blocked'
            fields['field_gaps']=[k for k,v in fields['fields'].items() if v not in ('available','sampled','no_pending_vectors')]
            return {'asset_id':asset_id,'revision':revision,'duration':source.get('duration'),'context':context,'hydration':fields,'windows':timeline,'coverage':'sampled evidence only; no fabricated missing values'}
    @app.post('/api/media/index/retry')
    def retry(req:Request,body:RetryIndexing):
        require_auth(req)
        try:
            for asset in body.asset_ids:indexer.r.get(asset)
        except ValueError:raise HTTPException(422,'Unknown asset')
        marks=','.join('?' for _ in body.asset_ids)
        with indexer.r.db() as db:
            db.execute('DELETE FROM source_acquisition_failures WHERE asset_id IN ('+marks+')',body.asset_ids)
            for table in ('indexing_progress','semantic_enrichment','temporal_depth_jobs'):
                db.execute('UPDATE '+table+' SET state="retry_pending",attempts=0,next_attempt=0 WHERE asset_id IN ('+marks+') AND state IN ("failed","retry_pending")',body.asset_ids)
        return indexer.status()
    @app.post('/api/media/index/policy')
    def configure(req:Request,body:IndexingPolicy):
        require_auth(req)
        try:return indexer.configure(body)
        except ValueError as error:raise HTTPException(422,str(error))
