"""Durable revision-bound temporal hydration. No claims of continuous observation."""
import math
import time
import asyncio
import threading
import sqlite3
import json
from array import array
try:
    from .media_intelligence import Observation
    from .native_reference import acquisition_retry_at
    from .prepared_media import PreviewAdmissionDeferred
except ImportError:
    from media_intelligence import Observation
    from native_reference import acquisition_retry_at
    from prepared_media import PreviewAdmissionDeferred

def windows(duration):
    if not math.isfinite(duration) or duration<=0:return []
    count=math.ceil(duration/20)
    return [(duration*i/count,duration*(i+1)/count) for i in range(count)]

class TemporalDepth:
    def __init__(self,native):
        self.n=native
        self.r=native.r
        self._reuse_cursor=''
        self._reuse_after=0.
        self._reuse_lock=threading.Lock()
        self._semantic_cursor=''
        self._semantic_after=0.
        self._semantic_lock=threading.Lock()
        self._projection_cursor=''
        with self.r.db() as db:
            db.executescript("""
CREATE TABLE IF NOT EXISTS temporal_depth_jobs(asset_id TEXT,revision TEXT,slot INTEGER,kind TEXT,state TEXT,attempts INTEGER,job_key TEXT,next_attempt REAL,PRIMARY KEY(asset_id,revision,slot,kind));
CREATE INDEX IF NOT EXISTS temporal_depth_pending ON temporal_depth_jobs(state,slot,asset_id);
CREATE TABLE IF NOT EXISTS indexing_lane(id INTEGER PRIMARY KEY CHECK(id=1),turn INTEGER);
INSERT OR IGNORE INTO indexing_lane VALUES(1,0);
""")
            db.execute("UPDATE temporal_depth_jobs SET state='retry_pending' WHERE state='starting'")

    def eligible(self,policy,online=True):
        query="""SELECT DISTINCT a.id,a.revision,CAST(json_extract(n.payload,'$.duration') AS REAL) AS duration
        FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        WHERE json_extract(n.payload,'$.revision')=a.revision AND json_extract(n.payload,'$.media_type')='video'
        AND CAST(json_extract(n.payload,'$.duration') AS REAL)>0"""
        args=[]
        if online:
            now=time.time()
            query+=" AND g.last_seen>? AND NOT EXISTS(SELECT 1 FROM source_acquisition_failures f WHERE f.agent_id=n.agent_id AND f.asset_id=a.id AND f.revision=a.revision AND f.next_attempt>?)"
            args.extend((now-45,now))
        if not policy.include_screen_media:query+=" AND coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording')"
        if policy.asset_ids:query+=' AND a.id IN ('+','.join('?' for _ in policy.asset_ids)+')';args.extend(policy.asset_ids)
        return query,args

    def summary(self,db,policy):
        query,args=self.eligible(policy,online=False)
        rows=db.execute("""WITH eligible AS ("""+query+"""), jobs AS (
            SELECT d.asset_id,d.revision,count(*) AS total,
            sum(CASE WHEN d.state='completed' THEN 1 ELSE 0 END) AS done,
            sum(CASE WHEN d.state IN ('failed','stopped','review_required') THEN 1 ELSE 0 END) AS blocked
            FROM temporal_depth_jobs d JOIN eligible e ON e.id=d.asset_id AND e.revision=d.revision
            GROUP BY d.asset_id,d.revision)
            SELECT e.duration,coalesce(j.total,0),coalesce(j.done,0),coalesce(j.blocked,0)
            FROM eligible e LEFT JOIN jobs j ON j.asset_id=e.id AND j.revision=e.revision""",args)
        result={'videos':0,'videos_complete':0,'videos_started':0,'videos_blocked':0,'expected_jobs':0,'completed_jobs':0,'blocked_jobs':0}
        for duration,total,done,blocked in rows:
            expected=2*math.ceil(duration/20)
            result['videos']+=1
            result['videos_started']+=bool(total)
            result['videos_complete']+=done==expected and total==expected
            result['videos_blocked']+=bool(blocked)
            result['expected_jobs']+=expected
            result['completed_jobs']+=done
            result['blocked_jobs']+=blocked
        return {**result,'enabled':policy.temporal_depth,'window_seconds_max':20,'samples_per_job':3,'coverage':'sampled_windows_not_continuous'}

    def detail(self,db,asset,revision,duration):
        records={(slot,kind):{'state':state,'analysis_key':key,'attempts':attempts}
                 for slot,kind,state,key,attempts in db.execute("SELECT slot,kind,state,job_key,attempts FROM temporal_depth_jobs WHERE asset_id=? AND revision=?",(asset,revision))}
        result=[]
        for slot,(start,end) in enumerate(windows(duration)):
            result.append({'slot':slot,'start':start,'end':end,**{kind:records.get((slot,kind),{'state':'pending','analysis_key':None,'attempts':0}) for kind in ('perception','understanding')}})
        return result

    def reconcile(self,db):
        for asset,rev,slot,kind,key,error in db.execute("""SELECT d.asset_id,d.revision,d.slot,d.kind,m.key,m.error
            FROM temporal_depth_jobs d JOIN media_analysis m ON m.key=d.job_key AND m.asset_id=d.asset_id AND m.revision=d.revision
            JOIN media_assets a ON a.id=d.asset_id AND a.revision=d.revision
            WHERE d.state='failed' AND m.state='error' LIMIT 64""").fetchall():
            retry_at=acquisition_retry_at(db,key,error,time.time())
            if retry_at is not None:
                db.execute("UPDATE temporal_depth_jobs SET state='retry_pending',attempts=min(2,max(0,attempts-1)),next_attempt=? WHERE asset_id=? AND revision=? AND slot=? AND kind=? AND state='failed'",(retry_at,asset,rev,slot,kind))
        rows=db.execute("""SELECT d.asset_id,d.revision,d.slot,d.kind,m.state,m.key,m.error FROM temporal_depth_jobs d JOIN media_analysis m ON m.key=d.job_key WHERE d.state IN ('queued','review_required')""").fetchall()
        for asset,rev,slot,kind,state,key,error in rows:
            if state=='completed' and key not in self.n.active_batches:
                counts=dict(db.execute("""SELECT CASE WHEN r.id LIKE ? THEN 'visual' ELSE json_extract(r.payload,'$.predicate') END,count(*)
                    FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.asset_id=? AND r.revision=? AND r.vector IS NOT NULL AND coalesce(c.active,1)=1
                    AND substr(r.id,1,65)=? GROUP BY 1""",(key+':visual:%',asset,rev,key+':')).fetchall())
                complete=counts.get('visual',0)>=3 if kind=='perception' else counts.get('sampled_interval_description',0)>=1 and counts.get('visible_frame_description',0)>=3
                db.execute("UPDATE temporal_depth_jobs SET state=? WHERE asset_id=? AND revision=? AND slot=? AND kind=? AND state!=?",('completed' if complete else 'review_required',asset,rev,slot,kind,'completed' if complete else 'review_required'))
            elif state=='error' and (retry_at:=acquisition_retry_at(db,key,error,time.time())) is not None:
                db.execute("UPDATE temporal_depth_jobs SET state='retry_pending',attempts=max(0,attempts-1),next_attempt=? WHERE asset_id=? AND revision=? AND slot=? AND kind=?",(retry_at,asset,rev,slot,kind))
            elif state in ('error','cancelled','interrupted'):
                db.execute("UPDATE temporal_depth_jobs SET state=CASE WHEN ?='cancelled' THEN 'stopped' WHEN attempts>=3 THEN 'failed' ELSE 'retry_pending' END,next_attempt=? WHERE asset_id=? AND revision=? AND slot=? AND kind=?",(state,time.time()+60,asset,rev,slot,kind))

    def reuse_full_window_visual(self,policy,limit=64,asset_ids=None):
        """Reuse exact whole-source baseline or consented completed samples for the sole <=20s window.

        Only current, authorized, active, same-space vectors qualify. Existing
        operator stops, leased jobs and historical evidence are never replaced.
        The temporal row links the original analysis instead of duplicating vectors.
        """
        if not policy.temporal_depth or policy.mode!='perception':return 0
        scope,args=self.eligible(policy,online=False)
        if asset_ids is not None:
            if not asset_ids:return 0
            if len(asset_ids)>128:raise ValueError('reuse page exceeds 128 assets')
            scope+=' AND a.id IN ('+','.join('?' for _ in asset_ids)+')'
            args.extend(asset_ids)
        with self.r.db() as db:
            db.execute('PRAGMA busy_timeout=10000')
            db.execute('BEGIN IMMEDIATE')
            rows=db.execute("""WITH eligible AS ("""+scope+""")
                SELECT e.id,e.revision,min(m.key) FROM eligible e
                JOIN media_analysis m ON m.asset_id=e.id AND m.revision=e.revision AND m.state='completed'
                LEFT JOIN indexing_progress p ON p.asset_id=e.id AND p.revision=e.revision AND p.state='indexed' AND p.job_key=m.key
                JOIN native_jobs j ON j.key=m.key
                JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                JOIN native_assets n ON n.asset_id=e.id AND n.agent_id=j.agent_id
                LEFT JOIN temporal_depth_jobs d ON d.asset_id=e.id AND d.revision=e.revision AND d.slot=0 AND d.kind='perception'
                WHERE e.duration<=20 AND json_extract(j.payload,'$.duration')=e.duration
                AND n.local_id=json_extract(j.payload,'$.local_identifier') AND json_extract(n.payload,'$.revision')=e.revision
                AND json_extract(j.payload,'$.purpose')='perception'
                AND json_extract(m.result,'$.purpose')='direct_perception'
                AND json_extract(j.payload,'$.sampling.representation')='fast'
                AND json_extract(j.payload,'$.sampling.max_edge')=768
                AND json_extract(j.payload,'$.sampling.max_frames')=3
                AND json_array_length(j.payload,'$.sampling.fractions')=3
                AND abs(json_extract(j.payload,'$.sampling.fractions[0]')-.14)<1e-9
                AND abs(json_extract(j.payload,'$.sampling.fractions[1]')-.50)<1e-9
                AND abs(json_extract(j.payload,'$.sampling.fractions[2]')-.84)<1e-9
                AND ((p.job_key=m.key AND coalesce(json_extract(j.payload,'$.sampling.network_access'),0)=0)
                    OR (json_extract(j.payload,'$.sampling.network_access')=1
                        AND json_extract(j.payload,'$.sampling.user_network_retry')='v1'
                        AND json_type(j.payload,'$.network_retry_expires') IN ('integer','real')
                        AND json_extract(j.payload,'$.network_retry_expires')>=m.updated
                        AND json_extract(j.payload,'$.network_retry_expires')<1e12))
                AND coalesce(json_extract(j.payload,'$.sampling.browser_only'),0)=0
                AND json_extract(j.payload,'$.sampling.window_start') IS NULL
                AND json_extract(j.payload,'$.sampling.window_end') IS NULL
                AND json_extract(j.payload,'$.sampling.temporal_depth') IS NULL
                AND json_extract(j.payload,'$.sampling.video_sequence') IS NULL
                AND (d.asset_id IS NULL OR (d.state='pending' AND d.job_key IS NULL))
                AND (SELECT count(*) FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                    WHERE r.asset_id=e.id AND r.revision=e.revision AND r.vector IS NOT NULL AND r.level='L3'
                    AND r.id IN (m.key||':visual:0',m.key||':visual:1',m.key||':visual:2')
                    AND coalesce(c.active,1)=1
                    AND json_extract(r.space,'$.model')=json_extract(j.payload,'$.space.model')
                    AND json_type(r.space)='object' AND json_type(m.result,'$.space')='object'
                    AND (SELECT count(*) FROM json_each(r.space))=(SELECT count(*) FROM json_each(m.result,'$.space'))
                    AND NOT EXISTS(SELECT 1 FROM json_each(r.space) x WHERE NOT EXISTS(
                        SELECT 1 FROM json_each(m.result,'$.space') y WHERE x.key=y.key AND x.type=y.type AND x.value IS y.value))
                    AND (SELECT count(*) FROM json_each(r.space))=(SELECT count(*) FROM json_each(j.payload,'$.space'))
                    AND NOT EXISTS(SELECT 1 FROM json_each(r.space) x WHERE NOT EXISTS(
                        SELECT 1 FROM json_each(j.payload,'$.space') y WHERE x.key=y.key AND x.type=y.type AND x.value IS y.value)))=3
                GROUP BY e.id,e.revision ORDER BY e.id LIMIT ?""",args+[min(128,max(1,int(limit)))]).fetchall()
            for asset,rev,key in rows:
                db.execute("""INSERT INTO temporal_depth_jobs VALUES(?,?,0,'perception','completed',0,?,0)
                    ON CONFLICT(asset_id,revision,slot,kind) DO UPDATE SET state='completed',job_key=excluded.job_key
                    WHERE temporal_depth_jobs.state='pending' AND temporal_depth_jobs.job_key IS NULL""",(asset,rev,key))
                db.execute("INSERT OR IGNORE INTO temporal_depth_jobs VALUES(?,?,0,'understanding','pending',0,NULL,0)",(asset,rev))
            return len(rows)

    def reconcile_visual_reuse_page(self,policy):
        """Bounded keyset sweep of indexed current revisions; no full-library write lock."""
        if not policy.enabled or not policy.temporal_depth or policy.mode!='perception':return 0
        if not self._reuse_lock.acquire(blocking=False):return 0
        try:
            if time.monotonic()<self._reuse_after:return 0
            with self.r.db() as db:
                ids=[r[0] for r in db.execute("""SELECT a.id FROM media_assets a WHERE a.id>? AND (
                    EXISTS(SELECT 1 FROM indexing_progress p WHERE p.asset_id=a.id AND p.revision=a.revision AND p.state='indexed')
                    OR EXISTS(SELECT 1 FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                        WHERE m.asset_id=a.id AND m.revision=a.revision AND m.state='completed'
                        AND json_extract(j.payload,'$.sampling.network_access')=1
                        AND json_extract(j.payload,'$.sampling.user_network_retry')='v1'))
                    ORDER BY a.id LIMIT 128""",
                    (self._reuse_cursor,)).fetchall()]
            if not ids:
                self._reuse_cursor=''
                self._reuse_after=time.monotonic()+60
                return 0
            count=self.reuse_full_window_visual(policy,limit=128,asset_ids=ids)
            self._reuse_cursor=ids[-1]
            return count
        finally:self._reuse_lock.release()

    def _project_short_semantic(self,db,asset,rev,key,duration,raw_job,raw_report):
        """One derived interval scope; the historical report remains immutable."""
        if key in self.n.active_batches:return False
        identity=key+':short-interval-v1'
        if db.execute("SELECT 1 FROM short_semantic_projections WHERE id=?",(identity,)).fetchone():return False
        if db.execute("SELECT 1 FROM retrieval_records WHERE id=?",(identity,)).fetchone():return False
        if db.execute("SELECT 1 FROM context_nodes WHERE node_id=? AND active=0",(identity,)).fetchone():return False
        try:
            job=json.loads(raw_job);report=json.loads(raw_report);sampling=job['sampling']
            if not (0<duration<=20 and job['duration']==duration and job['asset_id']==asset and job['revision']==rev
                    and job['purpose']=='understanding' and sampling.get('representation')=='fast'
                    and sampling.get('max_edge')==768 and sampling.get('max_frames')==3
                    and sampling.get('fractions')==[.14,.50,.84] and not sampling.get('network_access')
                    and not any(sampling.get(k) for k in ('temporal_depth','browser_only','shared_short_semantics','video_sequence'))
                    and report['asset_id']==asset and report['revision']==rev and report['sampling']==sampling
                    and report.get('frame_observation_count')==3):return False
            obs=[Observation.model_validate(o) for o in report['observations']]
            if not 4<=len(obs)<=5:return False
            root=obs[0];frames=obs[1:4]
            if root.level!='L0' or root.predicate!='sampled_video_description':return False
            if len(obs)==5 and (obs[4].level!='L2' or obs[4].predicate!='sampled_visual_change'):return False
            producer=job['model']+':'+job['digest']
            for o in [root,*frames]:
                if (o.asset_id,o.content_revision,o.analysis_key,o.representation,o.representation_revision,o.epistemic_state,o.coverage,o.producer)!=(asset,rev,key,'fast',rev,'inferred','sampled_frames',producer):return False
                if not o.value.strip() or any(len(h)!=71 or not h.startswith('sha256:') or any(c not in '0123456789abcdef' for c in h[7:]) for h in o.evidence_ids):return False
            stamps=[o.start_seconds for o in frames]
            if not stamps[0]<stamps[1]<stamps[2]<=duration+.2:return False
            if (root.start_seconds,root.end_seconds)!=(stamps[0],stamps[-1]):return False
            if len(root.evidence_ids)!=3:return False
            for i,o in enumerate(frames):
                if o.level!='L3' or o.predicate!='visible_frame_description' or o.end_seconds!=o.start_seconds or o.evidence_ids!=[root.evidence_ids[i]] or abs(o.start_seconds-duration*sampling['fractions'][i])>1:return False
            inputs=[];space=None;vector=None
            for i,o in enumerate([root,*frames]):
                record_id=key+':'+str(i)
                row=db.execute("""SELECT r.payload,r.space,r.vector FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                    WHERE r.id=? AND r.asset_id=? AND r.revision=? AND r.provider='apple_photos'
                    AND r.level=? AND r.vector IS NOT NULL AND coalesce(c.active,1)=1""",(record_id,asset,rev,o.level)).fetchone()
                if not row or Observation.model_validate_json(row[0])!=o:return False
                descriptor=json.loads(row[1])
                dims=descriptor.get('dimensions')
                if descriptor.get('modality')!='text' or descriptor.get('normalization')!='l2' or descriptor.get('version')!=1 or not descriptor.get('model') or not descriptor.get('digest') or type(dims) is not int or not 1<=dims<=4096:return False
                v=array('f');v.frombytes(row[2])
                if len(v)!=dims or any(not math.isfinite(x) for x in v) or abs(math.sqrt(sum(x*x for x in v))-1)>.001:return False
                if i==0:space=row[1];vector=list(v)
                elif row[1]!=space:return False
                inputs.append({'id':record_id,'payload':row[0],'space':row[1]})
            projection=root.model_copy(update={'level':'L1','predicate':'sampled_interval_description'})
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):return False
        # The outer write transaction holds the exact authorization and source revision.
        self.n.retrieval._write(db,identity,asset,rev,space,'L1','apple_photos',projection.model_dump(),vector)
        db.execute("INSERT INTO short_semantic_projections VALUES(?,?,?,?,?,'active',?)",(identity,asset,rev,key,json.dumps(inputs),time.time()))
        if not self.n.retrieval.short_projection_valid(db,identity):raise ValueError('Historical projection failed lineage verification')
        db.execute("""INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','completed',0,?,0)
            ON CONFLICT(asset_id,revision,slot,kind) DO UPDATE SET state='completed',job_key=excluded.job_key
            WHERE temporal_depth_jobs.state='pending' AND temporal_depth_jobs.job_key IS NULL""",(asset,rev,key))
        db.execute("INSERT OR IGNORE INTO temporal_depth_jobs VALUES(?,?,0,'perception','pending',0,NULL,0)",(asset,rev))
        return True

    def reconcile_historical_semantics(self,policy,limit=32):
        """Bounded, revision-safe recovery and invalidation; no model or Photos calls."""
        if not policy.enabled or not policy.temporal_depth or not policy.semantic_enrichment or policy.mode!='perception':return 0
        if not self._semantic_lock.acquire(blocking=False):return 0
        try:
            with self.r.db() as db:
                db.execute('PRAGMA busy_timeout=10000')
                db.execute('BEGIN IMMEDIATE')
                prior=db.execute("SELECT id,asset_id,revision,origin_key FROM short_semantic_projections WHERE state='active' AND id>? ORDER BY id LIMIT 32",(self._projection_cursor,)).fetchall()
                for identity,asset,rev,key in prior:
                    if self.n.retrieval.short_projection_valid(db,identity):continue
                    self.n.retrieval._deactivate(db,identity)
                    db.execute("UPDATE short_semantic_projections SET state='invalidated' WHERE id=?",(identity,))
                    db.execute("UPDATE temporal_depth_jobs SET state='review_required' WHERE asset_id=? AND revision=? AND slot=0 AND kind='understanding' AND job_key=? AND state='completed'",(asset,rev,key))
                self._projection_cursor=prior[-1][0] if prior else ''
                if time.monotonic()<self._semantic_after:return 0
                scope,args=self.eligible(policy,online=False)
                rows=db.execute("""WITH eligible AS ("""+scope+""")
                    SELECT DISTINCT e.id,e.revision,m.key,e.duration,j.payload,m.result FROM eligible e
                    JOIN media_analysis m ON m.asset_id=e.id AND m.revision=e.revision AND m.state='completed'
                    JOIN native_jobs j ON j.key=m.key JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                    JOIN native_assets n ON n.asset_id=e.id AND n.agent_id=j.agent_id
                    LEFT JOIN temporal_depth_jobs t ON t.asset_id=e.id AND t.revision=e.revision AND t.kind='understanding' AND t.slot=0
                    LEFT JOIN semantic_enrichment se ON se.asset_id=e.id AND se.revision=e.revision
                    WHERE e.duration<=20 AND m.key>? AND n.local_id=json_extract(j.payload,'$.local_identifier')
                    AND json_extract(n.payload,'$.revision')=e.revision
                    AND json_extract(j.payload,'$.purpose')='understanding'
                    AND json_extract(j.payload,'$.sampling.temporal_depth') IS NULL
                    AND json_extract(j.payload,'$.sampling.shared_short_semantics') IS NULL
                    AND json_extract(m.result,'$.frame_observation_count')=3
                    AND (t.asset_id IS NULL OR (t.state='pending' AND t.job_key IS NULL))
                    AND coalesce(se.state,'')!='stopped'
                    AND NOT EXISTS(SELECT 1 FROM short_semantic_projections p WHERE p.origin_key=m.key)
                    ORDER BY m.key LIMIT ?""",args+[self._semantic_cursor,min(32,max(1,int(limit)))]).fetchall()
                count=0
                for row in rows:
                    # Multiple historical reports for one asset may be in this page.
                    state=db.execute("SELECT state,job_key FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND slot=0 AND kind='understanding'",row[:2]).fetchone()
                    if state and tuple(state)!=('pending',None):continue
                    if self._project_short_semantic(db,*row):count+=1
                self._semantic_cursor=rows[-1][2] if rows else ''
                if not rows:self._semantic_after=time.monotonic()+60
                return count
        finally:self._semantic_lock.release()

    def link_shared_semantic(self,db,asset,rev,key,from_temporal=False):
        """Link the same canonical job to both automatic progress contracts."""
        if not db.execute("""SELECT 1 FROM native_jobs j JOIN media_analysis m ON m.key=j.key
            WHERE j.key=? AND m.asset_id=? AND m.revision=?
            AND json_extract(j.payload,'$.sampling.shared_short_semantics')='v1'""",(key,asset,rev)).fetchone():return False
        if from_temporal:
            db.execute("""INSERT INTO semantic_enrichment VALUES(?,?,'queued',1,?,0)
                ON CONFLICT(asset_id,revision) DO NOTHING""",(asset,rev,key))
        else:
            db.execute("""INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','queued',1,?,0)
                ON CONFLICT(asset_id,revision,slot,kind) DO UPDATE SET state='queued',job_key=excluded.job_key
                WHERE temporal_depth_jobs.state='pending' AND temporal_depth_jobs.job_key IS NULL""",(asset,rev,key))
            db.execute("INSERT OR IGNORE INTO temporal_depth_jobs VALUES(?,?,0,'perception','pending',0,NULL,0)",(asset,rev))
        return True

    def select_candidate(self,policy,kind_filter=None):
        """Reconcile and select off the HTTP event loop; do not reserve a lease."""
        with self.r.db() as db:
            policy_snapshot=db.execute("SELECT payload FROM indexing_policy WHERE id=1").fetchone()[0]
            self.reconcile(db)
            query,args=self.eligible(policy)
            # Independent temporal workers do not require completed catalog baselines.
            # Slot-zero ordering broadens coverage before deeper windows.
            seeds=db.execute("SELECT e.* FROM ("+query+") e WHERE NOT EXISTS(SELECT 1 FROM temporal_depth_jobs d WHERE d.asset_id=e.id AND d.revision=e.revision) ORDER BY e.id LIMIT 16",args).fetchall()
            if seeds:
                db.executemany("INSERT OR IGNORE INTO temporal_depth_jobs VALUES(?,?,?,?,'pending',0,NULL,0)",
                    ((asset,revision,slot,kind) for asset,revision,duration in seeds
                     for slot,_ in enumerate(windows(duration)) for kind in ('perception','understanding')))
        # Release any reconciliation/seed writer lock before ranking the cohort.
        with self.r.db() as db:
            query,args=self.eligible(policy)
            row=db.execute("SELECT d.asset_id,d.revision,d.slot,d.kind,e.duration FROM ("+query+") e JOIN temporal_depth_jobs d ON d.asset_id=e.id AND d.revision=e.revision WHERE (d.state='pending' OR (d.state='retry_pending' AND d.attempts<3 AND d.next_attempt<=?)) AND (? IS NULL OR d.kind=?) ORDER BY d.slot,d.asset_id,d.kind LIMIT 1",args+[time.time(),kind_filter,kind_filter]).fetchone()
            return (tuple(row),policy_snapshot) if row else None

    async def step(self,policy,kind_filter=None):
        # Receipt-backed windows are already acquired; do not ask the original
        # source or reset its retry clock. Reserve the canonical semantic row
        # inside the same transaction as managed-only analysis admission.
        if policy.enabled and policy.temporal_depth and policy.semantic_enrichment and kind_filter in (None,'understanding'):
            with self.r.db() as db:candidate=self.n.managed_temporal_candidate(db)
            if candidate:
                asset,rev,owner,window=candidate
                try:
                    job=await self.n.analyze(asset,purpose='understanding',depth_window=window,
                        expected_owner=owner,expected_revision=rev,managed_samples_only=True)
                    return job['state'] in ('running','completed')
                except (PreviewAdmissionDeferred,ValueError):
                    return False
        if not self.n.pipeline_enabled and kind_filter in (None,'perception'):
            await asyncio.to_thread(self.reconcile_visual_reuse_page,policy)
        selection=asyncio.create_task(asyncio.to_thread(self.select_candidate,policy,kind_filter))
        try:result=await asyncio.shield(selection)
        except asyncio.CancelledError:
            await selection
            raise
        if result is None:return False
        (asset,rev,slot,kind,duration),policy_snapshot=result
        with self.r.db() as db:
            db.execute('PRAGMA busy_timeout=250')
            try:db.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as error:
                if 'locked' not in str(error).lower() and 'busy' not in str(error).lower():raise
                return False
            if self.n.maintenance or self.n.keyword_busy:return False
            if db.execute("SELECT payload FROM indexing_policy WHERE id=1").fetchone()[0]!=policy_snapshot:return False
            now=time.time()
            if not db.execute("""SELECT 1 FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 AND g.last_seen>?
                WHERE a.id=? AND a.revision=? AND json_extract(n.payload,'$.revision')=a.revision
                AND json_extract(n.payload,'$.media_type')='video' AND CAST(json_extract(n.payload,'$.duration') AS REAL)=?
                AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording'))
                AND NOT EXISTS(SELECT 1 FROM source_acquisition_failures f WHERE f.agent_id=n.agent_id
                    AND f.asset_id=a.id AND f.revision=a.revision AND f.next_attempt>?)""",(now-45,asset,rev,duration,policy.include_screen_media,now)).fetchone():return False
            if not db.execute("""UPDATE temporal_depth_jobs SET state='starting',attempts=attempts+1
                WHERE asset_id=? AND revision=? AND slot=? AND kind=? AND
                (state='pending' OR (state='retry_pending' AND attempts<3 AND next_attempt<=?))""",
                (asset,rev,slot,kind,now)).rowcount:return False
        try:
            kwargs={'purpose':kind,'depth_window':windows(duration)[slot],'expected_revision':rev}
            if kind=='understanding' and policy.semantic_enrichment and duration<=20:
                kwargs['shared_semantics']=True
            job=await self.n.analyze(asset,**kwargs)
            with self.r.db() as db:
                db.execute("UPDATE temporal_depth_jobs SET state='queued',job_key=? WHERE asset_id=? AND revision=? AND slot=? AND kind=?",(job['key'],asset,rev,slot,kind))
                if kind=='understanding' and policy.semantic_enrichment:
                    self.link_shared_semantic(db,asset,rev,job['key'],from_temporal=True)
        except Exception:
            with self.r.db() as db:db.execute("UPDATE temporal_depth_jobs SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'retry_pending' END,next_attempt=? WHERE asset_id=? AND revision=? AND slot=? AND kind=?",(time.time()+60,asset,rev,slot,kind))
        return True
