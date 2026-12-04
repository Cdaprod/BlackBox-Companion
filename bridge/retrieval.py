"""Persistent hybrid retrieval. Search never resolves source media or invokes vision."""
from array import array
from collections import OrderedDict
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


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)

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
        for field,value in filters.items():query+=' AND r.'+field+'=?';args.append(value)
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
    def __init__(self,url,key='',prefix='companion_'):
        self.url=url.rstrip('/');self.key=key;self.prefix=prefix;self.ready=set();self.rebuilt=set();self.lock=threading.Lock()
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
                for field in ('asset_id','revision','level','provider'):
                    self.request('PUT','/collections/'+name+'/index?wait=true',{'field_name':field,'field_schema':'keyword'})
            self.ready.add(name)
        return name
    def upsert(self,space,record):return self.upsert_many(space,[record])
    def upsert_many(self,space,records):
        name=self.ensure(space)
        for offset in range(0,len(records),128):
            points=[{'id':str(uuid.uuid5(uuid.NAMESPACE_URL,r['id'])),'vector':r['vector'],'payload':{k:r[k] for k in ('id','asset_id','revision','level','provider')}} for r in records[offset:offset+128]]
            self.request('PUT','/collections/'+name+'/points?wait=true',{'points':points})
    def delete(self,space,ids):
        name=self.ensure(space)
        self.request('POST','/collections/'+name+'/points/delete?wait=true',{'points':[str(uuid.uuid5(uuid.NAMESPACE_URL,i)) for i in ids]})
    def search(self,space,vector,limit,filters):
        name=self.collection(space)
        if name not in self.ready:raise ValueError('Vector index is warming')
        condition=[{'key':k,'match':{'value':v}} for k,v in filters.items()]
        reply=self.request('POST','/collections/'+name+'/points/query',{'query':vector,'limit':limit,'with_payload':True,'filter':{'must':condition},'params':{'hnsw_ef':128}},timeout=.08)
        return [{'id':p['payload']['id'],'semantic_score':p['score']} for p in reply['result']['points']]

