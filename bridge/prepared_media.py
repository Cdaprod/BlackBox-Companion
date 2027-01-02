"""Persistent, private, revision-bound presentation derivatives; no original media."""
import asyncio
import base64
import io
import json
import math
import os
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from PIL import Image
try:
    from .native_reference import acquisition_retry_at
except ImportError:
    from native_reference import acquisition_retry_at

class PreviewAdmissionDeferred(ValueError):
    """A busy preview queue is not a failed media acquisition."""


def poster_recovery_rate(states):
    """A conservative bounded minute budget from observed derivative readiness.

    Pending outcomes are not failures. This is cache readiness, not an
    inference success estimate, and never authorizes network retrieval.
    """
    ready=states.count('ready');blocked=states.count('blocked')
    pending=len(states)-ready-blocked
    if pending>=8:return 4
    if ready+blocked<24:return 8
    probability=(ready+2)/(ready+blocked+4)
    if probability<.10:return 4
    if probability>=.35:return 16
    if probability>=.20:return 12
    return 8


class PreparedMedia:
    def __init__(self,native):
        self.n=native;self.r=native.r
        self.budget=max(0,min(int(os.getenv('MEDIA_PREPARED_BUDGET_BYTES','0')),3*1024**3))
        self.lock=threading.RLock()
        self.cursor={}
        self._poster_budget_cache={}
        self._visible_poster_admissions=[]
        self._next_superseded_cleanup=0
        self.path=Path(self.r.inventory.path).parent/'prepared-media.sqlite3'
        if self.budget:
            with self.db() as db:
                db.executescript("""CREATE TABLE IF NOT EXISTS prepared(
owner TEXT,asset TEXT,revision TEXT,kind TEXT,state TEXT,attempts INTEGER DEFAULT 0,
next_retry REAL DEFAULT 0,data BLOB,bytes INTEGER DEFAULT 0,job TEXT,
PRIMARY KEY(owner,asset,revision,kind));
CREATE INDEX IF NOT EXISTS prepared_state ON prepared(kind,state,next_retry);
CREATE TABLE IF NOT EXISTS prepared_legacy_recovery(owner TEXT NOT NULL,asset TEXT NOT NULL,revision TEXT NOT NULL,prior_attempts INTEGER NOT NULL,recovered REAL NOT NULL,PRIMARY KEY(owner,asset,revision));
CREATE TABLE IF NOT EXISTS prepared_poster_legacy_recovery(owner TEXT NOT NULL,asset TEXT NOT NULL,revision TEXT NOT NULL,prior_attempts INTEGER NOT NULL,recovered REAL NOT NULL,PRIMARY KEY(owner,asset,revision));
CREATE INDEX IF NOT EXISTS prepared_poster_legacy_recent ON prepared_poster_legacy_recovery(owner,recovered);""")
                db.execute("UPDATE prepared SET state='pending' WHERE state IN ('starting','queued')")
            os.chmod(self.path,0o600)

    @contextmanager
    def db(self):
        with self.lock:
            c=sqlite3.connect(self.path,timeout=5)
            try:
                c.execute('PRAGMA secure_delete=ON')
                with c:yield c
            finally:c.close()

    def policy(self):
        if not self.budget:return {}
        with self.r.db() as db:return json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])

    def enabled(self):
        policy=self.policy()
        return policy.get('enabled') and policy.get('prepared_media',False)

    def managed(self,asset,revision):
        return self.policy().get('prepared_media',False) and bool(self.source(asset,revision))

    def source(self,asset,revision,owner=None):
        q="""SELECT n.agent_id,n.local_id FROM native_assets n
JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
WHERE a.id=? AND json_extract(n.payload,'$.revision')=?
AND json_extract(n.payload,'$.media_type')='video'"""
        args=[revision,asset,revision]
        if owner:q+=' AND n.agent_id=?';args.append(owner)
        with self.r.db() as db:return db.execute(q+' ORDER BY g.last_seen DESC LIMIT 1',args).fetchone()

    def lookup(self,asset,revision,kind,owner=None):
        if not self.budget:return None
        source=self.source(asset,revision,owner)
        if not source:return None
        with self.db() as db:
            row=db.execute("SELECT data FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind=? AND state='ready'",(source[0],asset,revision,kind)).fetchone()
        return row[0] if row else None

    def state(self,asset,revision,kind):
        if not self.budget:return 'disabled'
        source=self.source(asset,revision)
        if not source:return 'source_unavailable'
        with self.db() as db:
            row=db.execute('SELECT state FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind=?',(source[0],asset,revision,kind)).fetchone()
        return row[0] if row else 'pending'

    @staticmethod
    def jpeg(raw,edge,quality):
        with Image.open(io.BytesIO(raw)) as image:
            if image.format!='JPEG' or max(image.size)>1024:raise ValueError('Invalid source derivative')
            image.thumbnail((edge,edge),Image.Resampling.LANCZOS)
            out=io.BytesIO();image.convert('RGB').save(out,'JPEG',quality=quality,optimize=True)
            return out.getvalue()

    def save(self,owner,asset,revision,kind,data):
        if not self.budget or not self.source(asset,revision,owner):return False
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            size=db.execute('SELECT coalesce(sum(bytes),0) FROM prepared').fetchone()[0]
            prior=db.execute('SELECT bytes,state,length(data) FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind=?',(owner,asset,revision,kind)).fetchone()
            if kind in ('frames','poster') and prior and prior[1]=='ready' and prior[0]>0 and prior[2]>0:return True
            if size-(prior[0] if prior else 0)+len(data)>self.budget or shutil.disk_usage(self.path.parent).free<2*1024**3:
                db.execute("""INSERT INTO prepared(owner,asset,revision,kind,state,next_retry)
VALUES(?,?,?,?,'capacity',?) ON CONFLICT(owner,asset,revision,kind)
DO UPDATE SET state=CASE WHEN prepared.state='ready' THEN 'ready' ELSE 'capacity' END,next_retry=excluded.next_retry""",(owner,asset,revision,kind,time.time()+3600))
                return False
            db.execute("""INSERT INTO prepared(owner,asset,revision,kind,state,data,bytes)
VALUES(?,?,?,?,'ready',?,?) ON CONFLICT(owner,asset,revision,kind)
DO UPDATE SET state='ready',data=excluded.data,bytes=excluded.bytes,job=NULL,next_retry=0""",(owner,asset,revision,kind,data,len(data)))
        return True

    def poster(self,owner,asset,revision,raw):
        if not self.budget or not self.policy().get('prepared_media'):return False
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if max(image.size)<320 or min(image.size)<96:raise ValueError('Insufficient-resolution source')
            return self.save(owner,asset,revision,'poster',self.jpeg(raw,768,82))
        except (OSError,ValueError):
            self.miss(owner,asset,revision,'poster');return False

    def frames(self,key,p,body):
        policy=self.policy()
        if not self.budget or not policy.get('prepared_media') or (p['sampling'].get('temporal_depth') or 'window_start' in p['sampling']):return False
        network=p['sampling'].get('network_access',False)
        if network:
            # Retain derivatives of an already consented acquisition under the
            # existing prepared-media policy. Never initiate another source read.
            expires=p.get('network_retry_expires')
            if (p['sampling'].get('user_network_retry')!='v1' or not 0<p.get('duration',0)<=120
                or type(expires) not in (int,float) or not math.isfinite(expires) or expires<time.time()):return False
        if policy.get('asset_ids') and p['asset_id'] not in policy['asset_ids']:return False
        if len(body.frames)!=3:return False
        stamps=[f.actual_seconds for f in body.frames]
        if not stamps[0]<stamps[1]<stamps[2]:return False
        with self.r.db() as db:
            row=db.execute("""SELECT j.agent_id,j.payload FROM native_jobs j JOIN media_analysis m ON m.key=j.key
                JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision
                JOIN native_assets n ON n.asset_id=m.asset_id AND n.agent_id=j.agent_id
                WHERE j.key=? AND m.asset_id=? AND m.revision=? AND m.state IN ('running','completed')
                AND n.local_id=json_extract(j.payload,'$.local_identifier') AND json_extract(n.payload,'$.revision')=m.revision""",(key,p['asset_id'],p['revision'])).fetchone()
        if not row:return False
        if network and json.loads(row[1])!=p:return False
        # Do not recompress or overwrite an already prepared current derivative.
        with self.db() as db:
            if db.execute("SELECT 1 FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind='frames' AND state='ready' AND bytes>0 AND data IS NOT NULL",(row[0],p['asset_id'],p['revision'])).fetchone():return True
        values=[]
        for frame in body.frames:
            raw=self.jpeg(base64.b64decode(frame.jpeg,validate=True),384,76)
            values.append({'seconds':frame.actual_seconds,'jpeg':base64.b64encode(raw).decode('ascii')})
        if len(values)<3:return False
        return self.save(row[0],p['asset_id'],p['revision'],'frames',json.dumps(values,separators=(',',':')).encode())

    def read_frames(self,asset,revision,start,end):
        raw=self.lookup(asset,revision,'frames')
        return [{'seconds':f['seconds'],'jpeg':base64.b64decode(f['jpeg'])} for f in json.loads(raw) if start<=f['seconds']<=end] if raw else []

    def miss(self,owner,asset,revision,kind):
        if not self.budget:return
        with self.db() as db:
            db.execute("""INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry)
VALUES(?,?,?,?,'retry_pending',1,?) ON CONFLICT(owner,asset,revision,kind)
DO UPDATE SET state=CASE WHEN prepared.state='ready' THEN 'ready' WHEN attempts>=3 THEN 'blocked' ELSE 'retry_pending' END,
attempts=CASE WHEN prepared.state IN ('ready','queued') THEN attempts ELSE attempts+1 END,next_retry=excluded.next_retry""",(owner,asset,revision,kind,time.time()+120))

    def defer(self,owner,asset,revision,kind):
        # No media acquisition was admitted. Preserve the actual attempt budget.
        with self.db() as db:
            db.execute("""INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry)
VALUES(?,?,?,?,'retry_pending',0,?) ON CONFLICT(owner,asset,revision,kind)
DO UPDATE SET state=CASE WHEN prepared.state='queued' THEN 'queued' ELSE 'retry_pending' END,
next_retry=excluded.next_retry WHERE prepared.state NOT IN ('ready','blocked')""",
                (owner,asset,revision,kind,time.time()+30))

    def candidates(self,kind,agent=None,limit=8):
        # Bounded multi-page traversal with a complete, owner-aware keyset.
        policy=self.policy()
        if not policy.get('enabled') or not policy.get('prepared_media') or not 1<=limit<=8:return []
        key=(kind,agent)
        cursor=self.cursor.get(key,('',''))
        q="""SELECT a.id,a.revision,n.agent_id,n.local_id FROM media_assets a
JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 AND g.last_seen>?
WHERE (a.id,n.agent_id)>(?,?) AND json_extract(n.payload,'$.media_type')='video'"""
        suffix=[];args=[]
        if kind=='frames':
            suffix.append(" AND NOT EXISTS(SELECT 1 FROM source_acquisition_failures f WHERE f.agent_id=n.agent_id AND f.asset_id=a.id AND f.revision=a.revision AND f.next_attempt>?)")
            args.append(time.time())
        if agent:suffix.append(' AND n.agent_id=?');args.append(agent)
        if not policy.get('include_screen_media'):suffix.append(" AND coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording')")
        if policy.get('asset_ids'):
            suffix.append(' AND a.id IN ('+','.join('?' for _ in policy['asset_ids'])+')');args.extend(policy['asset_ids'])
        result=[];now=time.time()
        for page in range(4):
            with self.r.db() as db:
                rows=db.execute(q+''.join(suffix)+' ORDER BY a.id,n.agent_id LIMIT 128',[now-120,*cursor,*args]).fetchall()
            if not rows:
                if page==0 and cursor!=('',''):
                    cursor=('','');continue
                self.cursor[key]=('','');return result
            with self.db() as db:
                # A queued native job is not a failure until its lease and
                # retained job state have been reconciled by frame_step.
                db.execute("UPDATE prepared SET state='blocked' WHERE state IN ('queued','retry_pending','pending') AND attempts>=3 AND next_retry<=? AND (kind!='frames' OR job IS NULL)",(now,))
                for asset,revision,owner,local in rows:
                    cursor=(asset,owner)
                    row=db.execute('SELECT state,attempts,next_retry,job FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind=?',(owner,asset,revision,kind)).fetchone()
                    if row and (row[0] in ('ready','blocked') or row[2]>now or row[1]>=3 and row[0]!='capacity' and not (kind=='frames' and row[0]=='queued' and row[3])):continue
                    result.append((asset,revision,owner,local))
                    if len(result)>=limit:
                        self.cursor[key]=cursor;return result
            if len(rows)<128:
                self.cursor[key]=('','');return result
        self.cursor[key]=cursor
        return result

    def recover_legacy_frames(self,limit=4):
        """One new attempt for ambiguous, exhausted legacy preparation rows.

        Absence of a retained job is not proof of a false failure. Preserve
        the old attempt count and never repeatedly resurrect the same revision.
        Existing source, policy and acquisition authority still apply.
        """
        if not self.budget or not 1<=limit<=4:return 0
        policy=self.policy()
        if not policy.get('enabled') or not policy.get('prepared_media'):return 0
        now=time.time()
        with self.db() as db:
            rows=db.execute("""SELECT p.owner,p.asset,p.revision,p.attempts FROM prepared p
                WHERE p.kind='frames' AND p.state='blocked' AND p.job IS NULL AND p.attempts>=3 AND p.next_retry<=?
                AND NOT EXISTS(SELECT 1 FROM prepared_legacy_recovery h WHERE h.owner=p.owner AND h.asset=p.asset AND h.revision=p.revision)
                ORDER BY p.asset,p.owner,p.revision LIMIT 64""",(now,)).fetchall()
        count=0
        for owner,asset,revision,attempts in rows:
            if policy.get('asset_ids') and asset not in policy['asset_ids']:continue
            with self.r.db() as db:
                row=db.execute("""SELECT n.payload FROM native_assets n JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
                    JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 AND g.last_seen>?
                    WHERE n.agent_id=? AND n.asset_id=? AND json_extract(n.payload,'$.revision')=?
                    AND json_extract(n.payload,'$.media_type')='video'
                    AND NOT EXISTS(SELECT 1 FROM native_jobs j JOIN media_analysis m ON m.key=j.key
                        WHERE j.agent_id=n.agent_id AND m.asset_id=a.id AND m.revision=a.revision
                        AND (m.state IN ('queued','sampling','running','cancelled') OR json_extract(j.payload,'$.sampling.browser_only')=1))""",
                    (revision,now-120,owner,asset,revision)).fetchone()
                if not row:continue
                payload=json.loads(row[0])
                if not policy.get('include_screen_media') and payload.get('capture_kind') in ('screenshot','screen_recording'):continue
                if db.execute("""SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped'""",(asset,revision,asset,revision)).fetchone():continue
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                changed=db.execute("""UPDATE prepared SET state='retry_pending',attempts=2,next_retry=?
                    WHERE owner=? AND asset=? AND revision=? AND kind='frames' AND state='blocked' AND job IS NULL AND attempts=?
                    AND NOT EXISTS(SELECT 1 FROM prepared_legacy_recovery WHERE owner=? AND asset=? AND revision=?)""",
                    (now,owner,asset,revision,attempts,owner,asset,revision)).rowcount
                if changed:
                    db.execute('INSERT INTO prepared_legacy_recovery VALUES(?,?,?,?,?)',(owner,asset,revision,attempts,now))
                    count+=1
            if count>=limit:break
        return count

    def mark(self,owner,asset,revision,kind,job=None):
        with self.db() as db:
            db.execute("""INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry,job)
VALUES(?,?,?,?,'queued',1,?,?) ON CONFLICT(owner,asset,revision,kind)
DO UPDATE SET state='queued',attempts=CASE WHEN prepared.state='queued' AND excluded.job IS NOT NULL AND prepared.job=excluded.job THEN attempts ELSE attempts+1 END,
next_retry=excluded.next_retry,job=excluded.job WHERE prepared.state!='ready'""",(owner,asset,revision,kind,time.time()+180,job))

    def poster_recovery_budget(self,agent):
        now=time.monotonic()
        cached=self._poster_budget_cache.get(agent)
        if cached and now<cached[0]:return cached[1]
        with self.db() as db:
            rows=db.execute("""SELECT p.state FROM prepared_poster_legacy_recovery h
                JOIN prepared p ON p.owner=h.owner AND p.asset=h.asset AND p.revision=h.revision AND p.kind='poster'
                WHERE h.owner=? ORDER BY h.recovered DESC LIMIT 64""",(agent,)).fetchall()
        budget=poster_recovery_rate([r[0] for r in rows])
        self._poster_budget_cache[agent]=(now+60,budget)
        return budget

    def recover_legacy_poster(self,agent,limit=8,*,minute_budget=None):
        """Bounded local-only re-evaluation of ambiguous pre-lease failures.
        No repeated resurrection, no blanket reset, no cloud admission.
        """
        if not self.budget or self.n.maintenance or not 1<=limit<=8:return 0
        if minute_budget is None:minute_budget=limit
        if type(minute_budget) is not int or not 1<=minute_budget<=16:return 0
        with self.n.thumbnails.lock:
            if any(r.agent==agent for r in self.n.thumbnails.requests.values()):return 0
        policy=self.policy()
        if not policy.get('enabled') or not policy.get('prepared_media'):return 0
        now=time.time()
        cursor=self.cursor.get(('poster_legacy',agent),'')
        with self.db() as db:
            if db.execute('SELECT count(*) FROM prepared_poster_legacy_recovery WHERE owner=? AND recovered>?',(agent,now-60)).fetchone()[0]>=minute_budget:return 0
            rows=db.execute("""SELECT p.asset,p.revision,p.attempts FROM prepared p
                WHERE p.owner=? AND p.kind='poster' AND p.state='blocked' AND p.job IS NULL
                AND p.attempts>=3 AND p.next_retry<=? AND p.asset>?
                AND NOT EXISTS(SELECT 1 FROM prepared_poster_legacy_recovery h
                    WHERE h.owner=p.owner AND h.asset=p.asset AND h.revision=p.revision)
                ORDER BY p.asset LIMIT 64""",(agent,now,cursor)).fetchall()
        # Use the same owned, current-revision evidence as poster admission.
        # One bounded page avoids running the full coverage query per candidate.
        try:
            from .native_intelligence_inspection import current_video_coverages
        except ImportError:
            from native_intelligence_inspection import current_video_coverages
        try:
            from .poster_admission import needs_poster
        except ImportError:
            from poster_admission import needs_poster
        with self.r.db() as db:
            facts=current_video_coverages(db,agent,[(asset,revision) for asset,revision,_ in rows])
        admitted=0
        for asset,revision,attempts in rows:
            self.cursor[('poster_legacy',agent)]=asset
            if policy.get('asset_ids') and asset not in policy['asset_ids']:continue
            with self.r.db() as db:
                row=db.execute("""SELECT n.local_id,n.payload FROM native_assets n JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
                    JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 AND g.last_seen>?
                    WHERE n.agent_id=? AND n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision
                    AND json_extract(n.payload,'$.media_type')='video'
                    AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=a.id)""",(revision,now-120,agent,asset)).fetchone()
                if not row:continue
                local,raw=row;payload=json.loads(raw)
                if payload.get('local_identifier')!=local:continue
                if not policy.get('include_screen_media') and payload.get('capture_kind') in ('screenshot','screen_recording'):continue
                if db.execute("""SELECT 1 FROM indexing_progress WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped'""",(asset,revision,asset,revision,asset,revision)).fetchone():continue
                coverage=facts.get(asset)
                if not needs_poster(coverage):continue
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute('SELECT count(*) FROM prepared_poster_legacy_recovery WHERE owner=? AND recovered>?',(agent,now-60)).fetchone()[0]>=minute_budget:return admitted
                changed=db.execute("""UPDATE prepared SET state='retry_pending',attempts=2,next_retry=?
                    WHERE owner=? AND asset=? AND revision=? AND kind='poster' AND state='blocked' AND job IS NULL AND attempts=?
                    AND NOT EXISTS(SELECT 1 FROM prepared_poster_legacy_recovery WHERE owner=? AND asset=? AND revision=?)""",
                    (now,agent,asset,revision,attempts,agent,asset,revision)).rowcount
                if not changed:continue
                db.execute('INSERT INTO prepared_poster_legacy_recovery VALUES(?,?,?,?,?)',(agent,asset,revision,attempts,now))
            # Ordinary broker requests are restricted to local PhotoKit
            # thumbnails; the durable lease accounting remains authoritative.
            if self.source(asset,revision,agent):self.n.thumbnails.request(agent=agent,asset_id=asset,revision=revision,local_id=local)
            admitted+=1
            if admitted>=limit:return admitted
        if len(rows)<64:self.cursor[('poster_legacy',agent)]=''
        return admitted

    def request_visible_poster(self,owner,asset,revision,local):
        """Bound visible local-only poster admission; preserve durable retry state."""
        policy=self.policy()
        if not self.budget or self.n.maintenance or not policy.get('enabled') or not policy.get('prepared_media'):
            return 'pending'
        if policy.get('asset_ids') and asset not in policy['asset_ids']:
            return 'policy_excluded'
        now=time.time()
        with self.r.db() as db:
            source=db.execute("""SELECT n.payload FROM native_assets n
                JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 AND g.last_seen>?
                WHERE n.agent_id=? AND n.asset_id=? AND n.local_id=?
                AND json_extract(n.payload,'$.revision')=?
                AND json_extract(n.payload,'$.media_type')='video'""",
                (revision,now-120,owner,asset,local,revision)).fetchone()
            if not source:return 'agent_offline'
            payload=json.loads(source[0])
            if not policy.get('include_screen_media') and payload.get('capture_kind') in ('screenshot','screen_recording'):
                return 'policy_excluded'
            if db.execute("""SELECT 1 FROM indexing_progress WHERE asset_id=? AND revision=? AND state='stopped'
                UNION ALL SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
                UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped'""",
                (asset,revision,asset,revision,asset,revision)).fetchone():return 'policy_excluded'
        # Renew demand for an already admitted local thumbnail, including a
        # one-time recovery whose background record deliberately stays blocked.
        with self.n.thumbnails.lock:
            self.n.thumbnails._prune(time.monotonic())
            key=(owner,asset,revision)
            if key in self.n.thumbnails.misses:return 'not_local'
            if key in self.n.thumbnails.requests:
                return self.n.thumbnails.request(agent=owner,asset_id=asset,revision=revision,local_id=local)['state']
        with self.lock:
            with self.db() as db:
                row=db.execute("SELECT state,attempts,next_retry FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind='poster'",
                    (owner,asset,revision)).fetchone()
                if row and (row[0] in ('ready','queued') or row[2]>now):return row[0]
                self._visible_poster_admissions=[t for t in self._visible_poster_admissions if now-t<15]
                if len(self._visible_poster_admissions)>=4:return 'capacity'
                if row and (row[0]=='blocked' or row[1]>=3):
                    # A visible poster gets at most one additional local-only
                    # probe per revision. Keep the exhausted background record
                    # intact; a successful thumbnail can still be saved.
                    db.execute('BEGIN IMMEDIATE')
                    budget=self.poster_recovery_budget(owner)
                    used=db.execute('SELECT count(*) FROM prepared_poster_legacy_recovery WHERE owner=? AND recovered>?',
                                    (owner,now-60)).fetchone()[0]
                    if used>=budget:return 'blocked'
                    inserted=db.execute('INSERT OR IGNORE INTO prepared_poster_legacy_recovery VALUES(?,?,?,?,?)',
                                        (owner,asset,revision,row[1],now)).rowcount
                    if not inserted:return 'blocked'
                    # The thumbnail broker uses network-disabled PhotoKit.
                    # Its completion saves a valid poster without reopening
                    # source acquisition or resetting the attempt count.
                    recovery=True
                else:recovery=False
                if not recovery:db.execute("""INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry)
                    VALUES(?,?,?,'poster','retry_pending',0,?) ON CONFLICT(owner,asset,revision,kind)
                    DO UPDATE SET state='retry_pending',next_retry=excluded.next_retry""",
                    (owner,asset,revision,now+30))
                self._visible_poster_admissions.append(now)
            result=self.n.thumbnails.request(agent=owner,asset_id=asset,revision=revision,local_id=local)
        if result.get('jpeg'):
            self.poster(owner,asset,revision,base64.b64decode(result['jpeg']))
            return 'ready'
        return result['state']

    def queue_posters(self,agent):
        if self.budget and not self.n.maintenance and self.enabled():
            self.prune_superseded()
            self.recover_legacy_poster(agent,minute_budget=self.poster_recovery_budget(agent))
        for asset,revision,owner,local in self.candidates('poster',agent):
            state=self.n.thumbnails.request(agent=owner,asset_id=asset,revision=revision,local_id=local)
            if state.get('jpeg'):
                # A cached limited derivative is not another acquisition.
                if max(state.get('width',0),state.get('height',0))<320 or min(state.get('width',0),state.get('height',0))<96:self.defer(owner,asset,revision,'poster')
                else:self.poster(owner,asset,revision,base64.b64decode(state['jpeg']))
            elif state['state'] in ('queued','claimed','not_local','capacity'):
                # Broker queue/cache state is not a fresh PhotoKit attempt.
                # Only a newly issued lease consumes the persistent budget.
                self.defer(owner,asset,revision,'poster')

    def poster_claimed(self,owner,items):
        policy=self.policy()
        if not policy.get('enabled') or not policy.get('prepared_media'):return
        for item in items:
            asset,revision=item['asset_id'],item['revision']
            if policy.get('asset_ids') and asset not in policy['asset_ids']:continue
            with self.db() as db:
                row=db.execute("SELECT state,attempts,job FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind='poster'",(owner,asset,revision)).fetchone()
                # Explicit browser requests are independent; do not resurrect
                # a blocked background record merely because it was viewed.
                if not row or row[0] in ('ready','blocked') or row[1]>=3 or row[2]==item['key']:continue
            if self.source(asset,revision,owner):
                self.mark(owner,asset,revision,'poster',item['key'])

    def poster_unavailable(self,owner,asset,revision):
        if not self.budget or not self.source(asset,revision,owner):return
        with self.db() as db:
            row=db.execute("SELECT state FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind='poster'",(owner,asset,revision)).fetchone()
        if row and row[0]=='queued':self.miss(owner,asset,revision,'poster')

    async def frame_step(self):
        if self.budget and not self.n.maintenance and self.enabled():
            await asyncio.to_thread(self.prune_superseded)
        if os.getenv('MEDIA_PREPARED_LEGACY_RECOVERY','0')=='1':
            await asyncio.to_thread(self.recover_legacy_frames)
        for asset,revision,owner,_ in self.candidates('frames',limit=1):
            try:
                # A retained active job must not consume a second attempt.
                with self.db() as db:
                    prior=db.execute("SELECT state,attempts,job FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind='frames'",(owner,asset,revision)).fetchone()
                if prior and prior[0]=='queued' and prior[2]:
                    with self.r.db() as db:
                        state=db.execute("""SELECT m.state,m.error FROM media_analysis m JOIN native_jobs j ON j.key=m.key
                            WHERE m.key=? AND m.asset_id=? AND m.revision=? AND j.agent_id=?""",
                            (prior[2],asset,revision,owner)).fetchone()
                        retry_at=acquisition_retry_at(db,prior[2],state[1],time.time()) if state and state[0]=='error' else None
                    if state and state[0] in ('queued','sampling','running'):
                        self.defer(owner,asset,revision,'frames');return False
                    if retry_at is not None:
                        with self.db() as db:
                            db.execute("UPDATE prepared SET state='retry_pending',attempts=max(0,attempts-1),job=NULL,next_retry=? WHERE owner=? AND asset=? AND revision=? AND kind='frames' AND job=?",(retry_at,owner,asset,revision,prior[2]))
                        return False
                    if prior[1]>=3:
                        with self.db() as db:
                            db.execute("UPDATE prepared SET state='blocked' WHERE owner=? AND asset=? AND revision=? AND kind='frames' AND state='queued' AND job=?",(owner,asset,revision,prior[2]))
                        return False
                job=await self.n.analyze(asset,purpose='perception',browser_only=True,expected_owner=owner,expected_revision=revision)
                self.mark(owner,asset,revision,'frames',job['key'])
            except PreviewAdmissionDeferred:
                self.defer(owner,asset,revision,'frames');return False
            except (ValueError,OSError,RuntimeError):
                self.mark(owner,asset,revision,'frames');self.miss(owner,asset,revision,'frames')
            return True
        return False

    def prune_superseded(self):
        """Reclaim obsolete derivatives only for positively identified current sources.

        Unknown, unavailable and in-flight sources are not deletion evidence.
        SQLite reuses released pages; never VACUUM or delete the cache file.
        """
        if not self.budget:return 0
        with self.lock:
            if time.monotonic()<self._next_superseded_cleanup:return 0
            with self.db() as cache:
                with self.r.db() as db:
                    current={(owner,asset):rev for owner,asset,rev in db.execute("""
                        SELECT n.agent_id,a.id,a.revision FROM native_assets n
                        JOIN media_assets a ON a.id=n.asset_id
                        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                        WHERE json_extract(n.payload,'$.revision')=a.revision
                        AND json_extract(n.payload,'$.media_type')='video'""")}
                cache.execute('BEGIN IMMEDIATE')
                obsolete=[]
                for owner,asset,rev,kind in cache.execute("""SELECT owner,asset,revision,kind FROM prepared
                    WHERE state NOT IN ('starting','queued') ORDER BY owner,asset,revision,kind"""):
                    latest=current.get((owner,asset))
                    if latest is not None and latest!=rev:
                        obsolete.append((owner,asset,rev,kind))
                        if len(obsolete)>=256:break
                cache.executemany("""DELETE FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind=?
                    AND state NOT IN ('starting','queued')""",obsolete)
            self._next_superseded_cleanup=time.monotonic()+(60 if len(obsolete)==256 else 300)
            return len(obsolete)


    def revoke(self,owner):
        self._poster_budget_cache.pop(owner,None)
        if self.budget:
            with self.db() as db:
                db.execute('DELETE FROM prepared WHERE owner=?',(owner,))
                db.execute('DELETE FROM prepared_legacy_recovery WHERE owner=?',(owner,))
                db.execute('DELETE FROM prepared_poster_legacy_recovery WHERE owner=?',(owner,))

    def states_for(self,assets):
        if not self.budget or not assets:return {}
        keys={a['asset_id']:a['revision'] for a in assets if a.get('source')=='apple_photos' and a.get('media_type')=='video'}
        if not keys:return {}
        marks=','.join('?' for _ in keys)
        with self.r.db() as db:
            current={(a,r,g) for a,r,g in db.execute("""SELECT a.id,a.revision,n.agent_id FROM media_assets a JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE a.id IN ("""+marks+")",list(keys)) if keys.get(a)==r}
        with self.db() as db:
            rows=db.execute('SELECT asset,revision,owner,kind,state FROM prepared WHERE asset IN ('+marks+')',list(keys)).fetchall()
        result={a:{'poster':'pending','frames':'pending'} for a in keys}
        for asset,rev,owner,kind,state in rows:
            if (asset,rev,owner) in current and result[asset].get(kind)!='ready':
                result[asset][kind]=state
        return result

    def summary(self):
        if not self.budget:return {'enabled':False}
        with self.r.db() as db:
            current={(a,r,g) for a,r,g in db.execute("""SELECT a.id,a.revision,n.agent_id FROM media_assets a JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE json_extract(n.payload,'$.media_type')='video'""")}
        with self.db() as db:
            rows=db.execute('SELECT asset,revision,owner,kind,state,bytes FROM prepared').fetchall()
        ready={'poster':set(),'frames':set()};states={}
        for asset,rev,owner,kind,state,size in rows:
            if (asset,rev,owner) not in current:continue
            states[kind+':'+state]=states.get(kind+':'+state,0)+1
            if state=='ready' and size:ready[kind].add((asset,rev))
        return {'enabled':True,'videos':len({(a,r) for a,r,_ in current}),'posters_ready':len(ready['poster']),'frames_ready':len(ready['frames']),'both_ready':len(ready['poster']&ready['frames']),'states':states,'bytes':sum(r[5] for r in rows),'budget':self.budget}
