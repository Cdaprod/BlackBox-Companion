"""Zero-shot concept candidates from existing visual vectors; no source media access."""
from array import array
import hashlib,json,math,threading,time
from fastapi import HTTPException,Request
from pydantic import BaseModel,Field

VOCABULARY={
 'people':'people in a photograph','children':'children in a photograph',
 'food':'food on a table','dining':'people eating a meal','breakfast':'a breakfast meal with pancakes',
 'workshop':'a workshop with tools and machinery','machinery':'industrial machinery',
 'metalworking':'machining or cutting metal','hand_tools':'hand tools on a workbench',
 'electronics':'electronic components and circuits','3d_printing':'a 3D printer making an object',
 'air_pump':'an outdoor air pump for inflating tires','vehicles':'cars or trucks on a road',
 'buildings':'buildings and architecture','landscape':'a natural landscape',
 'outdoors':'an outdoor scene','indoors':'an indoor room',
 'animals':'animals in a photograph','pets':'a pet dog or cat',
 'water':'a river lake or ocean','plants':'plants trees or flowers',
 'sports':'people playing sports','music':'musicians and musical instruments',
 'documents':'a document containing written text','software':'a computer screen showing software',
 'fabrication':'equipment being assembled or fabricated','electrical_work':'electrical wiring and installation',
 'woodworking':'woodworking tools and wooden workpieces','cooking':'food being cooked in a kitchen',
 'travel':'a travel scene on a journey','construction':'construction work and building equipment',
 'artwork':'artwork or a painting'}
VOCABULARY_VERSION=hashlib.sha256(json.dumps(VOCABULARY,sort_keys=True).encode()).hexdigest()
GROUPS={label:('subject' if label in ('people','children','animals','pets') else 'environment' if label in ('workshop','buildings','landscape','outdoors','indoors','water','plants') else 'activity' if label in ('dining','metalworking','fabrication','electrical_work','woodworking','cooking','travel','construction','sports','music') else 'object') for label in VOCABULARY}
POLICY={'minimum_cosine':.65,'maximum_top_gap':.045,'minimum_median_margin':.06,'status':'provisional_uncalibrated'}
VERSION=hashlib.sha256(json.dumps({'vocabulary':VOCABULARY_VERSION,'groups':GROUPS,'policy':POLICY},sort_keys=True).encode()).hexdigest()

