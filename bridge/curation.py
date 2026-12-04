"""Destination-independent operator context and privacy boundaries. No media decoding."""
import asyncio
import hashlib
import json
import time
from typing import Literal
from fastapi import HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field
try:
    from .media_intelligence import Observation
except ImportError:
    from media_intelligence import Observation

class Fact(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    kind:Literal['subjects','person_count','activity','food','location','event','context']
    value:str=Field(min_length=1,max_length=2000)

class Context(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:str=Field(min_length=1,max_length=200)
    facts:list[Fact]=Field(min_length=1,max_length=12)
    confirmed:Literal[True]
    visibility:Literal['private','personal','commercial_candidate']='private'
    provenance:str=Field(default='Operator confirmed in Companion',min_length=1,max_length=1000)

class Scope(BaseModel):
    visibility:Literal['private','personal','commercial_candidate']
    revision:str

class Curation:
    def __init__(self,runtime,intelligence):
        self.r=runtime;self.intelligence=intelligence
        with self.r.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS asset_contexts(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,payload TEXT,state TEXT,updated REAL,error TEXT);
CREATE TABLE IF NOT EXISTS context_current(asset_id TEXT,revision TEXT,kind TEXT,node_id TEXT,PRIMARY KEY(asset_id,revision,kind));
CREATE TABLE IF NOT EXISTS context_nodes(node_id TEXT PRIMARY KEY,active INTEGER);
CREATE TABLE IF NOT EXISTS context_proposals(id TEXT PRIMARY KEY,asset_id TEXT,payload TEXT,created REAL);''')

    def confirm(self,asset_id,body):
        asset=self.r.get(asset_id)
        if asset['revision']!=body.revision:raise ValueError('Source revision changed; review context again')
        if len({f.kind for f in body.facts})!=len(body.facts):raise ValueError('Use one value per context field')
        fields=sorted([f.model_dump() for f in body.facts],key=lambda f:f['kind'])
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current={r[0]:r[1] for r in db.execute('SELECT kind,node_id FROM context_current WHERE asset_id=? AND revision=?',(asset_id,body.revision))}
            changed=[];predecessors=[]
            for fact in fields:
                node=current.get(fact['kind']);old_value=None
                if node:
                    old=db.execute('SELECT payload FROM asset_contexts WHERE id=?',(node[:64],)).fetchone()
                    if old:
                        old_fact=next((f for f in json.loads(old[0]).get('facts',[]) if f['kind']==fact['kind']),None)
                        old_value=old_fact['value'] if old_fact else None
                if old_value!=fact['value']:
                    changed.append(fact);predecessors.append(node)
            if changed:
                fields=changed
                key=hashlib.sha256(json.dumps({'asset_id':asset_id,'revision':body.revision,'facts':fields,'predecessors':predecessors,'provenance':body.provenance,'version':1},sort_keys=True).encode()).hexdigest()
            else:key=current[fields[0]['kind']][:64]
            prior=db.execute('SELECT state FROM asset_contexts WHERE id=?',(key,)).fetchone()
            if prior and changed:
                key=hashlib.sha256((key+':'+str(time.time_ns())).encode()).hexdigest();prior=None
            if prior and prior[0]=='error':db.execute('UPDATE asset_contexts SET state="queued",error=NULL WHERE id=?',(key,))
            if not prior:
                if db.execute('SELECT count(*) FROM asset_contexts WHERE state IN ("queued","running")').fetchone()[0]>=100:raise ValueError('Context indexing queue is full')
                row=db.execute('SELECT payload FROM native_assets WHERE asset_id=? LIMIT 1',(asset_id,)).fetchone()
                duration=json.loads(row[0])['duration'] if row else 0
                observations=[]
                for i,f in enumerate(fields):
                    node=key+':'+str(i)
                    old=db.execute('SELECT node_id FROM context_current WHERE asset_id=? AND revision=? AND kind=?',(asset_id,body.revision,f['kind'])).fetchone()
                    if old:
                        db.execute('INSERT OR REPLACE INTO context_nodes VALUES(?,0)',(old[0],))
                        self.intelligence.retrieval._deactivate(db,old[0])
                    db.execute('INSERT OR REPLACE INTO context_current VALUES(?,?,?,?)',(asset_id,body.revision,f['kind'],node))
                    db.execute('INSERT OR REPLACE INTO context_nodes VALUES(?,1)',(node,))
                    observation=Observation(asset_id=asset_id,content_revision=body.revision,analysis_key=key,representation='fast',representation_revision=body.revision,level='L0',start_seconds=0,end_seconds=duration,predicate='operator_context.'+f['kind'],value=f['kind'].replace('_',' ')+': '+f['value'],epistemic_state='operator_confirmed',evidence_ids=['attestation:'+key],confidence_basis='explicit operator attestation',coverage='operator_attestation',producer='operator_attestation_v1')
                    encoded=observation.model_dump_json();identity=hashlib.sha256(encoded.encode()).hexdigest()
                    db.execute('INSERT OR IGNORE INTO semantic_observations VALUES(?,?,?,?,?,?)',(identity,asset_id,key,0,duration,encoded))
                    observations.append(observation.model_dump())
                report={'asset_id':asset_id,'revision':body.revision,'observations':observations,'facts':fields,'attestation_provenance':body.provenance,'media_accessed':False,'vision_invoked':False}
                db.execute('INSERT INTO asset_contexts VALUES(?,?,?,?,?,?,NULL)',(key,asset_id,body.revision,json.dumps(report),'queued',time.time()))
        self.intelligence.retrieval.set_scope(asset_id,body.visibility)
        self.intelligence.retrieval.upsert_observations(self.get(key)['report'],key)
        return self.get(key)

    def get(self,key):
        with self.r.db() as db:row=db.execute('SELECT asset_id,payload,state,error FROM asset_contexts WHERE id=?',(key,)).fetchone()
        if not row:raise ValueError('Context not found')
        return {'context_id':key,'asset_id':row[0],'report':json.loads(row[1]),'state':row[2],'error':row[3]}

    def list(self,asset_id):
        with self.r.db() as db:
            # A context can contain several fields; return its report once, not a join cross-product.
            keys=[r[0] for r in db.execute('SELECT DISTINCT substr(node_id,1,64) FROM context_current WHERE asset_id=?',(asset_id,))]
        result=[]
        with self.r.db() as db:active={r[0] for r in db.execute('SELECT node_id FROM context_current WHERE asset_id=? AND revision=?',(asset_id,self.r.get(asset_id)['revision']))}
        for key in keys:
            item=self.get(key)
            retained=[i for i,o in enumerate(item['report']['observations']) if key+':'+str(i) in active]
            item['report']['observations']=[o for i,o in enumerate(item['report']['observations']) if i in retained]
            item['report']['facts']=[f for i,f in enumerate(item['report'].get('facts',[])) if i in retained]
            if item['report']['observations']:result.append(item)
        return {'contexts':result}

    def remove(self,asset_id,revision,kind):
        if self.r.get(asset_id)['revision']!=revision:raise ValueError('Source revision changed')
        with self.r.db() as db:
            row=db.execute('SELECT node_id FROM context_current WHERE asset_id=? AND revision=? AND kind=?',(asset_id,revision,kind)).fetchone()
            if row:
                db.execute('UPDATE context_nodes SET active=0 WHERE node_id=?',(row[0],))
                self.intelligence.retrieval._deactivate(db,row[0])
                db.execute('DELETE FROM context_current WHERE asset_id=? AND revision=? AND kind=?',(asset_id,revision,kind))
        return {'removed_from_current_context':bool(row),'history_preserved':True,'media_accessed':False}

    def propose(self,asset_id,revision,facts):
        asset=self.r.get(asset_id)
        if asset['revision']!=revision:raise ValueError('Source revision changed')
        values=[Fact.model_validate(f).model_dump() for f in facts]
        if not 1<=len(values)<=12:raise ValueError('Invalid context proposal')
        payload={'revision':revision,'facts':values,'confirmed':False}
        key=hashlib.sha256(json.dumps({'asset_id':asset_id,**payload},sort_keys=True).encode()).hexdigest()
        with self.r.db() as db:db.execute('INSERT OR IGNORE INTO context_proposals VALUES(?,?,?,?)',(key,asset_id,json.dumps(payload),time.time()))
        return {'proposal_id':key,'state':'review_required','asset_id':asset_id,'facts':values,'operator_confirmation_required':True}

    async def run(self):
        # A restart retries durable pending context; video/frames are never involved.
        with self.r.db() as db:db.execute('UPDATE asset_contexts SET state="queued" WHERE state="running"')
        while True:
            with self.r.db() as db:
                row=db.execute('SELECT id,payload FROM asset_contexts WHERE state="queued" ORDER BY updated LIMIT 1').fetchone()
                if row:db.execute('UPDATE asset_contexts SET state="running" WHERE id=?',(row[0],))
            if not row:
                await asyncio.sleep(1);continue
            key,encoded=row;report=json.loads(encoded)
            try:
                await asyncio.to_thread(self.intelligence.index,report,key)
                with self.r.db() as db:db.execute('UPDATE asset_contexts SET state="indexed",updated=?,error=NULL WHERE id=?',(time.time(),key))
            except asyncio.CancelledError:
                with self.r.db() as db:db.execute('UPDATE asset_contexts SET state="queued" WHERE id=?',(key,))
                raise
            except Exception:
                with self.r.db() as db:db.execute('UPDATE asset_contexts SET state="error",error="Context saved; text embedding unavailable" WHERE id=?',(key,))


def install(app,curation,require_auth):
    @app.post('/api/assets/{asset_id}/context')
    def confirm(req:Request,asset_id:str,body:Context):
        require_auth(req)
        try:return curation.confirm(asset_id,body)
        except ValueError as error:raise HTTPException(422,str(error))
    @app.get('/api/assets/{asset_id}/context')
    def context(req:Request,asset_id:str):require_auth(req);return curation.list(asset_id)
    @app.delete('/api/assets/{asset_id}/context/{kind}')
    def remove(req:Request,asset_id:str,kind:str,revision:str):
        require_auth(req)
        try:return curation.remove(asset_id,revision,kind)
        except ValueError as error:raise HTTPException(422,str(error))
    @app.post('/api/assets/{asset_id}/privacy')
    def scope(req:Request,asset_id:str,body:Scope):
        require_auth(req)
        asset=curation.r.get(asset_id)
        if body.revision!=asset['revision']:raise HTTPException(409,'Source revision changed')
        return curation.intelligence.retrieval.set_scope(asset_id,body.visibility)
