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

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

class Production:
    def __init__(self,runtime):
        self.r=runtime
        with self.r.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS edit_recipes(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE IF NOT EXISTS recipe_revisions(id TEXT PRIMARY KEY,recipe_id TEXT,parent_id TEXT,payload TEXT,created REAL);''')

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