def select_candidates(ranking):
    values=sorted(x['cosine'] for x in ranking);median=(values[(len(values)-1)//2]+values[len(values)//2])/2
    top=ranking[0]['cosine']
    return [{**x,'category':GROUPS[x['label']],'top_gap':top-x['cosine'],'median_margin':x['cosine']-median} for x in ranking[:5] if x['cosine']>=POLICY['minimum_cosine'] and top-x['cosine']<=POLICY['maximum_top_gap'] and x['cosine']-median>=POLICY['minimum_median_margin']]


class TagRequest(BaseModel):
    limit:int=Field(default=128,ge=1,le=128)
    persist:bool=False

class SemanticTags:
    def __init__(self,native):
        self.n=native;self.r=native.r;self.lock=threading.Lock()
        with self.r.db() as db:db.execute('CREATE TABLE IF NOT EXISTS vocabulary_embeddings(id TEXT PRIMARY KEY,space TEXT,payload TEXT)')
    def vocabulary(self,space):
        encoded=json.dumps(space,sort_keys=True);key=hashlib.sha256((encoded+VOCABULARY_VERSION).encode()).hexdigest()
        with self.lock:
            with self.r.db() as db:row=db.execute('SELECT payload FROM vocabulary_embeddings WHERE id=?',(key,)).fetchone()
            if row:return json.loads(row[0]),True
            vectors={}
            for label,prompt in VOCABULARY.items():
                reply=self.n.perception.call('/query',{'query':prompt})
                if reply['space']!=space:raise ValueError('Vocabulary encoder changed embedding space')
                vector=self.n.normalized(reply['vectors'][0])
                if len(vector)!=space['dimensions']:raise ValueError('Vocabulary dimensions incompatible')
                vectors[label]=vector
            with self.r.db() as db:db.execute('INSERT OR REPLACE INTO vocabulary_embeddings VALUES(?,?,?)',(key,encoded,json.dumps(vectors)))
            return vectors,False
    def backfill(self):
        with self.r.db() as db:
            rows=db.execute("""SELECT r.id FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision WHERE r.vector IS NOT NULL AND CASE WHEN json_valid(r.space) THEN json_extract(r.space,'$.modality') END='shared_text_visual' AND NOT EXISTS(SELECT 1 FROM retrieval_records c WHERE c.id='concepts:'||r.id AND c.revision=r.revision AND json_extract(c.payload,'$.vocabulary_version')=?) ORDER BY r.rowid LIMIT 32""",(VERSION,)).fetchall()
        if not rows:return False
        result=self.classify(len(rows),True,[row[0] for row in rows])
        return bool(result['vectors_scored'])
    def classify(self,limit=128,persist=False,node_ids=None):
        began=time.perf_counter();space=self.n.perception.call('/space')
        if space.get('modality')!='shared_text_visual':raise ValueError('Encoder is not a compatible multimodal space')
        vocabulary,hit=self.vocabulary(space);encoded_at=time.perf_counter()
        with self.r.db() as db:
            sql="SELECT r.id,r.asset_id,r.revision,r.space,r.vector,r.payload,r.provider FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision WHERE r.vector IS NOT NULL AND CASE WHEN json_valid(r.space) THEN json_extract(r.space,'$.modality') END='shared_text_visual'"
            args=[]
            if node_ids is not None:
                if not node_ids or len(node_ids)>128:raise ValueError('Invalid node batch')
                sql+=' AND r.id IN ('+','.join('?' for _ in node_ids)+')';args.extend(node_ids)
            rows=db.execute(sql+' ORDER BY r.rowid LIMIT ?',[*args,limit]).fetchall()
        records=[];providers={}
        for node,asset,revision,record_space,blob,payload,provider in rows:
            if json.loads(record_space)!=space:continue
            vector=array('f');vector.frombytes(blob)
            if len(vector)!=space['dimensions'] or any(not math.isfinite(v) for v in vector):raise ValueError('Invalid indexed vector')
            ranking=sorted(({'label':label,'cosine':sum(a*b for a,b in zip(vector,values))} for label,values in vocabulary.items()),key=lambda x:x['cosine'],reverse=True)
            candidates=select_candidates(ranking)
            source=json.loads(payload)
            record={'node_id':node,'asset_id':asset,'revision':revision,'level':source['level'],'start_seconds':source['start_seconds'],'end_seconds':source['end_seconds'],'candidates':candidates,'classification_state':'candidates_available' if candidates else 'abstained','filter_policy':POLICY,'vocabulary_digest':VOCABULARY_VERSION,'epistemic_state':'inferred','coverage':'visual_embedding_classification','vocabulary_version':VERSION,'space':space,'evidence_ids':[node],'value':('Candidate concepts: '+', '.join(p['label'] for p in candidates[:3])) if candidates else 'Visual evidence available; semantic concepts inconclusive','score_meaning':'uncalibrated cosine similarity, not confidence','review_required':True}
            records.append(record);providers[node]=provider
        for record in records:
            peers=[r for r in records if r['asset_id']==record['asset_id'] and r['revision']==record['revision'] and r['node_id'][:64]==record['node_id'][:64]]
            for candidate in record['candidates']:
                supporting=[r for r in peers if any(c['label']==candidate['label'] for c in r['candidates'])]
                candidate['frame_agreement']={'supporting_samples':len(supporting),'evaluated_samples':len(peers),'scope':'classification batch, not whole asset','evidence_ids':[r['node_id'] for r in supporting]}
            if persist:
                with self.r.db() as db:
                    current=db.execute('SELECT revision FROM media_assets WHERE id=?',(record['asset_id'],)).fetchone()
                    if current and current[0]==record['revision']:
                        self.n.retrieval._write(db,'concepts:'+record['node_id'],record['asset_id'],record['revision'],'',record['level'],providers[record['node_id']],record,None)
        return {'records':records,'vectors_scored':len(records),'vocabulary_entries':len(vocabulary),'vocabulary_cache_hit':hit,'vocabulary_encoding_ms':(encoded_at-began)*1000,'scoring_and_storage_ms':(time.perf_counter()-encoded_at)*1000,'total_ms':(time.perf_counter()-began)*1000,'media_accessed':False,'qwen_invoked':False,'persisted':persist,'limitations':['Vocabulary constrains candidate labels; labels require relevance validation.','No action continuity, identity, rights clearance or factual caption is established.']}

def install(app,tags,require_auth):
    @app.post('/api/media/semantic-tags/benchmark')
    async def benchmark(req:Request,body:TagRequest):
        import asyncio
        require_auth(req)
        try:return await asyncio.to_thread(tags.classify,body.limit,body.persist)
        except (ValueError,OSError):raise HTTPException(503,'Compatible concept encoding unavailable')
