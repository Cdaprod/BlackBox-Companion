"""Bounded gap-driven prepared-frame inference through the existing host service.

No direct source-media read, operator attestation, new grant or public ingest
endpoint. Feature is opt-in by deployment and existing semantic index policy.
"""
import base64
import hashlib
import json
import logging
import math
import os
import time
from collections import OrderedDict, deque
from threading import Lock
try:
    from .frame_caption_admission import Candidate,VERSION,PRODUCER,PROMPT_DIGEST,source,qualification_digest,publish_inferred,active_qualification,ACTIVATION_KEY,matches_prepared
except ImportError:
    from frame_caption_admission import Candidate,VERSION,PRODUCER,PROMPT_DIGEST,source,qualification_digest,publish_inferred,active_qualification,ACTIVATION_KEY,matches_prepared

def caption_timestamp_covered(db,owner,asset,revision,seconds):
    try:
        from .native_intelligence_inspection import caption_timestamp_covered as covered
    except ImportError:
        from native_intelligence_inspection import caption_timestamp_covered as covered
    return covered(db,owner,asset,revision,seconds)

def caption_timestamps_covered(db,owner,asset,revision,seconds):
    try:
        from .native_intelligence_inspection import caption_timestamps_covered as covered
    except ImportError:
        from native_intelligence_inspection import caption_timestamps_covered as covered
    return covered(db,owner,asset,revision,seconds)

def timestamp_conflict(db,asset,revision,seconds):
    # An unattached record is not measured knowledge, but publication still
    # refuses collisions. Isolate that sample rather than poison its cohort.
    return bool(db.execute("""SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.asset_id=? AND r.revision=? AND r.vector IS NOT NULL AND coalesce(c.active,1)=1
        AND json_extract(r.payload,'$.predicate')='visible_frame_description'
        AND abs(json_extract(r.payload,'$.start_seconds')-?)<.001""",(asset,revision,seconds)).fetchone())