class Retrieval:
    def __init__(self,runtime):
        self.r=runtime;self.cache=OrderedDict();self.flights={};self.cache_lock=threading.Lock();self.sync_lock=threading.Lock()
        self.backend=QdrantVectorIndex(os.environ['QDRANT_URL'],os.getenv('QDRANT_API_KEY','')) if os.getenv('VECTOR_INDEX')=='qdrant' else SQLiteVectorIndex(runtime)
        with self.r.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS retrieval_records(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,space TEXT,level TEXT,provider TEXT,payload TEXT,vector BLOB,synced INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS retrieval_metadata(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS retrieval_deletions(space TEXT,id TEXT,PRIMARY KEY(space,id));
CREATE INDEX IF NOT EXISTS retrieval_space ON retrieval_records(space);
CREATE VIRTUAL TABLE IF NOT EXISTS retrieval_fts USING fts5(id UNINDEXED,text,tokenize='unicode61');''')
            if not db.execute('SELECT 1 FROM retrieval_metadata WHERE key="fts_rowid_v2"').fetchone():
                db.execute('DELETE FROM retrieval_fts')
                db.execute("INSERT INTO retrieval_fts(rowid,id,text) SELECT rowid,id,json_extract(payload,'$.value') FROM retrieval_records")
                db.execute('INSERT INTO retrieval_metadata VALUES("fts_rowid_v2","1")')
            # Recover existing observations without model calls or source access.
            migrated=db.execute('SELECT 1 FROM retrieval_metadata WHERE key="legacy_migrated"').fetchone()
            rows=[] if migrated else db.execute('SELECT id,asset_id,revision,space,vector,payload FROM media_embeddings WHERE id NOT IN (SELECT id FROM retrieval_records)').fetchall()
            for identity,asset,revision,space,vector,payload in rows:
                observation=json.loads(payload)
                self._write(db,identity,asset,revision,space,observation.get('level','L0'),'apple_photos',observation,json.loads(vector))
            db.execute('INSERT OR IGNORE INTO retrieval_metadata VALUES("legacy_migrated","1")')
            for asset,revision,filename,provider in db.execute('SELECT id,revision,filename,source FROM media_assets').fetchall():
                self._write(db,'asset:'+asset,asset,revision,'','L0',provider,{'value':filename,'level':'L0','start_seconds':0,'end_seconds':0,'coverage':'metadata_only'},None)

    def _write(self,db,identity,asset,revision,space,level,provider,payload,vector):
        encoded=canonical(payload);blob=array('f',vector).tobytes() if vector is not None else None
        existing=db.execute('SELECT revision,space,payload,vector FROM retrieval_records WHERE id=?',(identity,)).fetchone()
        if existing and tuple(existing)==(revision,space,encoded,blob):return
        if existing:
            rowid=db.execute('SELECT rowid FROM retrieval_records WHERE id=?',(identity,)).fetchone()[0]
            db.execute('DELETE FROM retrieval_fts WHERE rowid=?',(rowid,))
        db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?,?,?,?,?,0) ON CONFLICT(id) DO UPDATE SET asset_id=excluded.asset_id,revision=excluded.revision,space=excluded.space,level=excluded.level,provider=excluded.provider,payload=excluded.payload,vector=excluded.vector,synced=0',(identity,asset,revision,space,level,provider,encoded,blob))
        rowid=db.execute('SELECT rowid FROM retrieval_records WHERE id=?',(identity,)).fetchone()[0]
        db.execute('INSERT INTO retrieval_fts(rowid,id,text) VALUES(?,?,?)',(rowid,identity,payload['value']))

    def upsert_metadata(self,asset):
        with self.r.db() as db:self._write(db,'asset:'+asset['asset_id'],asset['asset_id'],asset['revision'],'','L0',asset['source'],{'value':asset['filename'],'level':'L0','start_seconds':0,'end_seconds':0,'coverage':'metadata_only'},None)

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
        if not self.sync_lock.acquire(blocking=False):return
        try:
            if isinstance(self.backend,QdrantVectorIndex):
                with self.r.db() as db:spaces=[r[0] for r in db.execute('SELECT DISTINCT space FROM retrieval_records WHERE vector IS NOT NULL LIMIT 32')]
                for space in spaces:self.backend.ensure(space)
                for space in tuple(self.backend.rebuilt):
                    with self.r.db() as db:db.execute('UPDATE retrieval_records SET synced=0 WHERE space=?',(space,))
                    self.backend.rebuilt.discard(space)
            with self.r.db() as db:
                stale=db.execute('SELECT r.id,r.space FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id WHERE r.revision!=a.revision LIMIT 128').fetchall()
                for identity,space in stale:
                    if space:db.execute('INSERT OR IGNORE INTO retrieval_deletions VALUES(?,?)',(space,identity))
                    db.execute('DELETE FROM retrieval_fts WHERE rowid IN (SELECT rowid FROM retrieval_records WHERE id=?)',(identity,));db.execute('DELETE FROM retrieval_records WHERE id=?',(identity,))
            with self.r.db() as db:deletions=db.execute('SELECT space,id FROM retrieval_deletions LIMIT 128').fetchall()
            for space,identity in deletions:
                self.backend.delete(space,[identity])
                with self.r.db() as db:db.execute('DELETE FROM retrieval_deletions WHERE space=? AND id=?',(space,identity))
            with self.r.db() as db:rows=db.execute('SELECT id,asset_id,revision,space,level,provider,vector FROM retrieval_records WHERE synced=0 AND vector IS NOT NULL LIMIT 128').fetchall()
            groups={}
            for i,a,rev,space,level,provider,blob in rows:
                vector=array('f');vector.frombytes(blob)
                groups.setdefault(space,[]).append({'id':i,'asset_id':a,'revision':rev,'level':level,'provider':provider,'vector':list(vector)})
            for space,records in groups.items():
                self.backend.upsert_many(space,records)
                with self.r.db() as db:
                    for r in records:db.execute('UPDATE retrieval_records SET synced=1 WHERE id=? AND revision=? AND space=? AND vector=?',(r['id'],r['revision'],space,array('f',r['vector']).tobytes()))
        finally:self.sync_lock.release()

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
        row=db.execute('SELECT max(a.last_seen) FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0',(asset_id,)).fetchone()
        seen=row[0] if row else None
        return {'state':'agent_online' if seen and time.time()-seen<45 else 'disconnected','observed_at':seen,'browser_playback':'unverified'}

    def search(self,space,vector,query,limit=20,filters=None):
        started=time.perf_counter();filters=filters or {}
        if any(k not in ('asset_id','level','provider') for k in filters):raise ValueError('Unsupported retrieval filter')
        semantic=[];unavailable=None
        try:
            if vector:semantic=self.backend.search(space,vector,min(200,max(20,limit*4)),filters)
            else:unavailable='Query embeddings unavailable; lexical results only'
        except Exception:unavailable='Vector backend unavailable; lexical results only'
        words=re.findall(r'\w+',query,flags=re.UNICODE)[:16]
        lexical=[]
        if words:
            expression=' OR '.join('"'+w+'"' for w in words)
            with self.r.db() as db:
                sql='SELECT f.id FROM retrieval_fts f JOIN retrieval_records r ON r.id=f.id JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision WHERE retrieval_fts MATCH ?'
                args=[expression]
                for field,value in filters.items():sql+=' AND r.'+field+'=?';args.append(value)
                lexical=[{'id':row[0]} for row in db.execute(sql+' ORDER BY f.rank LIMIT 100',args)]
        ranked={}
        for label,items in (('semantic',semantic),('lexical',lexical)):
            for rank,item in enumerate(items):
                entry=ranked.setdefault(item['id'],{'rrf':0,'signals':{}});entry['rrf']+=1/(60+rank+1)
                entry['signals'][label]=item.get('semantic_score',{'rank':rank+1})
        matches=[]
        with self.r.db() as db:
            for identity,ranks in sorted(ranked.items(),key=lambda x:x[1]['rrf'],reverse=True)[:200]:
                row=db.execute('SELECT r.asset_id,r.payload,a.filename,a.source FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision WHERE r.id=?',(identity,)).fetchone()
                if not row:continue
                matches.append({'node_id':identity,'asset_id':row[0],'observation':json.loads(row[1]),'filename':row[2],'provider':row[3],'score':ranks['rrf'],'signals':ranks['signals'],'availability':self.availability(db,row[0],row[3])})
                if len(matches)>=limit:break
            pending=db.execute('SELECT count(*) FROM retrieval_records WHERE vector IS NOT NULL AND synced=0').fetchone()[0]
        return {'matches':matches,'ranking':'reciprocal rank fusion of cosine and FTS5 BM25; not confidence','backend':type(self.backend).__name__,'pending_index_records':pending,'degraded_reason':unavailable,'retrieval_ms':(time.perf_counter()-started)*1000}
