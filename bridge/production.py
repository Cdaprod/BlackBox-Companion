"""Immutable production plans. No renderer, media exports or publication side effects."""
import hashlib
import json
import time
from decimal import Decimal
from typing import Literal
from fastapi import HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field,model_validator

class Output(BaseModel):
    model_config=ConfigDict(extra='forbid')
    container:Literal['mov','mp4']='mov'
    width:int|None=Field(default=None,ge=2,le=8192,multiple_of=2)
    height:int|None=Field(default=None,ge=2,le=8192,multiple_of=2)
    fit:Literal['preserve','contain','crop']='preserve'
    crop_confirmed:bool=False
    @model_validator(mode='after')
    def dimensions(self):
        if (self.width is None)!=(self.height is None):raise ValueError('Specify both output dimensions')
        if self.fit!='preserve' and self.width is None:raise ValueError('Framing changes require output dimensions')
        if self.fit=='crop' and not self.crop_confirmed:raise ValueError('Cropping requires explicit framing confirmation')
        return self

class Recipe(BaseModel):
    model_config=ConfigDict(extra='forbid')
    clip_id:str=Field(min_length=1,max_length=64)
    name:str=Field(min_length=1,max_length=100)
    remove_audio:bool=False
    output:Output=Field(default_factory=Output)
    recipe_id:str|None=Field(default=None,max_length=64)
    expected_revision:str|None=Field(default=None,max_length=64)

class Composition(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=100)
    selection_ids:list[str]=Field(min_length=2,max_length=12)
    composition_id:str|None=None
    expected_revision:str|None=None
    relationship_id:str|None=Field(default=None,max_length=64)
    remove_audio:bool=False
    output:Output=Field(default_factory=lambda:Output(container='mp4',width=1920,height=1080,fit='contain'))

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

