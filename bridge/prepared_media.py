"""Persistent, private, revision-bound presentation derivatives; no original media."""
import base64
import io
import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from PIL import Image

class PreviewAdmissionDeferred(ValueError):
    """A busy preview queue is not a failed media acquisition."""


class PreparedMedia:
    def __init__(self,native):
        self.n=native;self.r=native.r
        self.budget=max(0,min(int(os.getenv('MEDIA_PREPARED_BUDGET_BYTES','0')),3*1024**3))
        self.lock=threading.RLock()
        self.cursor={}
        self.path=Path(self.r.inventory.path).parent/'prepared-media.sqlite3'
        if self.budget:
            with self.db() as db:
                db.executescript("""CREATE TABLE IF NOT EXISTS prepared(
owner TEXT,asset TEXT,revision TEXT,kind TEXT,state TEXT,attempts INTEGER DEFAULT 0,
next_retry REAL DEFAULT 0,data BLOB,bytes INTEGER DEFAULT 0,job TEXT,
PRIMARY KEY(owner,asset,revision,kind));
CREATE INDEX IF NOT EXISTS prepared_state ON prepared(kind,state,next_retry);""")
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
            if kind=='frames' and prior and prior[1]=='ready' and prior[0]>0 and prior[2]>0:return True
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
                if max(image.size)<640:raise ValueError('Limited-resolution source')
            return self.save(owner,asset,revision,'poster',self.jpeg(raw,768,82))
        except (OSError,ValueError):
            self.miss(owner,asset,revision,'poster');return False

    def frames(self,key,p,body):
        if not self.budget or not self.policy().get('prepared_media') or (p['sampling'].get('temporal_depth') or 'window_start' in p['sampling']):return False
        with self.r.db() as db:
            row=db.execute("""SELECT j.agent_id FROM native_jobs j JOIN media_analysis m ON m.key=j.key
                JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
                JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision
                JOIN native_assets n ON n.asset_id=m.asset_id AND n.agent_id=j.agent_id
                WHERE j.key=? AND m.asset_id=? AND m.revision=? AND m.state IN ('running','completed')
                AND n.local_id=json_extract(j.payload,'$.local_identifier') AND json_extract(n.payload,'$.revision')=m.revision""",(key,p['asset_id'],p['revision'])).fetchone()
        if not row:return False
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
        # Stable-ID traversal; never depends on a card or a capture-date sort.
        policy=self.policy()
        if not policy.get('enabled') or not policy.get('prepared_media'):return []
        cursor=self.cursor.get((kind,agent),'')
        q="""SELECT a.id,a.revision,n.agent_id,n.local_id FROM media_assets a
JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 AND g.last_seen>?
WHERE a.id>? AND json_extract(n.payload,'$.media_type')='video'"""
        args=[time.time()-120,cursor]
        if agent:q+=' AND n.agent_id=?';args.append(agent)
        if not policy.get('include_screen_media'):q+=" AND coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording')"
        if policy.get('asset_ids'):
            q+=' AND a.id IN ('+','.join('?' for _ in policy['asset_ids'])+')';args.extend(policy['asset_ids'])
        with self.r.db() as db:rows=db.execute(q+' ORDER BY a.id,n.agent_id LIMIT 128',args).fetchall()
        if not rows:self.cursor[(kind,agent)]='';return []
        result=[];last=cursor;now=time.time()
        with self.db() as db:
            db.execute("UPDATE prepared SET state='blocked' WHERE state IN ('queued','retry_pending') AND attempts>=3 AND next_retry<=?",(now,))
            for asset,revision,owner,local in rows:
                last=asset
                row=db.execute('SELECT state,attempts,next_retry FROM prepared WHERE owner=? AND asset=? AND revision=? AND kind=?',(owner,asset,revision,kind)).fetchone()
                if row and (row[0] in ('ready','blocked') or row[1]>=3 and row[0]!='capacity' or row[2]>now):continue
                result.append((asset,revision,owner,local))
                if len(result)>=limit:break
        self.cursor[(kind,agent)]=last
        return result

    def mark(self,owner,asset,revision,kind,job=None):
        with self.db() as db:
            db.execute("""INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry,job)
VALUES(?,?,?,?,'queued',1,?,?) ON CONFLICT(owner,asset,revision,kind)
DO UPDATE SET state='queued',attempts=CASE WHEN prepared.state='queued' AND excluded.job IS NOT NULL AND prepared.job=excluded.job THEN attempts ELSE attempts+1 END,
next_retry=excluded.next_retry,job=excluded.job WHERE prepared.state!='ready'""",(owner,asset,revision,kind,time.time()+180,job))

    def queue_posters(self,agent):
        for asset,revision,owner,local in self.candidates('poster',agent):
            state=self.n.thumbnails.request(agent=owner,asset_id=asset,revision=revision,local_id=local)
            if state.get('jpeg'):self.poster(owner,asset,revision,base64.b64decode(state['jpeg']))
            elif state['state'] in ('queued','claimed'):self.mark(owner,asset,revision,'poster')
            elif state['state']=='not_local':self.miss(owner,asset,revision,'poster')

    async def frame_step(self):
        for asset,revision,owner,_ in self.candidates('frames',limit=1):
            try:
                job=await self.n.analyze(asset,purpose='perception',browser_only=True)
                self.mark(owner,asset,revision,'frames',job['key'])
            except PreviewAdmissionDeferred:
                self.defer(owner,asset,revision,'frames');return False
            except (ValueError,OSError,RuntimeError):
                self.mark(owner,asset,revision,'frames');self.miss(owner,asset,revision,'frames')
            return True
        return False

    def revoke(self,owner):
        if self.budget:
            with self.db() as db:db.execute('DELETE FROM prepared WHERE owner=?',(owner,))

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
