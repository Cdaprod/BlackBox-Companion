"""Immutable production plans. No renderer, media exports or publication side effects."""
import hashlib
import json
import time
import shutil
from decimal import Decimal
from typing import Literal
from fastapi import HTTPException,Request
from html import escape
try:
    from .render_plan import build_render_plan
    from .render_request import build_render_request
    from .media_preflight import assess_execution
except ImportError:
    from render_plan import build_render_plan
    from render_request import build_render_request
    from media_preflight import assess_execution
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

class SourceTrim(BaseModel):
    """Source-relative integer microseconds within a previously saved selection."""
    model_config=ConfigDict(extra='forbid')
    start:int=Field(ge=0,strict=True)
    end:int=Field(gt=0,strict=True)

    @model_validator(mode='after')
    def ordered(self):
        if self.end<=self.start:raise ValueError('Trim end must follow start')
        return self

class Caption(BaseModel):
    """Manually authored text, not a transcript or a rights assertion."""
    model_config=ConfigDict(extra='forbid')
    start_us:int=Field(ge=0,multiple_of=1000,strict=True)
    end_us:int=Field(gt=0,multiple_of=1000,strict=True)
    text:str=Field(min_length=1,max_length=500)
    provenance:Literal['operator_authored']='operator_authored'

    @model_validator(mode='after')
    def valid_cue(self):
        self.text=self.text.strip()
        if not self.text or any(ord(c)<32 or ord(c)==127 for c in self.text):raise ValueError('Caption must contain a single line of plain text')
        if self.end_us<=self.start_us:raise ValueError('Caption end must follow start')
        return self

def ticks(value):
    return int((Decimal(str(value))*1_000_000).to_integral_value())

def timeline_signature(timeline):
    return [(item['source'],item['source_interval']) for item in timeline]

def validate_captions(captions,duration):
    cues=sorted(captions,key=lambda c:(c.start_us,c.end_us))
    previous=0
    for cue in cues:
        if cue.start_us<previous or cue.end_us>duration:raise ValueError('Captions must not overlap or extend past composition duration')
        previous=cue.end_us
    return [cue.model_dump() for cue in cues]