class Production:
    def __init__(self,runtime):
        self.r=runtime;self.last_related_scan=0
        with self.r.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS edit_recipes(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE IF NOT EXISTS production_opportunities(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,profile TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS media_relationships(id TEXT PRIMARY KEY,payload TEXT);
CREATE TABLE IF NOT EXISTS compositions(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE IF NOT EXISTS composition_revisions(id TEXT PRIMARY KEY,composition_id TEXT,parent_id TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS recipe_revisions(id TEXT PRIMARY KEY,recipe_id TEXT,parent_id TEXT,payload TEXT,created REAL);''')

    def propose_refinement(self,refinement_id):
        refinement=self.r.native.perception.quality.refinement(refinement_id)
        if refinement['state']!='completed':raise ValueError('Complete interval inspection first')
        suggestion=refinement.get('refined_suggestion_id')
        if not suggestion:return []
        with self.r.db() as db:row=db.execute('SELECT payload FROM interval_suggestions WHERE id=?',(suggestion,)).fetchone()
        if not row:raise ValueError('Refined selection unavailable')
        selection=json.loads(row[0]);asset=self.r.get(selection['asset_id'])
        if asset['revision']!=selection['revision']:raise ValueError('Refined source changed')
        profiles=['personal']
        if asset.get('privacy',{}).get('visibility')=='commercial_candidate':profiles.append('blackbox_stock')
        proposals=[]
        for profile in profiles:
            key=digest({'refinement':refinement_id,'profile':profile,'version':1})
            recipe=self.create(Recipe(clip_id=selection['clip_id'],name='Inspected interval · '+profile,remove_audio=profile=='blackbox_stock'))
            proposal={'profile':profile,'selection_id':selection['clip_id'],'refinement_id':refinement_id,'recipe_id':recipe['recipe_id'],'recipe_revision':recipe['revision_id'],'quality_summary':refinement['summary'],'metadata':{'title':asset['filename'].rsplit('.',1)[0]+' · selected interval','description':'Draft source interval %.2f–%.2f seconds.'%(selection['start'],selection['end']),'publication_keywords':[],'state':'draft_requires_operator_review','basis':'source filename and measured interval; no caption generated'},'blockers':['Original-quality inspection required','Continuous-shot integrity and camera stability unverified','Rights clearance unknown','Destination policy review required'] if profile=='blackbox_stock' else ['Review interval and creative intent','Multi-source composition and captions not yet prepared','Rendering requires separate approval'],'submission_ready':False,'render_authorized':False,'media_written':False}
            with self.r.db() as db:db.execute('INSERT OR IGNORE INTO production_opportunities VALUES(?,?,?,?,?)',(key,asset['asset_id'],asset['revision'],profile,json.dumps(proposal)))
            proposals.append(key)
        return proposals
    def propose_next(self):
        with self.r.db() as db:
            row=db.execute("SELECT q.id FROM quality_refinements q JOIN media_assets a ON a.id=q.asset_id AND a.revision=q.revision WHERE q.state='completed' AND json_extract(q.payload,'$.refined_suggestion_id') IS NOT NULL AND NOT EXISTS(SELECT 1 FROM production_opportunities p WHERE json_extract(p.payload,'$.refinement_id')=q.id) ORDER BY q.updated LIMIT 1").fetchone()
        if not row:return self.discover_related()
        self.propose_refinement(row[0]);return True
    def opportunities(self):
        with self.r.db() as db:rows=db.execute('SELECT id,asset_id,revision,profile,payload FROM production_opportunities ORDER BY rowid DESC LIMIT 100').fetchall()
        result=[]
        for key,asset_id,revision,profile,payload in rows:
            asset=self.r.get(asset_id)
            if profile=='blackbox_stock' and asset.get('privacy',{}).get('visibility')!='commercial_candidate':continue
            result.append({'opportunity_id':key,'asset_id':asset_id,'source_revision':revision,'source_stale':asset['revision']!=revision,'privacy':asset.get('privacy'),**json.loads(payload)})
        return {'opportunities':result}

    def discover_related(self):
        if time.monotonic()-self.last_related_scan<60:return False
        self.last_related_scan=time.monotonic()
        # Bounded derived suggestions, not a full-library graph or another worker.
        with self.r.db() as db:
            rows=db.execute("SELECT r.id,r.asset_id,r.revision,r.payload FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision WHERE r.id LIKE 'concepts:%' AND json_array_length(r.payload,'$.candidates')>0 ORDER BY r.rowid DESC LIMIT 600").fetchall()
        selections={}
        for item in self.r.native.perception.quality.suggestions()['suggestions']:
            if not item['stale']:selections.setdefault(item['asset_id'],item)
        generic={'people','children','indoors','outdoors','buildings','travel','artwork'}
        assets={}
        for node,asset,revision,payload in rows:
            if asset not in selections:continue
            if asset not in assets and len(assets)>=80:continue
            record=json.loads(payload);entry=assets.setdefault(asset,{'asset_id':asset,'revision':revision,'selection_id':selections[asset]['clip_id'],'concepts':set(),'label_support':{},'evidence_ids':[]})
            for candidate in record.get('candidates',[]):
                if candidate['label'] not in generic:entry['label_support'].setdefault(candidate['label'],set()).add(round(record.get('start_seconds',0),6))
            entry['evidence_ids'].append(node)
        for entry in assets.values():entry['concepts']={label for label,times in entry['label_support'].items() if len(times)>=2}
        pairs=[];values=list(assets.values())
        for i,left in enumerate(values):
            for right in values[i+1:]:
                shared=sorted(left['concepts']&right['concepts'])
                if len(shared)<2:continue
                sources=[{**{k:entry[k] for k in ('asset_id','revision','selection_id','evidence_ids')},'concept_sample_times':{label:sorted(entry['label_support'][label]) for label in shared}} for entry in sorted([left,right],key=lambda x:x['asset_id'])]
                payload={'kind':'shared_inferred_concepts','sources':sources,'shared_concepts':shared,'epistemic_state':'inferred','provenance':'persisted current-revision visual concept evidence','uncertainty':['Shared appearance does not establish the same event or project','Suggested order is editable; capture chronology not established','Selected intervals require creative and technical review'],'potential_uses':['personal_composition','related_recordings'],'speech_evidence':'unavailable','continuous_footage':False}
                pairs.append((len(shared),digest(payload),payload))
        selected=[];usage={}
        for _,key,payload in sorted(pairs,key=lambda x:(-x[0],x[1])):
            if any(usage.get(x['asset_id'],0)>=2 for x in payload['sources']):continue
            selected.append((key,json.dumps(payload)))
            for source in payload['sources']:usage[source['asset_id']]=usage.get(source['asset_id'],0)+1
            if len(selected)==20:break
        with self.r.db() as db:
            # This is a rebuildable, capped suggestion cache. Compositions retain provenance snapshots.
            if dict(db.execute('SELECT id,payload FROM media_relationships'))==dict(selected):return False
            db.execute('DELETE FROM media_relationships')
            db.executemany('INSERT INTO media_relationships VALUES(?,?)',selected)
        return bool(selected)

    def relationships(self):
        with self.r.db() as db:rows=db.execute('SELECT id,payload FROM media_relationships LIMIT 20').fetchall()
        result=[]
        for key,payload in rows:
            relation=json.loads(payload);sources=[self.r.get(x['asset_id']) for x in relation['sources']]
            if any(a['revision']!=s['revision'] for a,s in zip(sources,relation['sources'])):continue
            result.append({'relationship_id':key,**relation,'assets':self.r.native.perception.enrich_cards(sources)})
        return {'relationships':result,'coverage':'bounded current indexed assets with saved selections','narrative_evidence':'transcription not implemented','temporal_relationships':'typed capture timestamps unavailable in the current registry'}

    def compose(self,body):
        recipes=[self.create(Recipe(clip_id=clip,name='Composition source '+digest({'output':body.output.model_dump(),'remove_audio':body.remove_audio})[:16],remove_audio=body.remove_audio,output=body.output)) for clip in body.selection_ids]
        if len({r['content']['source']['asset_id'] for r in recipes})<2:raise ValueError('A multi-source composition requires distinct source assets')
        offset=0;timeline=[]
        for recipe in recipes:
            length=recipe['content']['interval']['end']-recipe['content']['interval']['start']
            timeline.append({'selection_id':recipe['content']['selection_id'],'recipe_revision':recipe['revision_id'],'source':recipe['content']['source'],'source_interval':recipe['content']['interval'],'timeline_start':offset,'duration':length})
            offset+=length
        content={'timeline':timeline,'rate':1000000,'duration':offset,'output':body.output.model_dump(),'audio':'remove' if body.remove_audio else 'preserve','captions':[],'caption_state':'no transcript or approved caption evidence','destination':'personal','schema_version':1}
        with self.r.db() as db:
            if body.relationship_id:
                relation=db.execute('SELECT payload FROM media_relationships WHERE id=?',(body.relationship_id,)).fetchone()
                if not relation:raise ValueError('Relationship changed; refresh the suggestion')
                snapshot=json.loads(relation[0])
                if {(s['asset_id'],s['revision']) for s in snapshot['sources']}!={(x['source']['asset_id'],x['source']['revision']) for x in timeline}:raise ValueError('Relationship source evidence does not match composition')
                content['relationship_evidence']=snapshot
            elif body.expected_revision:
                previous=db.execute('SELECT payload FROM composition_revisions WHERE id=?',(body.expected_revision,)).fetchone()
                if previous:content['relationship_evidence']=json.loads(previous[0])['content'].get('relationship_evidence')
            else:content['relationship_evidence']=None
        identity=body.composition_id or digest({'name':body.name,'initial_selections':body.selection_ids})
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(identity,)).fetchone()
            if bool(body.composition_id)!=bool(body.expected_revision):raise ValueError('Version updates require composition ID and expected revision')
            if body.composition_id and (not current or current[0]!=body.expected_revision):raise ValueError('Composition changed; reload before saving')
            if current and not body.composition_id:
                old=json.loads(db.execute('SELECT payload FROM composition_revisions WHERE id=?',(current[0],)).fetchone()[0])
                if old['content']!=content:raise ValueError('Composition exists; update using its expected revision')
                return self.composition(current[0])
            parent=current[0] if current else None
            payload={'name':body.name,'content':content,'content_hash':digest(content)}
            revision=digest({'composition_id':identity,'parent':parent,**payload})
            db.execute('INSERT INTO composition_revisions VALUES(?,?,?,?)',(revision,identity,parent,json.dumps(payload)))
            db.execute('INSERT OR REPLACE INTO compositions VALUES(?,?)',(identity,revision))
        return self.composition(revision)

    def composition(self,revision):
        with self.r.db() as db:row=db.execute('SELECT composition_id,parent_id,payload FROM composition_revisions WHERE id=?',(revision,)).fetchone()
        if not row:raise ValueError('Composition unavailable')
        payload=json.loads(row[2]);assets={x['source']['asset_id']:self.r.get(x['source']['asset_id']) for x in payload['content']['timeline']};stale=any(assets[x['source']['asset_id']]['revision']!=x['source']['revision'] for x in payload['content']['timeline'])
        return {'composition_id':row[0],'revision_id':revision,'parent_revision':row[1],**payload,'source_names':{key:a['filename'] for key,a in assets.items()},'source_stale':stale,'render_authorized':False,'media_written':False,'playback':'source-by-source review only; not continuous composition playback'}

    def create(self,body):
        with self.r.db() as db:row=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(body.clip_id,)).fetchone()
        if not row:raise ValueError('Virtual selection not found')
        selection=json.loads(row[0]);asset=self.r.get(selection['asset_id'])
        if asset['revision']!=selection['revision']:raise ValueError('Selection is stale; create an explicitly rebased selection first')
        geometry=asset.get('geometry');output=body.output.model_dump()
        if output['width'] and output['fit']=='preserve':
            if not geometry:raise ValueError('Source geometry requires verification before resizing')
            if output['width']*geometry['height']!=output['height']*geometry['width']:raise ValueError('Output aspect differs; explicitly choose crop or contain')
        # Integer microsecond ticks are explicit timeline units, not a guessed frame rate.
        ticks=lambda value:int((Decimal(str(value))*1_000_000).to_integral_value())
        content={'schema_version':1,'selection_id':body.clip_id,'source':{'asset_id':selection['asset_id'],'revision':selection['revision']},'interval':{'start':ticks(selection['start']),'end':ticks(selection['end']),'rate':1_000_000},'operations':[{'operation':'remove_audio'}] if body.remove_audio else [],'output':output,'source_geometry':geometry}
        if content['interval']['end']<=content['interval']['start']:raise ValueError('Selection is shorter than the recipe time resolution')
        recipe_id=body.recipe_id or digest({'selection_id':body.clip_id,'name':body.name})
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT current_revision FROM edit_recipes WHERE id=?',(recipe_id,)).fetchone()
            if bool(body.recipe_id)!=bool(body.expected_revision):raise ValueError('Recipe updates require recipe ID and expected revision')
            if body.recipe_id and (not current or current[0]!=body.expected_revision):raise ValueError('Recipe changed; reload before saving')
            if current and not body.recipe_id:
                old=json.loads(db.execute('SELECT payload FROM recipe_revisions WHERE id=?',(current[0],)).fetchone()[0])
                if old['content']==content:return self.get(current[0])
                raise ValueError('Recipe already exists; update using its expected revision')
            payload={'name':body.name,'content':content,'content_hash':digest(content)}
            parent=current[0] if current else None
            revision=digest({'recipe_id':recipe_id,'parent_id':parent,**payload})
            db.execute('INSERT OR IGNORE INTO recipe_revisions VALUES(?,?,?,?,?)',(revision,recipe_id,parent,json.dumps(payload),time.time()))
            db.execute('INSERT OR REPLACE INTO edit_recipes VALUES(?,?)',(recipe_id,revision))
        return self.get(revision)

    def get(self,revision):
        with self.r.db() as db:row=db.execute('SELECT recipe_id,parent_id,payload FROM recipe_revisions WHERE id=?',(revision,)).fetchone()
        if not row:raise ValueError('Recipe revision not found')
        payload=json.loads(row[2]);source=payload['content']['source'];asset=self.r.get(source['asset_id'])
        stale=asset['revision']!=source['revision']
        return {'recipe_id':row[0],'revision_id':revision,'parent_revision_id':row[1],**payload,'source_stale':stale,'privacy':asset.get('privacy'),'state':'stale' if stale else 'planned','media_written':False,'render_authorized':False,'publishing_allowed':False,'readiness':{'source_revision':'failed' if stale else 'passed','original_access':'unknown','technical_output':'review_required','rights_clearance':'unknown','destination_policy':'review_required','render_execution':'not_implemented'},'preview':{'type':'declarative_plan','duration_seconds':(payload['content']['interval']['end']-payload['content']['interval']['start'])/1_000_000,'visual_preview':'not_rendered'}}

def install(app,production,require_auth):
    @app.get('/api/media/relationships')
    def relationships(req:Request):
        require_auth(req)
        production.discover_related()
        return production.relationships()
    @app.post('/api/media/compositions')
    def compose(req:Request,body:Composition):
        require_auth(req)
        try:return production.compose(body)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/compositions')
    def compositions(req:Request):
        require_auth(req)
        with production.r.db() as db:ids=[row[0] for row in db.execute('SELECT current_revision FROM compositions LIMIT 50')]
        return {'compositions':[production.composition(x) for x in ids]}
    @app.get('/api/media/compositions/{revision}')
    def composition(req:Request,revision:str):
        require_auth(req)
        try:return production.composition(revision)
        except ValueError as error:raise HTTPException(404,str(error))
    @app.get('/api/media/production-opportunities')
    def opportunities(req:Request):
        require_auth(req)
        return production.opportunities()
    @app.post('/api/media/production-opportunities/from-refinement/{key}')
    def propose(req:Request,key:str):
        require_auth(req)
        try:return {'opportunity_ids':production.propose_refinement(key)}
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/recipes')
    def create(req:Request,body:Recipe):
        require_auth(req)
        try:return production.create(body)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/recipes')
    def list_recipes(req:Request):
        require_auth(req)
        with production.r.db() as db:revisions=[row[0] for row in db.execute('SELECT current_revision FROM edit_recipes LIMIT 100')]
        return {'recipes':[production.get(revision) for revision in revisions]}
    @app.get('/api/media/recipes/{revision}')
    def read(req:Request,revision:str):
        require_auth(req)
        try:return production.get(revision)
        except ValueError as error:raise HTTPException(404,str(error))
