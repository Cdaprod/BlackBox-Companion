"""Persistent hybrid retrieval. Search never resolves source media or invokes vision."""
from array import array
from collections import OrderedDict,deque
from contextlib import contextmanager
from dataclasses import dataclass
from concurrent.futures import Future
import hashlib
import heapq
import json
import math
import os
import re
import threading
import time
import uuid
from typing import Protocol
from urllib.request import Request,urlopen
from urllib.error import HTTPError
try:
    from .frame_caption_admission import active_lineage as prepared_caption_active
    from .prepared_poster_worker import SCHEMA as POSTER_SCHEMA, active_lineage as prepared_poster_active
    from .prepared_poster_description import SCHEMA as POSTER_DESCRIPTION_SCHEMA, active_lineage as prepared_poster_description_active
    from .prepared_caption_summary import SCHEMA as SUMMARY_SCHEMA, active as prepared_summary_active
except ImportError:
    from frame_caption_admission import active_lineage as prepared_caption_active
    from prepared_poster_worker import SCHEMA as POSTER_SCHEMA, active_lineage as prepared_poster_active
    from prepared_poster_description import SCHEMA as POSTER_DESCRIPTION_SCHEMA, active_lineage as prepared_poster_description_active
    from prepared_caption_summary import SCHEMA as SUMMARY_SCHEMA, active as prepared_summary_active


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)

@dataclass(frozen=True)
class ResourcePolicy:
    query_threads:int=2
    analysis_concurrency:int=1
    stream_concurrency:int=2
    vector_batch_limit:int=128
    foreground_vector_batch_limit:int=32
    background_cooldown_seconds:float=.1
    background_max_wait_seconds:float=2.

    @classmethod
    def from_env(cls):
        values={
            'query_threads':int(os.getenv('MEDIA_QUERY_THREADS','2')),
            'analysis_concurrency':int(os.getenv('MEDIA_ANALYSIS_CONCURRENCY','1')),
            'vector_batch_limit':int(os.getenv('MEDIA_VECTOR_BATCH_LIMIT','128'))}
        if not 1<=values['query_threads']<=4 or not 1<=values['analysis_concurrency']<=2 or not 1<=values['vector_batch_limit']<=128:raise ValueError('Resource policy exceeds supported bounds')
        return cls(**values)