def caption_document(cues,format):
    def stamp(us):
        seconds,ms=divmod(us//1000,1000)
        minutes,second=divmod(seconds,60)
        hours,minute=divmod(minutes,60)
        separator=',' if format=='srt' else '.'
        return f'{hours:02d}:{minute:02d}:{second:02d}{separator}{ms:03d}'
    lines=['WEBVTT',''] if format=='vtt' else []
    for index,cue in enumerate(cues,1):
        if format=='srt':lines.append(str(index))
        lines.extend([stamp(cue['start_us'])+' --> '+stamp(cue['end_us']),escape(cue['text'],quote=False),''])
    return '\n'.join(lines)+'\n'

class Composition(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=100)
    selection_ids:list[str]=Field(min_length=2,max_length=12)
    source_trims:list[SourceTrim|None]|None=Field(default=None,min_length=2,max_length=12)
    captions:list[Caption]|None=Field(default=None,max_length=100)
    confirm_caption_timing:bool=False
    composition_id:str|None=None
    expected_revision:str|None=None
    relationship_id:str|None=Field(default=None,max_length=64)
    remove_audio:bool=False
    output:Output=Field(default_factory=lambda:Output(container='mp4',width=1920,height=1080,fit='contain'))

class RenderRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    plan_id:str=Field(pattern='^[a-f0-9]{64}(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

class Production:
    def __init__(self,runtime):
        self.r=runtime;self.last_related_scan=0
        with self.r.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS edit_recipes(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE IF NOT EXISTS production_opportunities(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,profile TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS media_relationships(id TEXT PRIMARY KEY,payload TEXT);
CREATE TABLE IF NOT EXISTS compositions(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE IF NOT EXISTS composition_revisions(id TEXT PRIMARY KEY,composition_id TEXT,parent_id TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS recipe_revisions(id TEXT PRIMARY KEY,recipe_id TEXT,parent_id TEXT,payload TEXT,created REAL);
CREATE TABLE IF NOT EXISTS render_requests(revision_id TEXT PRIMARY KEY,request_id TEXT NOT NULL,payload TEXT NOT NULL,cancelled INTEGER NOT NULL DEFAULT 0,updated REAL NOT NULL);''')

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
        if bool(body.composition_id)!=bool(body.expected_revision):raise ValueError('Version updates require composition ID and expected revision')
        if body.source_trims is not None and len(body.source_trims)!=len(body.selection_ids):raise ValueError('One trim entry per ordered selection is required')
        previous=None
        with self.r.db() as db:
            if body.expected_revision:
                row=db.execute('SELECT r.payload FROM compositions c JOIN composition_revisions r ON r.id=c.current_revision WHERE c.id=? AND r.id=?',(body.composition_id,body.expected_revision)).fetchone()
                if not row:raise ValueError('Composition changed; reload before saving')
                previous=json.loads(row[0])['content']
            planned=[]
            for index,clip_id in enumerate(body.selection_ids):
                row=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(clip_id,)).fetchone()
                if not row:raise ValueError('Virtual selection not found')
                clip=json.loads(row[0])
                source={'asset_id':clip['asset_id'],'revision':clip['revision']}
                row=db.execute('SELECT revision FROM media_assets WHERE id=?',(clip['asset_id'],)).fetchone()
                if not row or row[0]!=clip['revision']:raise ValueError('Selection is stale; create an explicitly rebased selection first')
                original={'start':ticks(clip['start']),'end':ticks(clip['end']),'rate':1000000}
                trim=body.source_trims[index] if body.source_trims is not None else None
                interval={'start':trim.start,'end':trim.end,'rate':1000000} if trim else original
                if not original['start']<=interval['start']<interval['end']<=original['end']:raise ValueError('Trim must remain within the saved source selection')
                if interval!=original:
                    # A current, non-revoked source must still support the requested bounds.
                    rows=db.execute("SELECT n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0 AND json_extract(n.payload,'$.revision')=?",(clip['asset_id'],clip['revision'])).fetchall()
                    if not any(interval['end']<=ticks(json.loads(r[0])['duration']) for r in rows):raise ValueError('Trim source duration unavailable or changed')
                item={'selection_id':clip_id,'source':source,'source_interval':interval,'original':original,'clip_start':clip['start'],'clip_end':clip['end']}
                # Legacy clients may submit the effective trimmed selection ID.
                # Preserve its original selection provenance on settings-only edits.
                if previous and interval==original:
                    old=next((x for x in previous['timeline'] if x['selection_id']==clip_id and x['source']==source and x['source_interval']==interval),None)
                    if old and 'trim_origin_selection_id' in old:
                        item['previous_trim_origin']={'trim_origin_selection_id':old['trim_origin_selection_id'],'trim_origin_interval':old['trim_origin_interval']}
                planned.append(item)
            sources={(item['source']['asset_id'],item['source']['revision']) for item in planned}
            if len({asset for asset,revision in sources})<2:raise ValueError('A multi-source composition requires distinct source assets')
            if body.relationship_id:
                row=db.execute('SELECT payload FROM media_relationships WHERE id=?',(body.relationship_id,)).fetchone()
                if not row:raise ValueError('Relationship changed; refresh the suggestion')
                snapshot=json.loads(row[0])
                if {(s['asset_id'],s['revision']) for s in snapshot['sources']}!=sources:raise ValueError('Relationship source evidence does not match composition')
            elif previous and {(s['source']['asset_id'],s['source']['revision']) for s in previous['timeline']}==sources:
                snapshot=previous.get('relationship_evidence')
            else:snapshot=None
        duration=sum(x['source_interval']['end']-x['source_interval']['start'] for x in planned)
        old_captions=previous.get('captions',[]) if previous else []
        changed=bool(previous and timeline_signature(previous['timeline'])!=timeline_signature(planned))
        if changed and old_captions and (body.captions is None or not body.confirm_caption_timing):
            raise ValueError('Timeline changed; explicitly review and confirm caption timing or remove the captions')
        cues=validate_captions(body.captions if body.captions is not None else [Caption.model_validate(c) for c in old_captions],duration)
        offset=0;timeline=[]
        for item in planned:
            selection=item['selection_id'];interval=item['source_interval']
            if interval!=item['original']:
                try:
                    from .native_agents import VirtualClip
                except ImportError:
                    from native_agents import VirtualClip
                clip=self.r.native.clip(VirtualClip(asset_id=item['source']['asset_id'],revision=item['source']['revision'],start=item['clip_start'] if interval['start']==item['original']['start'] else interval['start']/1000000,end=item['clip_end'] if interval['end']==item['original']['end'] else interval['end']/1000000,name='Composition trim '+selection[:24]))
                selection=clip['clip_id']
            recipe=self.create(Recipe(clip_id=selection,name='Composition source '+digest({'output':body.output.model_dump(),'remove_audio':body.remove_audio})[:16],remove_audio=body.remove_audio,output=body.output))
            if recipe['content']['interval']!=interval or recipe['content']['source']!=item['source']:raise ValueError('Source interval changed during save')
            length=interval['end']-interval['start']
            entry={'selection_id':selection,'recipe_revision':recipe['revision_id'],'source':item['source'],'source_interval':interval,'timeline_start':offset,'duration':length}
            if selection!=item['selection_id']:
                entry.update(trim_origin_selection_id=item['selection_id'],trim_origin_interval=item['original'])
            elif 'previous_trim_origin' in item:entry.update(item['previous_trim_origin'])
            timeline.append(entry);offset+=length
        content={'timeline':timeline,'rate':1000000,'duration':offset,'output':body.output.model_dump(),'audio':'remove' if body.remove_audio else 'preserve','captions':cues,'caption_state':'operator-authored timed text; not verified transcription' if cues else 'no transcript or approved caption evidence','destination':'personal','schema_version':1,'relationship_evidence':snapshot}
        identity=body.composition_id or digest({'name':body.name,'initial_selections':body.selection_ids})
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(identity,)).fetchone()
            if body.composition_id and (not current or current[0]!=body.expected_revision):raise ValueError('Composition changed; reload before saving')
            for asset,source_revision in sources:
                row=db.execute('SELECT revision FROM media_assets WHERE id=?',(asset,)).fetchone()
                if not row or row[0]!=source_revision:raise ValueError('Selection source changed during save')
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

    def render_plan(self,revision):
        # One SQLite read snapshot. No source access, jobs, or database writes.
        with self.r.db() as db:
            db.execute('BEGIN')
            return self._render_plan(db,revision)

    def _render_plan(self,db,revision):
        row=db.execute('SELECT composition_id,payload FROM composition_revisions WHERE id=?',(revision,)).fetchone()
        if not row:raise ValueError('Composition unavailable')
        composition={'composition_id':row[0],'revision_id':revision,**json.loads(row[1])}
        content=composition['content']
        Output.model_validate(content['output'])
        validate_captions([Caption.model_validate(cue) for cue in content.get('captions',[])],content['duration'])
        recipes={};selections={};sources={}
        for item in content['timeline']:
            asset=item['source']['asset_id']
            if asset not in sources:
                source=db.execute('SELECT source,revision FROM media_assets WHERE id=?',(asset,)).fetchone()
                if not source:raise ValueError('Composition source unavailable')
                refs=db.execute("SELECT n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0",(asset,)).fetchall()
                sources[asset]={'provider':source[0],'revision':source[1],'references':[json.loads(ref[0]) for ref in refs]}
            key=item['recipe_revision']
            if key not in recipes:
                recipe=db.execute('SELECT payload FROM recipe_revisions WHERE id=?',(key,)).fetchone()
                if not recipe:raise ValueError('Component recipe unavailable')
                recipes[key]=json.loads(recipe[0])
            key=item['selection_id']
            if key not in selections:
                selection=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(key,)).fetchone()
                if not selection:raise ValueError('Saved selection unavailable')
                selections[key]=json.loads(selection[0])
        return build_render_plan(composition,recipes,selections,sources)

    def prepare_render_request(self,revision,body):
        # Revalidate and record in one write transaction. No execution is admitted.
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            preflight=self._render_plan(db,revision)
            current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(preflight['plan']['composition_id'],)).fetchone()
            if not current or current[0]!=revision:raise ValueError('Composition changed; review its current revision')
            result=build_render_request(preflight,body.plan_id,body.profile,body.caption_delivery,body.confirmed)
            db.execute('INSERT INTO render_requests VALUES(?,?,?,?,?) ON CONFLICT(revision_id) DO UPDATE SET request_id=excluded.request_id,payload=excluded.payload,cancelled=0,updated=excluded.updated WHERE render_requests.request_id!=excluded.request_id OR render_requests.cancelled=1',(revision,result['request_id'],json.dumps(result),0,time.time()))
            return result

    def render_request(self,revision):
        with self.r.db() as db:
            db.execute('BEGIN')
            row=db.execute('SELECT payload,cancelled FROM render_requests WHERE revision_id=?',(revision,)).fetchone()
            if not row:return {'state':'not_prepared','render_authorized':False,'media_written':False,'publishing_allowed':False}
            result=json.loads(row[0])
            if row[1]:
                result['state']='cancelled'
                return result
            current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(result['spec']['composition_id'],)).fetchone()
            if not current or current[0]!=revision:
                result['state']='superseded'
                return result
            try:
                preflight=self._render_plan(db,revision)
                if preflight['plan_id']!=result['spec']['plan_id']:raise ValueError('Render plan changed')
            except ValueError as error:
                result.update(state='source_or_plan_changed',detail=str(error))
            return result

    def media_preflight(self,revision):
        # No original reads, native jobs, or admission side effects.
        with self.r.db() as db:
            db.execute('BEGIN')
            row=db.execute('SELECT payload,cancelled FROM render_requests WHERE revision_id=?',(revision,)).fetchone()
            if not row or row[1]:raise ValueError('Active preparation request required')
            request=json.loads(row[0])
            plan=self._render_plan(db,revision)
            current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(plan['plan']['composition_id'],)).fetchone()
            if not current or current[0]!=revision:raise ValueError('Composition changed; review its current revision')
            spec=request['spec']
            checked=build_render_request(plan,spec['plan_id'],spec['profile'],spec['caption_delivery'],request['preparation_confirmed'])
            if checked!=request:raise ValueError('Preparation request no longer matches the saved specification')
            sources={}
            for item in plan['plan']['segments']:
                asset=item['source']['asset_id']
                if asset in sources:continue
                refs=db.execute("SELECT n.agent_id,a.last_seen,n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0",(asset,)).fetchall()
                representations=db.execute("SELECT payload FROM media_representations WHERE asset_id=? AND kind='fast'",(asset,)).fetchall()
                sources[asset]={'references':[{'agent_id':ref[0],'last_seen':ref[1],**{k:v for k,v in json.loads(ref[2]).items() if k in ('revision','duration','media_type')}} for ref in refs],
                                'representations':[json.loads(rep[0]) for rep in representations]}
            now=time.time()
        try:bridge_free=shutil.disk_usage(self.r.inventory.path.parent).free
        except OSError:bridge_free=None
        governor=self.r.native.retrieval.governor.status()
        return assess_execution(request,plan,sources,governor,now,bridge_free)

    def cancel_render_request(self,revision,request_id):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT request_id,payload FROM render_requests WHERE revision_id=?',(revision,)).fetchone()
            if not row or row[0]!=request_id:raise ValueError('Render request changed; reload before cancelling')
            db.execute('UPDATE render_requests SET cancelled=1,updated=? WHERE revision_id=? AND cancelled=0',(time.time(),revision))
            result=json.loads(row[1])
            result['state']='cancelled'
            return result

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
    @app.get('/api/media/compositions/{revision}/render-plan')
    def render_plan(req:Request,revision:str):
        require_auth(req)
        try:
            from fastapi.responses import JSONResponse
            return JSONResponse(production.render_plan(revision),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/compositions/{revision}/render-request')
    def render_request(req:Request,revision:str):
        require_auth(req)
        from fastapi.responses import JSONResponse
        return JSONResponse(production.render_request(revision),headers={'Cache-Control':'private, no-store'})
    @app.post('/api/media/compositions/{revision}/render-request')
    def prepare_render_request(req:Request,revision:str,body:RenderRequest):
        require_auth(req)
        try:return production.prepare_render_request(revision,body)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.delete('/api/media/compositions/{revision}/render-request')
    def cancel_render_request(req:Request,revision:str,request_id:str):
        require_auth(req)
        try:return production.cancel_render_request(revision,request_id)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/compositions/{revision}/media-preflight')
    def media_preflight(req:Request,revision:str):
        require_auth(req)
        try:
            from fastapi.responses import JSONResponse
            return JSONResponse(production.media_preflight(revision),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/compositions/{revision}/captions')
    def captions(req:Request,revision:str,format:Literal['srt','vtt']='vtt'):
        require_auth(req)
        try:result=production.composition(revision)
        except ValueError as error:raise HTTPException(404,str(error))
        if result['source_stale']:raise HTTPException(409,'Composition source changed; review before exporting captions')
        cues=result['content'].get('captions',[])
        if not cues:raise HTTPException(409,'No saved captions')
        return {'format':format,'revision_id':revision,'content':caption_document(cues,format),'provenance':'operator_authored','transcript_verified':False}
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
)
    profile:Literal['personal-h264-30-v1']
    caption_delivery:Literal['none','sidecar_vtt']
    confirmed:bool=Field(strict=True)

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
        if bool(body.composition_id)!=bool(body.expected_revision):raise ValueError('Version updates require composition ID and expected revision')
        if body.source_trims is not None and len(body.source_trims)!=len(body.selection_ids):raise ValueError('One trim entry per ordered selection is required')
        previous=None
        with self.r.db() as db:
            if body.expected_revision:
                row=db.execute('SELECT r.payload FROM compositions c JOIN composition_revisions r ON r.id=c.current_revision WHERE c.id=? AND r.id=?',(body.composition_id,body.expected_revision)).fetchone()
                if not row:raise ValueError('Composition changed; reload before saving')
                previous=json.loads(row[0])['content']
            planned=[]
            for index,clip_id in enumerate(body.selection_ids):
                row=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(clip_id,)).fetchone()
                if not row:raise ValueError('Virtual selection not found')
                clip=json.loads(row[0])
                source={'asset_id':clip['asset_id'],'revision':clip['revision']}
                row=db.execute('SELECT revision FROM media_assets WHERE id=?',(clip['asset_id'],)).fetchone()
                if not row or row[0]!=clip['revision']:raise ValueError('Selection is stale; create an explicitly rebased selection first')
                original={'start':ticks(clip['start']),'end':ticks(clip['end']),'rate':1000000}
                trim=body.source_trims[index] if body.source_trims is not None else None
                interval={'start':trim.start,'end':trim.end,'rate':1000000} if trim else original
                if not original['start']<=interval['start']<interval['end']<=original['end']:raise ValueError('Trim must remain within the saved source selection')
                if interval!=original:
                    # A current, non-revoked source must still support the requested bounds.
                    rows=db.execute("SELECT n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0 AND json_extract(n.payload,'$.revision')=?",(clip['asset_id'],clip['revision'])).fetchall()
                    if not any(interval['end']<=ticks(json.loads(r[0])['duration']) for r in rows):raise ValueError('Trim source duration unavailable or changed')
                item={'selection_id':clip_id,'source':source,'source_interval':interval,'original':original,'clip_start':clip['start'],'clip_end':clip['end']}
                # Legacy clients may submit the effective trimmed selection ID.
                # Preserve its original selection provenance on settings-only edits.
                if previous and interval==original:
                    old=next((x for x in previous['timeline'] if x['selection_id']==clip_id and x['source']==source and x['source_interval']==interval),None)
                    if old and 'trim_origin_selection_id' in old:
                        item['previous_trim_origin']={'trim_origin_selection_id':old['trim_origin_selection_id'],'trim_origin_interval':old['trim_origin_interval']}
                planned.append(item)
            sources={(item['source']['asset_id'],item['source']['revision']) for item in planned}
            if len({asset for asset,revision in sources})<2:raise ValueError('A multi-source composition requires distinct source assets')
            if body.relationship_id:
                row=db.execute('SELECT payload FROM media_relationships WHERE id=?',(body.relationship_id,)).fetchone()
                if not row:raise ValueError('Relationship changed; refresh the suggestion')
                snapshot=json.loads(row[0])
                if {(s['asset_id'],s['revision']) for s in snapshot['sources']}!=sources:raise ValueError('Relationship source evidence does not match composition')
            elif previous and {(s['source']['asset_id'],s['source']['revision']) for s in previous['timeline']}==sources:
                snapshot=previous.get('relationship_evidence')
            else:snapshot=None
        duration=sum(x['source_interval']['end']-x['source_interval']['start'] for x in planned)
        old_captions=previous.get('captions',[]) if previous else []
        changed=bool(previous and timeline_signature(previous['timeline'])!=timeline_signature(planned))
        if changed and old_captions and (body.captions is None or not body.confirm_caption_timing):
            raise ValueError('Timeline changed; explicitly review and confirm caption timing or remove the captions')
        cues=validate_captions(body.captions if body.captions is not None else [Caption.model_validate(c) for c in old_captions],duration)
        offset=0;timeline=[]
        for item in planned:
            selection=item['selection_id'];interval=item['source_interval']
            if interval!=item['original']:
                try:
                    from .native_agents import VirtualClip
                except ImportError:
                    from native_agents import VirtualClip
                clip=self.r.native.clip(VirtualClip(asset_id=item['source']['asset_id'],revision=item['source']['revision'],start=item['clip_start'] if interval['start']==item['original']['start'] else interval['start']/1000000,end=item['clip_end'] if interval['end']==item['original']['end'] else interval['end']/1000000,name='Composition trim '+selection[:24]))
                selection=clip['clip_id']
            recipe=self.create(Recipe(clip_id=selection,name='Composition source '+digest({'output':body.output.model_dump(),'remove_audio':body.remove_audio})[:16],remove_audio=body.remove_audio,output=body.output))
            if recipe['content']['interval']!=interval or recipe['content']['source']!=item['source']:raise ValueError('Source interval changed during save')
            length=interval['end']-interval['start']
            entry={'selection_id':selection,'recipe_revision':recipe['revision_id'],'source':item['source'],'source_interval':interval,'timeline_start':offset,'duration':length}
            if selection!=item['selection_id']:
                entry.update(trim_origin_selection_id=item['selection_id'],trim_origin_interval=item['original'])
            elif 'previous_trim_origin' in item:entry.update(item['previous_trim_origin'])
            timeline.append(entry);offset+=length
        content={'timeline':timeline,'rate':1000000,'duration':offset,'output':body.output.model_dump(),'audio':'remove' if body.remove_audio else 'preserve','captions':cues,'caption_state':'operator-authored timed text; not verified transcription' if cues else 'no transcript or approved caption evidence','destination':'personal','schema_version':1,'relationship_evidence':snapshot}
        identity=body.composition_id or digest({'name':body.name,'initial_selections':body.selection_ids})
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(identity,)).fetchone()
            if body.composition_id and (not current or current[0]!=body.expected_revision):raise ValueError('Composition changed; reload before saving')
            for asset,source_revision in sources:
                row=db.execute('SELECT revision FROM media_assets WHERE id=?',(asset,)).fetchone()
                if not row or row[0]!=source_revision:raise ValueError('Selection source changed during save')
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

    def render_plan(self,revision):
        # One SQLite read snapshot. No source access, jobs, or database writes.
        with self.r.db() as db:
            db.execute('BEGIN')
            row=db.execute('SELECT composition_id,payload FROM composition_revisions WHERE id=?',(revision,)).fetchone()
            if not row:raise ValueError('Composition unavailable')
            composition={'composition_id':row[0],'revision_id':revision,**json.loads(row[1])}
            content=composition['content']
            Output.model_validate(content['output'])
            validate_captions([Caption.model_validate(cue) for cue in content.get('captions',[])],content['duration'])
            recipes={};selections={};sources={}
            for item in content['timeline']:
                asset=item['source']['asset_id']
                if asset not in sources:
                    source=db.execute('SELECT source,revision FROM media_assets WHERE id=?',(asset,)).fetchone()
                    if not source:raise ValueError('Composition source unavailable')
                    refs=db.execute("SELECT n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0",(asset,)).fetchall()
                    sources[asset]={'provider':source[0],'revision':source[1],'references':[json.loads(ref[0]) for ref in refs]}
                key=item['recipe_revision']
                if key not in recipes:
                    recipe=db.execute('SELECT payload FROM recipe_revisions WHERE id=?',(key,)).fetchone()
                    if not recipe:raise ValueError('Component recipe unavailable')
                    recipes[key]=json.loads(recipe[0])
                key=item['selection_id']
                if key not in selections:
                    selection=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(key,)).fetchone()
                    if not selection:raise ValueError('Saved selection unavailable')
                    selections[key]=json.loads(selection[0])
            return build_render_plan(composition,recipes,selections,sources)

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
    @app.get('/api/media/compositions/{revision}/render-plan')
    def render_plan(req:Request,revision:str):
        require_auth(req)
        try:
            from fastapi.responses import JSONResponse
            return JSONResponse(production.render_plan(revision),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/compositions/{revision}/captions')
    def captions(req:Request,revision:str,format:Literal['srt','vtt']='vtt'):
        require_auth(req)
        try:result=production.composition(revision)
        except ValueError as error:raise HTTPException(404,str(error))
        if result['source_stale']:raise HTTPException(409,'Composition source changed; review before exporting captions')
        cues=result['content'].get('captions',[])
        if not cues:raise HTTPException(409,'No saved captions')
        return {'format':format,'revision_id':revision,'content':caption_document(cues,format),'provenance':'operator_authored','transcript_verified':False}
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
