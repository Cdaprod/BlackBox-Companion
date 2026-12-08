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
try:
    from .frame_caption_admission import Candidate,VERSION,PRODUCER,PROMPT_DIGEST,source,qualification_digest,publish_inferred,active_qualification,ACTIVATION_KEY,matches_prepared
except ImportError:
    from frame_caption_admission import Candidate,VERSION,PRODUCER,PROMPT_DIGEST,source,qualification_digest,publish_inferred,active_qualification,ACTIVATION_KEY,matches_prepared

class PreparedCaptionWorker:
    def __init__(self,native):
        self.n=native
        self.cursor=('','')
        self.next_attempt=0.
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

    def select(self,limit=24):
        if not self.enabled() or not 1<=limit<=24:return [],[]
        n=self.n
        # Keyset traversal of a bounded page; do not copy the entire cache.
        with n.prepared.db() as db:
            db.execute('CREATE INDEX IF NOT EXISTS prepared_caption_scan ON prepared(kind,state,asset,owner)')
            rows=db.execute("""SELECT owner,asset,revision,data FROM prepared
                WHERE kind='frames' AND state='ready' AND bytes>0 AND (asset,owner)>(?,?)
                ORDER BY asset,owner LIMIT 64""",self.cursor).fetchall()
        if not rows:self.cursor=('','');return [],[]
        candidates=[];encoded=[];seen=set()
        with n.r.db() as db:
            for owner,asset,revision,raw in rows:
                if len(candidates)>limit-3:break
                self.cursor=(asset,owner)
                if asset in seen:continue
                # Defer an already queued deeper inference rather than duplicate it.
                if db.execute("""SELECT 1 FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                    WHERE m.asset_id=? AND m.revision=? AND m.state IN ('queued','sampling','running')
                    AND json_extract(j.payload,'$.purpose')='understanding'""",(asset,revision)).fetchone():continue
                try:
                    frames=json.loads(raw)
                    if not isinstance(frames,list) or len(frames)!=3:continue
                    times=[f['seconds'] for f in frames]
                    if any(type(t) not in (int,float) or not math.isfinite(t) or t<0 for t in times) or not times[0]<times[1]<times[2]:continue
                    group=[]
                    for f in frames:
                        seconds=f['seconds']
                        if db.execute("""SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
                            WHERE r.asset_id=? AND r.revision=? AND r.vector IS NOT NULL AND coalesce(c.active,1)=1
                            AND json_extract(r.payload,'$.predicate')='visible_frame_description'
                            AND abs(json_extract(r.payload,'$.start_seconds')-?)<.001""",(asset,revision,seconds)).fetchone():continue
                        data=base64.b64decode(f['jpeg'],validate=True)
                        if not 0<len(data)<=300_000:raise ValueError('Prepared frame size')
                        digest=hashlib.sha256(data).hexdigest()
                        identity=hashlib.sha256(json.dumps([VERSION,owner,asset,revision,seconds,digest,PRODUCER,PROMPT_DIGEST],separators=(',',':'),allow_nan=False).encode()).hexdigest()
                        c={'id':identity,'owner':owner,'asset':asset,'revision':revision,'seconds':seconds,
                            'derivative_sha256':digest,'producer':PRODUCER,'prompt_digest':PROMPT_DIGEST}
                        # Use the same source predicate as canonical publication.
                        if not source(db,Candidate.parse({**c,'caption':'A temporary identity validation fixture'})):raise ValueError('Source changed')
                        group.append((c,f['jpeg']))
                    for c,jpeg in group:candidates.append(c);encoded.append(jpeg)
                    if group:seen.add(asset)
                except (ValueError,TypeError,KeyError):continue
        return candidates,encoded

    def run(self,selection=None):
        """Called off the event loop while the coordinator holds one lane."""
        if not self.enabled() or self.n.maintenance:return False
        if time.monotonic()<self.next_attempt:return False
        self.next_attempt=time.monotonic()+10
        n=self.n
        if os.getenv('MEDIA_SERIAL_BACKGROUND_MODELS','0')!='1':return False
        try:
            health=n.perception.call('/health')
            if health.get('state')!='ready' or health.get('memory_pressure')!='normal':return False
            caps=n.perception.call('/capabilities').get('captioning')
            if not isinstance(caps,dict) or caps.get('contract')!='independent-frame-caption-v1' or caps.get('producer')!=PRODUCER or caps.get('prompt_digest')!=PROMPT_DIGEST or caps.get('qualification_digest')!=qualification_digest(caps.get('qualification')):return False
            if caps.get('max_frames')!=24 or caps.get('physical_batch')!=12:return False
            candidates,frames=self.select() if selection is None else selection
            if not candidates:return False
            # The reservation may have waited for an existing native job.
            # Reject source/evidence changes before sending frames to the host.
            with n.r.db() as db:
                for item in candidates:
                    c=Candidate.parse({**item,'caption':'A temporary identity validation fixture'})
                    if not source(db,c) or not matches_prepared(n,c):raise ValueError('Reserved evidence changed')
            # No global drain. The caller reserves the ordinary background lane.
            # Legacy host models must have naturally expired; never unload one.
            if n.vision('host','/api/ps').get('models'):self.next_attempt=time.monotonic()+10;return False
            began=time.perf_counter()
            result=n.perception.call('/captions',{'frames':frames})
            if result.get('qualification_digest')!=caps['qualification_digest']:raise ValueError('Caption qualification changed')
            if n.maintenance:raise ValueError('Index maintenance started')
            written=publish_inferred(n,candidates,result)
            self.metrics['runs']+=1;self.metrics['published']+=written['published']
            self.metrics['last']={'requested':len(candidates),'published':written['published'],'seconds':time.perf_counter()-began,'inference_seconds':result.get('inference_seconds')}
            self.next_attempt=time.monotonic()+20
            return bool(written['published'])
        except Exception as error:
            self.metrics['errors']+=1;self.next_attempt=time.monotonic()+30
            logging.getLogger(__name__).warning('Prepared caption batch deferred: %s',type(error).__name__)
            return False