class ResourceGovernor:
    """Cooperative batch scheduling with a starvation bound; never a foreground global lock."""
    def __init__(self,policy=None,clock=None):
        self.policy=policy or ResourcePolicy.from_env();self.clock=clock or time.monotonic
        self.lock=threading.Lock();self.active=0;self.last_query=0.;self.last_background=self.clock();self.latencies=deque(maxlen=256)
    @contextmanager
    def interactive(self):
        started=time.perf_counter()
        with self.lock:self.active+=1
        try:yield
        finally:
            with self.lock:
                self.active-=1;self.last_query=self.clock();self.latencies.append((time.perf_counter()-started)*1000)
    def background_allowed(self):
        with self.lock:
            now=self.clock()
            return now-self.last_background>=self.policy.background_max_wait_seconds or (self.active==0 and now-self.last_query>self.policy.background_cooldown_seconds)
    def background_started(self):
        with self.lock:self.last_background=self.clock()
    def batch_limit(self):
        with self.lock:return min(self.policy.vector_batch_limit,self.policy.foreground_vector_batch_limit) if self.active else self.policy.vector_batch_limit
    def status(self):
        with self.lock:values=sorted(self.latencies);active=self.active
        return {'active_queries':active,'background_yielding':not self.background_allowed(),'query_threads':self.policy.query_threads,'analysis_concurrency':self.policy.analysis_concurrency,'native_sampling_concurrency':1,'max_frames_per_video_batch':3,'vector_batch_limit':self.policy.vector_batch_limit,'background_max_wait_seconds':self.policy.background_max_wait_seconds,'preemption':'between bounded batches','enforcement':{'query_threads':'Ollama request option','analysis_concurrency':'worker semaphore','native_sampling':'atomic lease and in-flight gate','frame_limit':'validated ingress contract','vector_batch':'bounded upsert chunks','query_encoder_memory':'Docker Compose 1 GiB limit','qdrant_memory':'Docker Compose 1 GiB limit','native_model_memory':'not controlled by this governor'},'latency':{'samples':len(values),'p50_ms':values[len(values)//2] if values else None,'p95_ms':values[min(len(values)-1,int(len(values)*.95))] if values else None}}

class VectorIndex(Protocol):
    def upsert(self,space:str,record:dict)->None:...
    def upsert_many(self,space:str,records:list[dict])->None:...
    def delete(self,space:str,ids:list[str])->None:...
    def search(self,space:str,vector:list[float],limit:int,filters:dict)->list[dict]:...

class SQLiteVectorIndex:
    """Bounded-memory exact fallback for small installations; float32 vectors on disk."""
    def __init__(self,runtime):self.r=runtime
    def upsert(self,space,record):return self.upsert_many(space,[record])
    def upsert_many(self,space,records):
        with self.r.db() as db:
            for r in records:
                db.execute('UPDATE retrieval_records SET vector=? WHERE id=? AND space=?',(array('f',r['vector']).tobytes(),r['id'],space))
    def delete(self,space,ids):
        with self.r.db() as db:
            for identity in ids:
                db.execute('DELETE FROM retrieval_fts WHERE rowid IN (SELECT rowid FROM retrieval_records WHERE id=? AND space=?)',(identity,space));db.execute('DELETE FROM retrieval_records WHERE id=? AND space=?',(identity,space))
    def search(self,space,vector,limit,filters):
        query='SELECT r.id,r.vector FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision WHERE r.space=? AND r.vector IS NOT NULL';args=[space]
        for field,value in filters.items():
            if field=='orientation':
                query+=' AND r.asset_id IN (SELECT asset_id FROM asset_geometry WHERE orientation=?)';args.append(value)
            elif field=='scope':
                values=value if isinstance(value,list) else [value]
                query+=' AND r.asset_id IN (SELECT asset_id FROM asset_scopes WHERE visibility IN ('+','.join('?' for _ in values)+'))';args.extend(values)
            else:query+=' AND r.'+field+'=?';args.append(value)
        best=[];count=0
        with self.r.db() as db:
            for identity,blob in db.execute(query,args):
                count+=1
                if count>10000:raise ValueError('Exact vector capacity reached; configure the Qdrant backend')
                values=array('f');values.frombytes(blob)
                if len(values)!=len(vector):raise ValueError('Incompatible vector dimensions')
                score=sum(a*b for a,b in zip(vector,values))
                item=(score,identity)
                if len(best)<limit:heapq.heappush(best,item)
                elif item>best[0]:heapq.heapreplace(best,item)
        return [{'id':identity,'semantic_score':score} for score,identity in sorted(best,reverse=True)]

class QdrantVectorIndex:
    """Optional internal HNSW service; SQLite remains authoritative and rebuildable."""
    def __init__(self,url,key='',prefix='companion_',batch_limit=128):
        self.upsert_requests=0;self.upserted_points=0;self.batch_limit=batch_limit;self.url=url.rstrip('/');self.key=key;self.prefix=prefix;self.ready=set();self.rebuilt=set();self.lock=threading.Lock()
    def request(self,method,path,body=None,timeout=5):
        headers={'Content-Type':'application/json'}
        if self.key:headers['api-key']=self.key
        request=Request(self.url+path,data=canonical(body).encode() if body is not None else None,headers=headers,method=method)
        with urlopen(request,timeout=timeout) as response:raw=response.read(2_000_001)
        if len(raw)>2_000_000:raise ValueError('Vector service response exceeded limit')
        return json.loads(raw)
    def collection(self,space):return self.prefix+hashlib.sha256(space.encode()).hexdigest()[:24]
    def ensure(self,space):
        name=self.collection(space)
        with self.lock:
            if name in self.ready:return name
            try:self.request('GET','/collections/'+name)
            except HTTPError as error:
                if error.code!=404:raise
                self.request('PUT','/collections/'+name,{'vectors':{'size':json.loads(space)['dimensions'],'distance':'Cosine','on_disk':True},'hnsw_config':{'m':16,'ef_construct':100,'on_disk':True},'optimizers_config':{'max_optimization_threads':1}})
                self.rebuilt.add(space)
            for field in ('asset_id','revision','level','provider','scope','orientation'):
                self.request('PUT','/collections/'+name+'/index?wait=true',{'field_name':field,'field_schema':'keyword'})
            self.ready.add(name)
        return name
    def upsert(self,space,record):return self.upsert_many(space,[record])
    def upsert_many(self,space,records):
        name=self.ensure(space)
        for offset in range(0,len(records),self.batch_limit):
            points=[{'id':str(uuid.uuid5(uuid.NAMESPACE_URL,r['id'])),'vector':r['vector'],'payload':{**{k:r[k] for k in ('id','asset_id','revision','level','provider','scope')},'orientation':r.get('orientation','unknown')}} for r in records[offset:offset+self.batch_limit]]
            self.request('PUT','/collections/'+name+'/points?wait=true',{'points':points})
            self.upsert_requests+=1;self.upserted_points+=len(points)
    def delete(self,space,ids):
        name=self.ensure(space)
        self.request('POST','/collections/'+name+'/points/delete?wait=true',{'points':[str(uuid.uuid5(uuid.NAMESPACE_URL,i)) for i in ids]})
    def search(self,space,vector,limit,filters):
        name=self.collection(space)
        if name not in self.ready:raise ValueError('Vector index is warming')
        condition=[{'key':k,'match':({'any':v} if isinstance(v,list) else {'value':v})} for k,v in filters.items()]
        reply=self.request('POST','/collections/'+name+'/points/query',{'query':vector,'limit':limit,'with_payload':True,'filter':{'must':condition},'params':{'hnsw_ef':128}},timeout=.15)
        return [{'id':p['payload']['id'],'semantic_score':p['score']} for p in reply['result']['points']]

class Retrieval:
    def __init__(self,runtime):
        self.r=runtime;self.governor=ResourceGovernor();self.cache=OrderedDict();self.flights={};self.cache_lock=threading.Lock();self.sync_lock=threading.Lock();self.status_snapshot={'pending_index_records':None,'updated_at':None}
        self.backend=QdrantVectorIndex(os.environ['QDRANT_URL'],os.getenv('QDRANT_API_KEY',''),batch_limit=self.governor.policy.vector_batch_limit) if os.getenv('VECTOR_INDEX')=='qdrant' else SQLiteVectorIndex(runtime)
        with self.r.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS retrieval_records(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,space TEXT,level TEXT,provider TEXT,payload TEXT,vector BLOB,synced INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS retrieval_metadata(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS retrieval_deletions(space TEXT,id TEXT,PRIMARY KEY(space,id));
CREATE INDEX IF NOT EXISTS retrieval_space ON retrieval_records(space);
CREATE INDEX IF NOT EXISTS retrieval_asset_revision ON retrieval_records(asset_id,revision);
CREATE INDEX IF NOT EXISTS retrieval_pending ON retrieval_records(synced) WHERE vector IS NOT NULL;
CREATE INDEX IF NOT EXISTS retrieval_vector_space ON retrieval_records(space) WHERE vector IS NOT NULL;
CREATE TABLE IF NOT EXISTS context_nodes(node_id TEXT PRIMARY KEY,active INTEGER);
CREATE TABLE IF NOT EXISTS short_semantic_projections(id TEXT PRIMARY KEY,asset_id TEXT NOT NULL,revision TEXT NOT NULL,origin_key TEXT NOT NULL,inputs TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS asset_scopes(asset_id TEXT PRIMARY KEY,visibility TEXT NOT NULL,updated REAL);
CREATE TABLE IF NOT EXISTS asset_geometry(asset_id TEXT PRIMARY KEY,width INTEGER,height INTEGER,orientation TEXT);
CREATE INDEX IF NOT EXISTS geometry_orientation ON asset_geometry(orientation,asset_id);
CREATE VIRTUAL TABLE IF NOT EXISTS retrieval_fts USING fts5(id UNINDEXED,text,provider,level,asset_id,scope,tokenize='unicode61');''')
            db.executescript(POSTER_SCHEMA)
            db.executescript(POSTER_DESCRIPTION_SCHEMA)
            db.executescript(SUMMARY_SCHEMA)
            if not db.execute('SELECT 1 FROM retrieval_metadata WHERE key="geometry_v1"').fetchone():
                db.execute("INSERT OR REPLACE INTO asset_geometry SELECT DISTINCT n.asset_id,json_extract(n.payload,'$.width'),json_extract(n.payload,'$.height'),CASE WHEN json_extract(n.payload,'$.width')>json_extract(n.payload,'$.height') THEN 'landscape' WHEN json_extract(n.payload,'$.width')<json_extract(n.payload,'$.height') THEN 'portrait' ELSE 'square' END FROM native_assets n JOIN media_assets a ON a.id=n.asset_id AND a.revision=json_extract(n.payload,'$.revision')")
                db.execute('UPDATE retrieval_records SET synced=0 WHERE asset_id IN (SELECT asset_id FROM asset_geometry) AND vector IS NOT NULL')
                db.execute('INSERT INTO retrieval_metadata VALUES("geometry_v1","1")')
                db.commit()
            if not db.execute('SELECT 1 FROM retrieval_metadata WHERE key="fts_fields_v3"').fetchone():
                db.execute('BEGIN IMMEDIATE')
                db.execute('DROP TABLE retrieval_fts')
                db.execute("CREATE VIRTUAL TABLE retrieval_fts USING fts5(id UNINDEXED,text,provider,level,asset_id,scope,tokenize='unicode61')")
                db.execute("INSERT INTO retrieval_fts(rowid,id,text,provider,level,asset_id,scope) SELECT r.rowid,r.id,json_extract(r.payload,'$.value'),r.provider,r.level,r.asset_id,coalesce(s.visibility,'private') FROM retrieval_records r LEFT JOIN asset_scopes s ON s.asset_id=r.asset_id")
                db.execute("INSERT INTO retrieval_fts(retrieval_fts,rank) VALUES('rank','bm25(0,1,0,0,0,0)')")
                db.execute('INSERT INTO retrieval_metadata VALUES("fts_fields_v3","1")')
            # Recover existing observations without model calls or source access.
            migrated=db.execute('SELECT 1 FROM retrieval_metadata WHERE key="legacy_migrated"').fetchone()
            rows=[] if migrated else db.execute('SELECT id,asset_id,revision,space,vector,payload FROM media_embeddings WHERE id NOT IN (SELECT id FROM retrieval_records)').fetchall()
            for identity,asset,revision,space,vector,payload in rows:
                observation=json.loads(payload)
                self._write(db,identity,asset,revision,space,observation.get('level','L0'),'apple_photos',observation,json.loads(vector))
            db.execute('INSERT OR IGNORE INTO retrieval_metadata VALUES("legacy_migrated","1")')
            for asset,revision,filename,provider in db.execute('SELECT id,revision,filename,source FROM media_assets').fetchall():
                self._invalidate(db,asset,revision)
                self._write(db,'asset:'+asset,asset,revision,'','L0',provider,{'value':filename,'level':'L0','start_seconds':0,'end_seconds':0,'coverage':'metadata_only'},None)

    def _write(self,db,identity,asset,revision,space,level,provider,payload,vector):
        active=db.execute('SELECT active FROM context_nodes WHERE node_id=?',(identity,)).fetchone()
        if active and not active[0]:return
        encoded=canonical(payload);blob=array('f',vector).tobytes() if vector is not None else None
        existing=db.execute('SELECT revision,space,payload,vector FROM retrieval_records WHERE id=?',(identity,)).fetchone()
        if existing and tuple(existing)==(revision,space,encoded,blob):return
        if existing:
            rowid=db.execute('SELECT rowid FROM retrieval_records WHERE id=?',(identity,)).fetchone()[0]
            db.execute('DELETE FROM retrieval_fts WHERE rowid=?',(rowid,))
        db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?,?,?,?,?,0) ON CONFLICT(id) DO UPDATE SET asset_id=excluded.asset_id,revision=excluded.revision,space=excluded.space,level=excluded.level,provider=excluded.provider,payload=excluded.payload,vector=excluded.vector,synced=0',(identity,asset,revision,space,level,provider,encoded,blob))
        rowid=db.execute('SELECT rowid FROM retrieval_records WHERE id=?',(identity,)).fetchone()[0]
        scope=db.execute('SELECT visibility FROM asset_scopes WHERE asset_id=?',(asset,)).fetchone()
        db.execute('INSERT INTO retrieval_fts(rowid,id,text,provider,level,asset_id,scope) VALUES(?,?,?,?,?,?,?)',(rowid,identity,payload['value'],provider,level,asset,scope[0] if scope else 'private'))

    def short_projection_valid(self,db,identity):
        """Check authoritative source records, revision and native authorization."""
        return bool(db.execute("""SELECT 1 FROM short_semantic_projections p
            JOIN retrieval_records r ON r.id=p.id AND r.asset_id=p.asset_id AND r.revision=p.revision
            JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision
            JOIN media_analysis m ON m.key=p.origin_key AND m.asset_id=p.asset_id AND m.revision=p.revision AND m.state='completed'
            JOIN native_jobs j ON j.key=m.key JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
            JOIN native_assets n ON n.asset_id=p.asset_id AND n.agent_id=j.agent_id
            JOIN retrieval_records origin ON origin.id=p.origin_key||':0' AND origin.asset_id=p.asset_id AND origin.revision=p.revision
            LEFT JOIN context_nodes c ON c.node_id=r.id
            WHERE p.id=? AND p.state='active' AND coalesce(c.active,1)=1
            AND n.local_id=json_extract(j.payload,'$.local_identifier') AND json_extract(n.payload,'$.revision')=p.revision
            AND r.vector IS NOT NULL AND r.vector=origin.vector AND r.space=origin.space
            AND r.level='L1' AND json_extract(r.payload,'$.predicate')='sampled_interval_description'
            AND json_extract(r.payload,'$.value')=json_extract(origin.payload,'$.value')
            AND json_array_length(p.inputs)=4
            AND NOT EXISTS(SELECT 1 FROM json_each(p.inputs) x WHERE NOT EXISTS(
                SELECT 1 FROM retrieval_records s LEFT JOIN context_nodes sc ON sc.node_id=s.id
                WHERE s.id=json_extract(x.value,'$.id') AND s.asset_id=p.asset_id AND s.revision=p.revision
                AND s.payload=json_extract(x.value,'$.payload') AND s.space=json_extract(x.value,'$.space')
                AND s.vector IS NOT NULL AND coalesce(sc.active,1)=1))""",(identity,)).fetchone())

    def scope(self,asset_id):
        with self.r.db() as db:row=db.execute('SELECT visibility FROM asset_scopes WHERE asset_id=?',(asset_id,)).fetchone()
        value=row[0] if row else 'private'
        return {'visibility':value,'commercial_candidate':value=='commercial_candidate','rights_clearance':'unknown','publishing_allowed':False}

    def can_access(self,asset_id,audience='operator'):
        if audience=='operator':return True
        with self.r.db() as db:
            row=db.execute('SELECT s.visibility FROM media_assets a LEFT JOIN asset_scopes s ON s.asset_id=a.id WHERE a.id=?',(asset_id,)).fetchone()
        if not row:return False
        # An absent classification permits authenticated owner retrieval. An
        # explicit private classification remains a denial for that surface.
        if audience=='personal_mcp':return row[0] is None or row[0] in ('personal','commercial_candidate')
        return row[0] in ('personal','commercial_candidate')

    def _deactivate(self,db,identity):
        row=db.execute('SELECT rowid,space FROM retrieval_records WHERE id=?',(identity,)).fetchone()
        if not row:return
        if row[1]:db.execute('INSERT OR IGNORE INTO retrieval_deletions VALUES(?,?)',(row[1],identity))
        db.execute('DELETE FROM retrieval_fts WHERE rowid=?',(row[0],))
        db.execute('DELETE FROM retrieval_records WHERE id=?',(identity,))

    def set_scope(self,asset_id,value):
        if value not in ('private','personal','commercial_candidate'):raise ValueError('Unknown privacy boundary')
        self.r.get(asset_id)
        with self.r.db() as db:
            prior=db.execute('SELECT visibility FROM asset_scopes WHERE asset_id=?',(asset_id,)).fetchone()
            if prior and prior[0]==value:return self.scope(asset_id)
            db.execute('INSERT OR REPLACE INTO asset_scopes VALUES(?,?,?)',(asset_id,value,time.time()))
            rows=db.execute('SELECT rowid,id,payload,provider,level FROM retrieval_records WHERE asset_id=?',(asset_id,)).fetchall()
            for rowid,identity,payload,provider,level in rows:
                db.execute('DELETE FROM retrieval_fts WHERE rowid=?',(rowid,))
                db.execute('INSERT INTO retrieval_fts(rowid,id,text,provider,level,asset_id,scope) VALUES(?,?,?,?,?,?,?)',(rowid,identity,json.loads(payload)['value'],provider,level,asset_id,value))
            db.execute('UPDATE retrieval_records SET synced=0 WHERE asset_id=? AND vector IS NOT NULL',(asset_id,))
        return self.scope(asset_id)

    def _invalidate(self,db,asset,revision):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_caption_lineage'").fetchone():
            db.execute("UPDATE prepared_caption_lineage SET state='source_changed' WHERE asset_id=? AND revision!=? AND state='active'",(asset,revision))
        db.execute("UPDATE prepared_poster_lineage SET state='source_changed' WHERE asset_id=? AND revision!=? AND state='active'",(asset,revision))
        db.execute("UPDATE prepared_poster_description_lineage SET state='source_changed' WHERE asset_id=? AND revision!=? AND state='active'",(asset,revision))
        db.execute("UPDATE prepared_caption_summary_lineage SET state='invalidated' WHERE asset_id=? AND revision!=? AND state='active'",(asset,revision))
        stale=db.execute('SELECT rowid,id,space FROM retrieval_records WHERE asset_id=? AND revision!=?',(asset,revision)).fetchall()
        for rowid,identity,space in stale:
            if space:db.execute('INSERT OR IGNORE INTO retrieval_deletions VALUES(?,?)',(space,identity))
            db.execute('DELETE FROM retrieval_fts WHERE rowid=?',(rowid,));db.execute('DELETE FROM retrieval_records WHERE id=?',(identity,))

    def upsert_metadata(self,asset):
        with self.r.db() as db:
            self._invalidate(db,asset['asset_id'],asset['revision'])
            geometry=asset.get('geometry')
            if geometry:
                values=(geometry['width'],geometry['height'],geometry['orientation'])
                old=db.execute('SELECT width,height,orientation FROM asset_geometry WHERE asset_id=?',(asset['asset_id'],)).fetchone()
                if not old or tuple(old)!=values:
                    db.execute('INSERT OR REPLACE INTO asset_geometry VALUES(?,?,?,?)',(asset['asset_id'],*values))
                    db.execute('UPDATE retrieval_records SET synced=0 WHERE asset_id=? AND vector IS NOT NULL',(asset['asset_id'],))
            self._write(db,'asset:'+asset['asset_id'],asset['asset_id'],asset['revision'],'','L0',asset['source'],{'value':asset['filename'],'level':'L0','start_seconds':0,'end_seconds':0,'coverage':'metadata_only'},None)

    def upsert_observations(self,report,key):
        with self.r.db() as db:
            for i,o in enumerate(report['observations']):
                if db.execute('SELECT 1 FROM retrieval_records WHERE id=? AND revision=? AND vector IS NOT NULL',(key+':'+str(i),report['revision'])).fetchone():continue
                self._write(db,key+':'+str(i),report['asset_id'],report['revision'],'',o['level'],'apple_photos',o,None)

    def upsert(self,space,record):return self.upsert_many(space,[record])
    def upsert_many(self,space,records):
        with self.r.db() as db:
            for r in records:self._write(db,r['id'],r['asset_id'],r['revision'],space,r['level'],r['provider'],r['payload'],r['vector'])
        # Durable outbox: remote failure does not discard observations or embeddings.
        self.reconcile()

    def reconcile(self):
        if not self.governor.background_allowed():return
        if not self.sync_lock.acquire(blocking=False):return
        self.governor.background_started()
        limit=self.governor.batch_limit()
        try:
            if isinstance(self.backend,QdrantVectorIndex):
                with self.r.db() as db:spaces=[r[0] for r in db.execute('SELECT DISTINCT space FROM retrieval_records WHERE vector IS NOT NULL LIMIT 32')]
                for space in spaces:self.backend.ensure(space)
                for space in tuple(self.backend.rebuilt):
                    with self.r.db() as db:db.execute('UPDATE retrieval_records SET synced=0 WHERE space=?',(space,))
                    self.backend.rebuilt.discard(space)
            with self.r.db() as db:deletions=db.execute('SELECT space,id FROM retrieval_deletions LIMIT 128').fetchall()
            for space,identity in deletions:
                self.backend.delete(space,[identity])
                with self.r.db() as db:db.execute('DELETE FROM retrieval_deletions WHERE space=? AND id=?',(space,identity))
            with self.r.db() as db:rows=db.execute("SELECT r.id,r.asset_id,r.revision,r.space,r.level,r.provider,r.vector,coalesce(s.visibility,'private'),coalesce(g.orientation,'unknown') FROM retrieval_records r LEFT JOIN asset_scopes s ON s.asset_id=r.asset_id LEFT JOIN asset_geometry g ON g.asset_id=r.asset_id WHERE r.synced=0 AND r.vector IS NOT NULL LIMIT ?",(limit,)).fetchall()
            groups={}
            for i,a,rev,space,level,provider,blob,scope,orientation in rows:
                vector=array('f');vector.frombytes(blob)
                groups.setdefault(space,[]).append({'id':i,'asset_id':a,'revision':rev,'level':level,'provider':provider,'scope':scope,'orientation':orientation,'vector':list(vector)})
            for space,records in groups.items():
                self.backend.upsert_many(space,records)
                with self.r.db() as db:
                    for r in records:db.execute('UPDATE retrieval_records SET synced=1 WHERE id=? AND revision=? AND space=? AND vector=?',(r['id'],r['revision'],space,array('f',r['vector']).tobytes()))
        finally:
            self.sync_lock.release()
            with self.r.db() as db:pending=db.execute('SELECT count(*) FROM retrieval_records WHERE vector IS NOT NULL AND synced=0').fetchone()[0]
            self.status_snapshot={'pending_index_records':pending,'updated_at':time.time()}

    def delete(self,space,ids):
        # Remove authority first. Stale remote hits are always filtered against SQLite.
        with self.r.db() as db:
            for identity in ids:
                db.execute('DELETE FROM retrieval_fts WHERE rowid IN (SELECT rowid FROM retrieval_records WHERE id=?)',(identity,));db.execute('DELETE FROM retrieval_records WHERE id=?',(identity,))
                db.execute('INSERT OR IGNORE INTO retrieval_deletions VALUES(?,?)',(space,identity))
        self.reconcile()

    def query_vector(self,space,query,embed):
        key=space+'\n'+' '.join(query.split()).casefold();now=time.monotonic()
        with self.cache_lock:
            cached=self.cache.get(key)
            if cached and now-cached[0]<600:
                self.cache.move_to_end(key);return cached[1],True
            flight=self.flights.get(key);owner=flight is None
            if owner:flight=Future();self.flights[key]=flight
        if not owner:return flight.result(timeout=.15),True
        try:
            vector=embed(query)
            with self.cache_lock:
                self.cache[key]=(now,vector)
                while len(self.cache)>256:self.cache.popitem(last=False)
            flight.set_result(vector)
            return vector,False
        except Exception as error:
            flight.set_exception(error);raise
        finally:
            with self.cache_lock:self.flights.pop(key,None)

    def availability(self,db,asset_id,provider):
        if provider!='apple_photos':return {'state':'unknown','resolve_on_selection':True}
        row=db.execute("SELECT max(a.last_seen) FROM native_assets n JOIN media_agents a ON a.id=n.agent_id JOIN media_assets m ON m.id=n.asset_id AND m.revision=CASE WHEN json_valid(n.payload) THEN json_extract(n.payload,'$.revision') END WHERE n.asset_id=? AND a.revoked=0",(asset_id,)).fetchone()
        seen=row[0] if row else None
        return {'state':'agent_online' if seen and time.time()-seen<45 else 'disconnected','observed_at':seen,'browser_playback':'unverified'}

    def search(self,space,vector,query,limit=20,filters=None,audience="operator"):
        started=time.perf_counter();filters=dict(filters or {});connection_wait_ms=0
        media_type=filters.pop('media_type',None)
        if media_type not in (None,'video','image'):raise ValueError('Invalid media type')
        if any(k not in ('asset_id','level','provider','scope','orientation') for k in filters):raise ValueError('Unsupported retrieval filter')
        semantic=[];unavailable=None
        try:
            if vector:semantic=self.backend.search(space,vector,min(200,max(20,limit*4)),filters)
            else:unavailable='Query embeddings unavailable; lexical results only'
        except Exception:unavailable='Vector backend unavailable; lexical results only'
        vector_done=time.perf_counter()
        words=re.findall(r'\w+',query,flags=re.UNICODE)[:16]
        lexical=[]
        if words:
            expression='text:('+' OR '.join('"'+w+'"' for w in words)+')'
            opening=time.perf_counter()
            with self.r.db() as db:
                connection_wait_ms+=(time.perf_counter()-opening)*1000
                for field,value in filters.items():
                    if field=='orientation':continue
                    values=value if isinstance(value,list) else [value]
                    expression+=' AND '+field+':('+' OR '.join('"'+str(v).replace('"','""')+'"' for v in values)+')'
                orientation_sql=' AND asset_id IN (SELECT asset_id FROM asset_geometry WHERE orientation=?)' if filters.get('orientation') else ''
                args=[expression]+([filters['orientation']] if filters.get('orientation') else [])
                sql="SELECT f.id FROM (SELECT rowid,id FROM retrieval_fts WHERE retrieval_fts MATCH ?"+orientation_sql+" ORDER BY rank LIMIT 100) f JOIN retrieval_records r ON r.rowid=f.rowid JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision"
                lexical=[{'id':row[0]} for row in db.execute(sql,args)]
        lexical_done=time.perf_counter()
        ranked={}
        for label,items in (('semantic',semantic),('lexical',lexical)):
            for rank,item in enumerate(items):
                entry=ranked.setdefault(item['id'],{'rrf':0,'signals':{}});entry['rrf']+=1/(60+rank+1)
                entry['signals'][label]=item.get('semantic_score',{'rank':rank+1})
        fusion_done=time.perf_counter()
        matches=[]
        opening=time.perf_counter()
        with self.r.db() as db:
            connection_wait_ms+=(time.perf_counter()-opening)*1000
            for identity,ranks in sorted(ranked.items(),key=lambda x:x[1]['rrf'],reverse=True)[:200]:
                row=db.execute("SELECT r.asset_id,r.payload,a.filename,a.source,r.revision,coalesce(s.visibility,'private'),(SELECT CASE WHEN count(*)=count(CASE WHEN json_valid(n.payload) THEN CASE WHEN json_type(n.payload,'$.duration') IN ('integer','real') AND json_extract(n.payload,'$.duration')>0 AND json_extract(n.payload,'$.duration')<1000000000000 THEN json_extract(n.payload,'$.duration') END END) AND count(DISTINCT CASE WHEN json_valid(n.payload) THEN CASE WHEN json_type(n.payload,'$.duration') IN ('integer','real') AND json_extract(n.payload,'$.duration')>0 AND json_extract(n.payload,'$.duration')<1000000000000 THEN json_extract(n.payload,'$.duration') END END)=1 THEN max(CASE WHEN json_valid(n.payload) THEN CASE WHEN json_type(n.payload,'$.duration') IN ('integer','real') AND json_extract(n.payload,'$.duration')>0 AND json_extract(n.payload,'$.duration')<1000000000000 THEN json_extract(n.payload,'$.duration') END END) ELSE NULL END FROM native_assets n JOIN media_agents ag ON ag.id=n.agent_id AND ag.revoked=0 WHERE n.asset_id=r.asset_id AND CASE WHEN json_valid(n.payload) THEN json_extract(n.payload,'$.revision') END=r.revision),g.width,g.height,g.orientation,s.visibility FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision LEFT JOIN asset_scopes s ON s.asset_id=r.asset_id LEFT JOIN context_nodes c ON c.node_id=r.id LEFT JOIN asset_geometry g ON g.asset_id=r.asset_id WHERE r.id=? AND coalesce(c.active,1)=1",(identity,)).fetchone()
                if not row:continue
                if ':speech:' in identity:
                    if audience!='operator':continue
                    try:from .transcription import speech_record_active
                    except ImportError:from transcription import speech_record_active
                    if not speech_record_active(db,identity,row[0],row[4],json.loads(row[1])):continue
                if identity.endswith(':prepared-caption-v1') and not prepared_caption_active(db,identity):continue
                if identity.endswith(':prepared-caption-summary-v1') and (audience!='operator' or not prepared_summary_active(db,identity)):continue
                if identity.endswith(':prepared-poster-v1') and (audience!='operator' or 'semantic' not in ranks['signals'] or not prepared_poster_active(db,identity)):continue
                if identity.endswith(':prepared-poster-description-v1') and (audience!='operator' or not prepared_poster_description_active(db,identity)):continue
                projection=None
                if identity.endswith(':short-interval-v1'):
                    if not self.short_projection_valid(db,identity):continue
                    projection={'version':'short-interval-v1','source_record_id':identity[:64]+':0','independent_evidence':False}
                if media_type:
                    if row[3]=='apple_photos':
                        if not db.execute("""SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                            WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=? AND coalesce(json_extract(n.payload,'$.media_type'),'video')=?""",(row[0],row[4],media_type)).fetchone():continue
                    elif media_type!='video':continue
                if audience=='personal_mcp' and row[10] not in (None,'personal','commercial_candidate'):continue
                if filters.get('orientation') and row[9]!=filters['orientation']:continue
                matches.append({'geometry':{'width':row[7],'height':row[8],'orientation':row[9]},'node_id':identity,'asset_id':row[0],'observation':json.loads(row[1]),'filename':row[2],'provider':row[3],'revision':row[4],'visibility':row[5],'duration':row[6],'score':ranks['rrf'],'signals':ranks['signals'],'availability':self.availability(db,row[0],row[3])})
                if projection is not None:matches[-1]['projection']=projection
                if len(matches)>=limit:break
            hydration_done=time.perf_counter()
            pending=self.status_snapshot['pending_index_records']
        return {'matches':matches,'ranking':'reciprocal rank fusion of cosine and FTS5 BM25; not confidence','backend':type(self.backend).__name__,'pending_index_records':pending,'degraded_reason':unavailable,'retrieval_ms':(time.perf_counter()-started)*1000,'timings':{'vector_ms':(vector_done-started)*1000,'lexical_ms':(lexical_done-vector_done)*1000,'fusion_ms':(fusion_done-lexical_done)*1000,'hydration_ms':(hydration_done-fusion_done)*1000,'cached_status_ms':(time.perf_counter()-hydration_done)*1000,'connection_wait_ms':connection_wait_ms},'candidates':{'semantic':len(semantic),'lexical':len(lexical),'fused':len(ranked),'returned':len(matches)}}