class PreparedCaptionWorker:
    def __init__(self,native):
        self.n=native
        self.cursor=('','','')
        self._priority_refs=deque(maxlen=16)
        self._priority_history=OrderedDict()
        self._priority_lock=Lock()
        self.next_attempt=0.
        self.consecutive_host_failures=0
        self.batch_limit=24
        self.successful_batches=0
        self.host_uptime=None
        self.next_recovery_probe=0.
        self.metrics={'runs':0,'published':0,'errors':0,'last':None}

    def configured(self):
        return os.getenv('MEDIA_PREPARED_CAPTION_INFERENCE','0')=='1' and os.getenv('MEDIA_SERIAL_BACKGROUND_MODELS','0')=='1' and self.n.prepared.budget>0

    def enabled(self):
        if not self.configured():return False
        with self.n.r.db() as db:return bool(active_qualification(db))

    def activate(self,enabled,expected=None):
        if not enabled:
            with self.n.r.db() as db:db.execute('DELETE FROM retrieval_metadata WHERE key=?',(ACTIVATION_KEY,))
            return {'enabled':False}
        if not self.configured() or self.n.maintenance:raise ValueError('Caption runtime not commissioned')
        caps=self.n.perception.call('/capabilities').get('captioning')
        if not isinstance(caps,dict) or caps.get('contract')!='independent-frame-caption-v1' or caps.get('producer')!=PRODUCER or caps.get('prompt_digest')!=PROMPT_DIGEST or caps.get('max_frames')!=24 or caps.get('physical_batch')!=12:raise ValueError('Caption service identity changed')
        q=qualification_digest(caps.get('qualification'))
        if expected!=q or caps.get('qualification_digest')!=q:raise ValueError('Expected qualification required')
        with self.n.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
            if not (policy.get('enabled') and policy.get('semantic_enrichment') and policy.get('prepared_media')):raise ValueError('Existing indexing policy does not permit caption inference')
            db.execute('INSERT OR REPLACE INTO retrieval_metadata VALUES(?,?)',(ACTIVATION_KEY,q))
        self.next_attempt=0.
        return {'enabled':True,'qualification_digest':q}

    def observe_host(self,health,now):
        # Compare elapsed host uptime to elapsed local monotonic time.
        # Never treat a busy state, malformed response or clock jitter as
        # recovery. A restart permits one probe, not a cleared failure streak.
        uptime=health.get('uptime_seconds')
        if type(uptime) not in (int,float) or not math.isfinite(uptime) or uptime<0:return False
        if health.get('state')!='ready' or health.get('memory_pressure')!='normal':return False
        prior=self.host_uptime
        self.host_uptime=(float(uptime),now)
        return bool(prior and now>=prior[1] and uptime+5<prior[0]+now-prior[1])

    def recovery_due(self):
        now=time.monotonic()
        if now>=self.next_attempt:return True
        if not self.metrics.get('single_frame_circuit_open') or self.host_uptime is None or now<self.next_recovery_probe:return False
        self.next_recovery_probe=now+30
        if self.n.maintenance or not self.enabled():return False
        try:health=self.n.perception.call('/health')
        except Exception:return False
        if not self.observe_host(health,time.monotonic()):return False
        self.next_attempt=0.
        self.batch_limit=1
        self.metrics['batch_limit']=1
        self.metrics['host_restart_recovery_probes']=self.metrics.get('host_restart_recovery_probes',0)+1
        return True

    def offer_priority(self,asset,owner,revision):
        """One bounded cache-first opportunity per current revision.
        A repeated offer is declined so the native frontier retains a fallback.
        """
        ref=(asset,owner,revision);now=time.monotonic()
        with self._priority_lock:
            if self._priority_history.get(ref,0)>now:return False
            if len(self._priority_refs)>=self._priority_refs.maxlen:return False
            self._priority_refs.append(ref)
            self._priority_history[ref]=now+300
            self._priority_history.move_to_end(ref)
            while len(self._priority_history)>256:self._priority_history.popitem(last=False)
        return True

    def select(self,limit=None):
        if limit is None:limit=self.batch_limit
        if not self.enabled() or type(limit) is not int or not 1<=limit<=24:return [],[]
        n=self.n
        candidates=[];encoded=[];seen=set()
        pages=scanned=0
        # Traverse a bounded number of sparse pages without waiting for the
        # next scheduler cooldown. Include revision in the cursor: multiple
        # cache rows can share an asset/owner while only one is current.
        try:
            with self._priority_lock:
                priority=self._priority_refs.popleft() if self._priority_refs else None
            for page in range(5 if priority else 4):
                targeted=priority is not None and page==0
                with n.prepared.db() as db:
                    db.execute('CREATE INDEX IF NOT EXISTS prepared_caption_scan_v2 ON prepared(kind,state,asset,owner,revision)')
                    if targeted:
                        rows=db.execute("""SELECT asset,owner,revision,data FROM prepared
                            WHERE kind='frames' AND state='ready' AND bytes>0 AND (asset,owner,revision)=(?,?,?)""",priority).fetchall()
                    else:
                        rows=db.execute("""SELECT asset,owner,revision,data FROM prepared
                            WHERE kind='frames' AND state='ready' AND bytes>0 AND (asset,owner,revision)>(?,?,?)
                            ORDER BY asset,owner,revision LIMIT 64""",self.cursor).fetchall()
                pages+=1
                if not rows:
                    if targeted:continue
                    self.cursor=('','','');break
                with n.r.db() as db:
                    for asset,owner,revision,raw in rows:
                        scanned+=1
                        position=self.cursor if targeted else (asset,owner,revision)
                        if asset in seen:
                            self.cursor=position;continue
                        # Avoid decoding stale or revoked derivatives and
                        # competing with already queued deeper inference.
                        current=db.execute("""SELECT 1 FROM media_assets a JOIN native_assets x
                            ON x.asset_id=a.id AND x.agent_id=?
                            JOIN media_agents g ON g.id=x.agent_id AND g.revoked=0
                            WHERE a.id=? AND a.revision=? AND json_extract(x.payload,'$.revision')=a.revision""",
                            (owner,asset,revision)).fetchone()
                        deeper=db.execute("""SELECT 1 FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                            WHERE m.asset_id=? AND m.revision=? AND m.state IN ('queued','sampling','running')
                            AND json_extract(j.payload,'$.purpose')='understanding'""",(asset,revision)).fetchone() if current else None
                        if not current or deeper:
                            self.cursor=position;continue
                        group=[]
                        try:
                            frames=json.loads(raw)
                            if not isinstance(frames,list) or len(frames)!=3:raise ValueError('Prepared frame count')
                            times=[f['seconds'] for f in frames]
                            if any(type(t) not in (int,float) or not math.isfinite(t) or t<0 for t in times) or not times[0]<times[1]<times[2]:raise ValueError('Prepared frame timestamps')
                            covered=caption_timestamps_covered(db,owner,asset,revision,times)
                            for f,already_covered in zip(frames,covered):
                                seconds=f['seconds']
                                if already_covered:continue
                                if timestamp_conflict(db,asset,revision,seconds):
                                    self.metrics["unadmitted_timestamp_conflicts"]=self.metrics.get("unadmitted_timestamp_conflicts",0)+1
                                    continue
                                data=base64.b64decode(f['jpeg'],validate=True)
                                if not 0<len(data)<=300_000:raise ValueError('Prepared frame size')
                                digest=hashlib.sha256(data).hexdigest()
                                identity=hashlib.sha256(json.dumps([VERSION,owner,asset,revision,seconds,digest,PRODUCER,PROMPT_DIGEST],separators=(',',':'),allow_nan=False).encode()).hexdigest()
                                c={'id':identity,'owner':owner,'asset':asset,'revision':revision,'seconds':seconds,
                                    'derivative_sha256':digest,'producer':PRODUCER,'prompt_digest':PROMPT_DIGEST}
                                if not source(db,Candidate.parse({**c,'caption':'A temporary identity validation fixture'})):raise ValueError('Source changed')
                                group.append((c,f['jpeg']))
                        except (ValueError,TypeError,KeyError):
                            self.cursor=position;continue
                        remaining=limit-len(candidates)
                        if len(group)>remaining and candidates:
                            # Leave this row unconsumed for the next batch.
                            return candidates,encoded
                        for c,jpeg in group[:remaining]:
                            candidates.append(c);encoded.append(jpeg)
                        if group:seen.add(asset)
                        if len(group)<=remaining:self.cursor=position
                        if len(candidates)==limit:return candidates,encoded
                if targeted:
                    if candidates:return candidates,encoded
                    continue
                if len(rows)<64:
                    self.cursor=('','','');break
            return candidates,encoded
        finally:
            self.metrics['last_scan']={'pages':pages,'rows':scanned,'selected':len(candidates)}

    def run(self,selection=None):
        """Called off the event loop while the coordinator holds one lane."""
        if not self.enabled() or self.n.maintenance:return False
        if time.monotonic()<self.next_attempt:return False
        self.next_attempt=time.monotonic()+10
        n=self.n
        if os.getenv('MEDIA_SERIAL_BACKGROUND_MODELS','0')!='1':return False
        phase='health';submitted=0
        try:
            health=n.perception.call('/health')
            if health.get('state')!='ready' or health.get('memory_pressure')!='normal':return False
            self.observe_host(health,time.monotonic())
            phase='capabilities'
            caps=n.perception.call('/capabilities').get('captioning')
            if not isinstance(caps,dict) or caps.get('contract')!='independent-frame-caption-v1' or caps.get('producer')!=PRODUCER or caps.get('prompt_digest')!=PROMPT_DIGEST or caps.get('qualification_digest')!=qualification_digest(caps.get('qualification')):return False
            if caps.get('max_frames')!=24 or caps.get('physical_batch')!=12:return False
            phase='selection'
            candidates,frames=self.select() if selection is None else selection
            if not candidates:return False
            # The reservation may have waited for an existing native job.
            # Reject source/evidence changes before sending frames to the host.
            phase='reserved_evidence'
            if len(candidates)!=len(frames):raise ValueError('Reserved cohort mismatch')
            valid=[];encoded=[];discarded=0;discard_reasons={}
            def discard(reason):
                nonlocal discarded
                discarded+=1
                discard_reasons[reason]=discard_reasons.get(reason,0)+1
            with n.r.db() as db:
                if active_qualification(db)!=caps['qualification_digest']:
                    raise ValueError('Caption activation changed')
                for item,frame in zip(candidates,frames):
                    c=Candidate.parse({**item,'caption':'A temporary identity validation fixture'})
                    # A stale individual sample must not poison unrelated
                    # valid evidence in the same reservation. Never send it
                    # to the host; the publisher still revalidates atomically.
                    try:
                        current=source(db,c) and matches_prepared(n,c)
                        if current:
                            current=hashlib.sha256(base64.b64decode(frame,validate=True)).hexdigest()==c.derivative_sha256
                    except (ValueError,TypeError,KeyError,AttributeError):
                        current=False
                    if not current:
                        discard('source_or_derivative_changed');continue
                    covered=caption_timestamp_covered(db,c.owner,c.asset,c.revision,c.seconds)
                    if not covered and timestamp_conflict(db,c.asset,c.revision,c.seconds):
                        self.metrics["unadmitted_timestamp_conflicts"]=self.metrics.get("unadmitted_timestamp_conflicts",0)+1
                        discard('timestamp_conflict');continue
                    if covered:
                        discard('already_covered');continue
                    valid.append(item);encoded.append(frame)
            if discarded:
                self.metrics['reserved_frames_discarded']=self.metrics.get('reserved_frames_discarded',0)+discarded
                reasons=self.metrics.setdefault('reserved_frames_discarded_by_reason',{})
                for reason,count in discard_reasons.items():reasons[reason]=reasons.get(reason,0)+count
            if not valid:
                # A reservation can wait behind valid native work that fills
                # its gap or replaces its cache. This is ordinary reconciliation,
                # not an inference failure; retain the bounded ten-second yield.
                self.metrics['reserved_cohort_deferrals']=self.metrics.get('reserved_cohort_deferrals',0)+1
                return False
            candidates,frames=valid,encoded
            # No global drain. The caller reserves the ordinary background lane.
            # Legacy host models must have naturally expired; never unload one.
            phase='host_residency'
            if n.vision('host','/api/ps').get('models'):self.next_attempt=time.monotonic()+10;return False
            began=time.perf_counter()
            phase='host_inference'
            submitted=len(frames)
            self.metrics['last_requested_frames']=submitted
            result=n.perception.call('/captions',{'frames':frames})
            phase='response_identity'
            if result.get('qualification_digest')!=caps['qualification_digest']:raise ValueError('Caption qualification changed')
            if n.maintenance:raise ValueError('Index maintenance started')
            phase='publication'
            written=publish_inferred(n,candidates,result)
            self.consecutive_host_failures=0
            if written['published'] and written['published']==len(candidates):
                self.successful_batches+=1
                if self.successful_batches>=3:
                    self.batch_limit=min(24,next((v for v in (1,3,6,12,24) if v>self.batch_limit),24))
                    self.successful_batches=0
            else:self.successful_batches=0
            self.metrics['batch_limit']=self.batch_limit
            self.metrics['host_failure_streak']=0
            self.metrics['single_frame_circuit_open']=False
            self.metrics['retry_delay_seconds']=20
            self.metrics['runs']+=1;self.metrics['published']+=written['published']
            self.metrics['last']={'requested':len(candidates),'published':written['published'],'seconds':time.perf_counter()-began,'inference_seconds':result.get('inference_seconds')}
            self.next_attempt=time.monotonic()+20
            return bool(written['published'])
        except Exception as error:
            self.metrics['errors']+=1
            if phase in ('health','capabilities','host_residency','host_inference'):
                self.consecutive_host_failures+=1
                if phase=='host_inference':
                    self.successful_batches=0
                    # Shrink relative to the actual submitted cohort, not
                    # its configured ceiling: a sparse three-frame request
                    # must not be retried at limits 12, 6 and 3 unchanged.
                    previous=self.batch_limit
                    self.batch_limit=max(v for v in (1,3,6,12,24) if v<=max(1,min(previous,submitted)//2))
                    self.metrics['batch_limit']=self.batch_limit
                    self.metrics['last_failed_frames']=submitted
                delay=min(600,30*2**min(5,self.consecutive_host_failures-1))
                # Persistent single-frame failures indicate a host issue rather
                # than an oversized request. Retain recovery probes but yield
                # the shared encoder to useful work for a bounded interval.
                if phase=='host_inference' and submitted==1 and self.consecutive_host_failures>=5:
                    delay=900
                    self.metrics['single_frame_circuit_open']=True
                if phase=='host_inference' and submitted>1 and self.batch_limit<submitted:
                    # Only one earlier retry at a strictly smaller size.
                    # Single-frame failures retain exponential backoff.
                    delay=min(delay,15)
            else:delay=30
            self.next_attempt=time.monotonic()+delay
            self.metrics['host_failure_streak']=self.consecutive_host_failures
            self.metrics['retry_delay_seconds']=delay
            # Only fixed stage and exception-class categories: no source IDs,
            # captions, HTTP bodies or exception messages in telemetry.
            kind=type(error).__name__
            self.metrics['last_error']={'phase':phase,'type':kind}
            failures=self.metrics.setdefault('errors_by_phase',{})
            failures[phase]=failures.get(phase,0)+1
            logging.getLogger(__name__).warning('Prepared caption batch deferred: phase=%s type=%s',phase,kind)
            return False
