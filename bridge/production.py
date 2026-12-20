"""Immutable production plans. No renderer, media exports or publication side effects."""
import hashlib
import json
import sqlite3
import time
import shutil
from decimal import Decimal
from pathlib import Path
import re
from typing import Literal
from fastapi import HTTPException,Request
from html import escape
try:
    from .discovery_plans import DiscoveryPlans, capture_sessions, contextual_candidates, RelationshipLedger, evidence_fingerprint, capture_timestamp, contextual_editorial_proposal, contextual_destination_proposal, editorial_track_review, expand_contextual_candidates, relationship_policy, identity as discovery_identity
    from .render_plan import build_render_plan
    from .native_reference import current_native_reference, safe_json_object
    from .render_request import build_render_request
    from .media_preflight import assess_execution
    from .render_admission import assess_admission
    from .capability_inspection import CapabilityInspections
    from .playback_plan import build_playback_manifest
    from .playback_sessions import PlaybackSessions
except ImportError:
    from discovery_plans import DiscoveryPlans, capture_sessions, contextual_candidates, RelationshipLedger, evidence_fingerprint, capture_timestamp, contextual_editorial_proposal, contextual_destination_proposal, editorial_track_review, expand_contextual_candidates, relationship_policy, identity as discovery_identity
    from render_plan import build_render_plan
    from native_reference import current_native_reference, safe_json_object
    from render_request import build_render_request
    from media_preflight import assess_execution
    from render_admission import assess_admission
    from capability_inspection import CapabilityInspections
    from playback_plan import build_playback_manifest
    from playback_sessions import PlaybackSessions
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
    selection_ids:list[str]=Field(min_length=2)
    source_trims:list[SourceTrim|None]|None=Field(default=None,min_length=2)
    captions:list[Caption]|None=Field(default=None,max_length=100)
    confirm_caption_timing:bool=False
    composition_id:str|None=None
    expected_revision:str|None=None
    relationship_id:str|None=Field(default=None,max_length=64)
    remove_audio:bool=False
    output:Output=Field(default_factory=lambda:Output(container='mp4',width=1920,height=1080,fit='contain'))

class OverlayEdit(BaseModel):
    model_config=ConfigDict(extra='forbid')
    evidence_id:str=Field(min_length=1,max_length=256)
    timeline_start_us:int=Field(ge=0,strict=True)

class TrackDraft(BaseModel):
    model_config=ConfigDict(extra='forbid')
    track_plan_id:str=Field(pattern='^[a-f0-9]{64}$')
    chapter_id:str|None=Field(default=None,pattern='^[a-f0-9]{64}$')
    profile:str|None=Field(default=None,max_length=80)
    confirmed:bool=Field(strict=True)
    expanded_broll:bool=Field(default=False,strict=True)
    overlays:list[OverlayEdit]|None=Field(default=None)
    draft_id:str|None=Field(default=None,pattern='^[a-f0-9]{64}$')
    expected_revision:str|None=Field(default=None,pattern='^[a-f0-9]{64}$')

class ExecuteRender(BaseModel):
    model_config=ConfigDict(extra='forbid')
    plan_id:str=Field(pattern='^[a-f0-9]{64}$')
    confirmed:bool=Field(strict=True)

class ExecuteCompositionRender(ExecuteRender):
    mode:Literal['source_transfer','native_local','native_managed']='source_transfer'

class ExecuteTrackRender(ExecuteCompositionRender):
    revision:str=Field(pattern='^[a-f0-9]{64}$')

class DestinationExport(BaseModel):
    model_config=ConfigDict(extra='forbid')
    profile:str=Field(min_length=1,max_length=80)
    review_id:str=Field(pattern='^[a-f0-9]{64}$')
    confirmed:bool=Field(strict=True)
    stock_segment_index:int|None=Field(default=None,ge=0,strict=True)

class SaveSeedDiscovery(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:str=Field(min_length=1,max_length=128)
    candidate_id:str=Field(pattern=r'^[a-f0-9]{64}$')
    limit:int=Field(default=6,ge=2,le=6,strict=True)
    confirmed:bool=Field(strict=True)

class SpliceReview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    cut_us:int=Field(ge=0,strict=True)
    confirmed:bool=Field(default=False,strict=True)

class DestinationRightsDecision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    asset_id:str=Field(min_length=1,max_length=256)
    revision:str=Field(min_length=1,max_length=256)
    sha256:str=Field(pattern='^[a-f0-9]{64}$')
    decision:Literal['permitted','restricted','unknown']
    evidence_ref:str=Field(max_length=128)

class DestinationRightsReview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    profile:str=Field(min_length=1,max_length=100)
    review_id:str=Field(pattern='^[a-f0-9]{64}$')
    decisions:list[DestinationRightsDecision]=Field(min_length=1,max_length=256)
    confirmed:bool=Field(strict=True)
    stock_segment_index:int|None=Field(default=None,ge=0,strict=True)

class ExecuteStream(ExecuteRender):
    alignment_review:bool=Field(default=False,strict=True)
    maximum_bytes:int=Field(default=67108864,ge=1,le=268435456,strict=True)

class RenderRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    plan_id:str=Field(pattern='^[a-f0-9]{64}$')
    profile:Literal['personal-h264-30-v1']
    caption_delivery:Literal['none','sidecar_vtt']
    confirmed:bool=Field(strict=True)

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

class CapabilityRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    request_id:str=Field(pattern='^[a-f0-9]{64}$')
    asset_id:str=Field(pattern='^[a-f0-9]{64}$')
    confirmed:bool=Field(strict=True)

class PlaybackRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    manifest_id:str=Field(pattern='^[a-f0-9]{64}$')
    confirmed:bool=Field(strict=True)

# Creative preferences are separate from destination requirements.
def load_editorial_profiles():
    doc=json.loads((Path(__file__).parent/'policies/creator-profiles-v1.json').read_text())
    if doc.get('schema_version')!=1 or doc.get('kind')!='creative_preferences':
        raise ValueError('Unsupported creator profile schema')
    profiles=doc['profiles']
    if not {'personal_story','blackbox_stock'}<=profiles.keys():raise ValueError('Missing baseline profile')
    for key,profile in profiles.items():
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,80}',key) or not profile.get('version') or not profile.get('objective'):
            raise ValueError('Invalid creator profile identity')
        if profile.get('publication_authorized') is not False or type(profile.get('requires_commercial_scope')) is not bool:
            raise ValueError('Creator profiles cannot grant publication authority')
        if key!='personal_story' and not profile['requires_commercial_scope']:
            raise ValueError('Public profiles require commercial scope')
        for field in ('preferred_seconds','preferred_output_seconds'):
            v=profile[field]
            if not isinstance(v,list) or len(v)!=2 or any(type(x) is not int for x in v) or not 0<v[0]<=v[1]<=86400:
                raise ValueError('Invalid creator duration preference')
        if not isinstance(profile['topics'],list) or any(not isinstance(t,str) or not t.strip() for t in profile['topics']):
            raise ValueError('Invalid creator topic preferences')
    return profiles

EDITORIAL_PROFILES=load_editorial_profiles()
EDITORIAL_VERSION='evidence-readiness-v2'
EDITORIAL_PREDICATES={'sampled_video_description','sampled_interval_description','sampled_visual_change','visible_frame_description'}

class EditorialFrontier:
    """Bounded projection of existing evidence; never reads media."""
    def __init__(self,runtime):
        self.r=runtime
        with runtime.db() as db:db.executescript("""CREATE TABLE IF NOT EXISTS editorial_frontier(id INTEGER PRIMARY KEY CHECK(id=1),scope TEXT,cursor TEXT,passes INTEGER);
CREATE TABLE IF NOT EXISTS editorial_candidates(asset_id TEXT,revision TEXT,profile TEXT,payload TEXT,PRIMARY KEY(asset_id,profile));
CREATE INDEX IF NOT EXISTS editorial_candidates_profile_asset ON editorial_candidates(profile,asset_id);""")

    def _policy(self,db):
        row=db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()
        return json.loads(row[0]) if row else {}

    def _source(self,db,asset,revision,policy):
        if policy.get('asset_ids') and asset not in policy['asset_ids']:return None
        rows=db.execute("""SELECT n.payload,coalesce(s.visibility,'private') FROM native_assets n
            JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
            JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
            LEFT JOIN asset_scopes s ON s.asset_id=a.id
            WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision ORDER BY n.agent_id""",(revision,asset)).fetchall()
        for raw,visibility in rows:
            ref=current_native_reference(raw)
            if not ref or ref.get('media_type','video')!='video':continue
            if not policy.get('include_screen_media') and ref.get('capture_kind') in ('screenshot','screen_recording'):continue
            return ref,visibility
        return None

    def _evidence(self,db,asset,revision,policy,*,event_review=False):
        source=self._source(db,asset,revision,policy)
        if not source:return None
        ref,visibility=source
        rows=db.execute("""SELECT r.id,r.payload FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
            WHERE r.asset_id=? AND r.revision=? AND r.provider='apple_photos' AND r.level IN ('L0','L1','L2','L3')
            AND coalesce(c.active,1)=1 ORDER BY r.rowid DESC LIMIT 96""",(asset,revision)).fetchall()
        observations=[]
        for key,raw in rows:
            value=safe_json_object(raw)
            speech=bool(event_review and value and ':speech:' in key and value.get('modality')=='audio')
            if not value or (not speech and value.get('coverage') not in ('sampled_frames','continuous_interval','operator_attestation')):continue
            predicate=value.get('predicate')
            if not speech and predicate not in EDITORIAL_PREDICATES and not (event_review and predicate=='sampled_frame_caption_summary' and key.endswith(':prepared-caption-summary-v1')):continue
            caption=value.get('value');left=value.get('start_seconds');right=value.get('end_seconds')
            if type(caption) is not str or not caption.strip() or value.get('level') not in ('L0','L1','L2','L3'):continue
            if type(left) not in (int,float) or type(right) not in (int,float) or not 0<=left<=right<=ref['duration']+.2:continue
            fp=evidence_fingerprint(db,asset,revision,key)
            if not fp:continue
            observations.append({'id':key,'fingerprint':fp,'level':value['level'],'start':left,'end':right,'description':caption[:500],**({'modality':'speech'} if speech else {})})
            if len(observations)>=8:break
        if not observations:return None
        observations.sort(key=lambda x:(x['start'],x['end'],x['id']))
        return ref,visibility,observations

    def _candidate(self,db,asset,revision,profile,policy):
        return self._project(asset,revision,profile,self._evidence(db,asset,revision,policy))

    def _project(self,asset,revision,profile,evidence):
        if not evidence:return None
        ref,visibility,observations=evidence
        config=EDITORIAL_PROFILES[profile]
        if config['requires_commercial_scope'] and visibility!='commercial_candidate':return None
        text=' '.join(o['description'].casefold() for o in observations)
        matches=[t for t in config['topics'] if re.search(r'(?<!\w)'+re.escape(t.casefold())+r'(?!\w)',text)]
        if config['topics'] and not matches:return None
        observations.sort(key=lambda x:(x['start'],x['end'],x['id']))
        levels=sorted({v['level'] for v in observations})
        preferred=EDITORIAL_PROFILES[profile]['preferred_seconds']
        duration=ref['duration']
        components={'semantic_evidence':30,'layer_diversity':min(40,10*len(levels)),
                    'source_duration_preference':20 if preferred[0]<=duration<=preferred[1] else 10 if duration>=preferred[0] else 0,
                    'multiple_observations':10 if len(observations)>1 else 0}
        destination_ref=None
        if profile=='blackbox_stock':
            try:from .blackbox_destination import get_policy
            except ImportError:from blackbox_destination import get_policy
            destination=get_policy()
            destination_ref={'id':destination['id'],'version':destination['version'],'digest':digest(destination),'verification':destination['verification']}
        anchor=max(observations,key=lambda x:(x['level']=='L0',len(x['description']),x['id']))
        idea={'title':'Review for '+config['name'],
              'observed_subject':anchor['description'],'supporting_evidence_id':anchor['id'],
              'suggested_review_window':[anchor['start'],anchor['end']],
              'state':'evidence_backed_prompt_not_final_edit'}
        return {'asset_id':asset,'source_revision':revision,'profile':profile,'profile_version':EDITORIAL_PROFILES[profile]['version'],
            'evaluator':EDITORIAL_VERSION,'objective':EDITORIAL_PROFILES[profile]['objective'],
            'evidence':observations,'levels':levels,'duration_seconds':duration,'readiness_score':sum(components.values()),
            'idea':idea,
            'profile_digest':digest(config),'matched_topics':matches,'preferred_output_seconds':config['preferred_output_seconds'],
            'account_url':config['account_url'],'aspect_preference':config['aspect_preference'],
            'score_components':components,'score_kind':'evidence_readiness_not_creative_quality',
            'destination_policy':destination_ref,'idea_state':'requires_editorial_review',
            'missing_evidence':['visual_quality','distinctiveness','editorial_intent','interval_continuity']+
                (['original_quality','rights_clearance','destination_preflight'] if profile=='blackbox_stock' else ['narrative_context']+(['rights_clearance','platform_requirements_review'] if config['requires_commercial_scope'] else [])),
            'submission_ready':False,'render_authorized':False,'publishing_allowed':False}

    def step(self,limit=16):
        if not 1<=limit<=64:raise ValueError('Invalid editorial page size')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            policy=self._policy(db)
            if not policy.get('enabled'):return 0
            scope=digest({'asset_ids':sorted(set(policy.get('asset_ids',[]))),'screen':bool(policy.get('include_screen_media')),'profiles':EDITORIAL_PROFILES,'version':EDITORIAL_VERSION})
            state=db.execute('SELECT scope,cursor,passes FROM editorial_frontier WHERE id=1').fetchone()
            cursor,passes=(state[1],state[2]) if state and state[0]==scope else ('',0)
            # Revisit existing candidates too, so withdrawn evidence is retired.
            q="""SELECT a.id,a.revision FROM media_assets a WHERE a.id>? AND (
                EXISTS(SELECT 1 FROM retrieval_records r WHERE r.asset_id=a.id AND r.revision=a.revision
                    AND r.provider='apple_photos' AND r.level IN ('L0','L1','L2','L3')
                    AND CASE WHEN json_valid(r.payload) THEN json_extract(r.payload,'$.predicate') IN ('sampled_video_description','sampled_interval_description','sampled_visual_change','visible_frame_description') ELSE 0 END)
                OR EXISTS(SELECT 1 FROM editorial_candidates e WHERE e.asset_id=a.id))""";args=[cursor]
            if policy.get('asset_ids'):
                q+=' AND a.id IN ('+','.join('?' for _ in policy['asset_ids'])+')';args.extend(policy['asset_ids'])
            rows=db.execute(q+' ORDER BY a.id LIMIT ?',args+[limit]).fetchall()
            changed=0
            for asset,rev in rows:
                evidence=self._evidence(db,asset,rev,policy)
                for profile in EDITORIAL_PROFILES:
                    item=self._project(asset,rev,profile,evidence)
                    if item:
                        raw=json.dumps(item,sort_keys=True,separators=(',',':'),allow_nan=False)
                        changed+=db.execute("""INSERT INTO editorial_candidates VALUES(?,?,?,?)
                            ON CONFLICT(asset_id,profile) DO UPDATE SET revision=excluded.revision,payload=excluded.payload
                            WHERE editorial_candidates.payload!=excluded.payload""",(asset,rev,profile,raw)).rowcount
                    else:db.execute('DELETE FROM editorial_candidates WHERE asset_id=? AND profile=?',(asset,profile))
            if len(rows)<limit:cursor='';passes+=1
            else:cursor=rows[-1][0]
            db.execute('INSERT OR REPLACE INTO editorial_frontier VALUES(1,?,?,?)',(scope,cursor,passes))
            return changed

    def review_queue(self,profile='blackbox_stock',limit=12,offset=0,asset_id=None):
        """Review existing private evidence without changing scope or requesting media."""
        if profile not in EDITORIAL_PROFILES or not EDITORIAL_PROFILES[profile]['requires_commercial_scope']:
            raise ValueError('Choose a destination review profile')
        if not 1<=limit<=30 or not 0<=offset<=1_000_000:
            raise ValueError('Invalid review page')
        config=EDITORIAL_PROFILES[profile]
        preferred=config['preferred_seconds']
        stock=profile=='blackbox_stock'
        listed=set()
        if stock:
            try:from .blackbox_destination import get_policy
            except ImportError:from blackbox_destination import get_policy
            facts=get_policy()['guide_facts']
            listed={tuple(x) for x in facts['horizontal_resolutions']+facts['vertical_resolutions']}
        with self.r.db() as db:
            db.execute('BEGIN')
            policy=self._policy(db)
            # Separate from commercial projections; revalidate current evidence and scope.
            rows=db.execute("""SELECT e.asset_id,e.revision,a.filename FROM editorial_candidates e
                JOIN media_assets a ON a.id=e.asset_id AND a.revision=e.revision
                LEFT JOIN asset_scopes s ON s.asset_id=a.id
                WHERE e.profile='personal_story' AND coalesce(s.visibility,'private') IN ('private','personal')
                AND (? IS NULL OR e.asset_id=?)
                ORDER BY CASE WHEN json_extract(e.payload,'$.duration_seconds') BETWEEN ? AND ? THEN 0 ELSE 1 END,
                    json_extract(e.payload,'$.readiness_score') DESC,e.asset_id LIMIT 129 OFFSET ?""",
                (asset_id,asset_id,preferred[0],preferred[1],offset)).fetchall()
            items=[];examined=0
            for asset,revision,filename in rows[:128]:
                examined+=1
                evidence=self._evidence(db,asset,revision,policy)
                if not evidence:continue
                ref,visibility,observations=evidence
                if visibility not in ('private','personal'):continue
                width,height=ref.get('width'),ref.get('height')
                if type(width) is not int or type(height) is not int or min(width,height)<=0:continue
                duration=ref['duration']
                orientation='landscape' if width>height else 'portrait' if height>width else 'square'
                text=' '.join(o['description'].casefold() for o in observations)
                matches=[t for t in config['topics'] if re.search(r'(?<!\w)'+re.escape(t.casefold())+r'(?!\w)',text)]
                if config['topics'] and not matches:continue
                anchor=max(observations,key=lambda o:(o['end']-o['start'],len(o['description']),o['id']))
                span=anchor['end']-anchor['start']
                if stock and (ref.get('capture_kind') in ('screenshot','screen_recording') or (width,height) not in listed or not 10<=duration<=59 or span<5):continue
                flags=[]
                for label,pattern in (
                    ('people_or_releases',r'\b(?:person|people|individuals?|man|woman|child(?:ren)?|face|boy|girl|family)\b'),
                    ('branding_or_text',r'\b(?:logo|brand|trademark|text|signage|license plate|screen)\b'),
                    ('possible_quality_issue',r'\b(?:blurr(?:y|ed)|out of focus|shaky|overexposed|underexposed)\b')):
                    if re.search(pattern,text):flags.append(label)
                items.append({'profile':profile,'review_scope':visibility,'review_state':'private_review_only',
                    'asset':{'asset_id':asset,'revision':revision,'source':'apple_photos','filename':filename,
                        'media_type':'video','duration':duration,'geometry':{'width':width,'height':height,'orientation':orientation},
                        'context':{'description':anchor['description']},'coverage_label':'Sampled evidence · private review only'},
                    'observed_subject':anchor['description'],'matched_topics':matches,
                    'evidence_id':anchor['id'],'evidence_fingerprint':anchor['fingerprint'],
                    'suggested_review_window':[anchor['start'],anchor['end']],
                    'source_duration_preferred':preferred[0]<=duration<=preferred[1],
                    'review_signals':flags,'rights_clearance':'unknown','continuity':'unverified_between_samples',
                    'original_quality_validated':False,'scope_change_authorized':False,
                    'submission_ready':False,'render_authorized':False,'publishing_allowed':False})
                if len(items)>=limit:break
            return {'profile':profile,'profiles':{k:{'name':v['name'],'objective':v['objective']}
                    for k,v in EDITORIAL_PROFILES.items() if v['requires_commercial_scope']},
                'items':items,'examined':examined,'next_offset':offset+examined if len(rows)>examined else None,
                'basis':'Private review of existing sampled descriptions and reported source geometry; no scope changes or technical/rights clearance.'}

    def status(self):
        """Stored projection counts are progress, not rights or validity assertions."""
        with self.r.db() as db:
            policy=self._policy(db)
            state=db.execute('SELECT passes,length(cursor) FROM editorial_frontier WHERE id=1').fetchone()
            counts=dict(db.execute('SELECT profile,count(*) FROM editorial_candidates GROUP BY profile').fetchall())
        return {'enabled':bool(policy.get('enabled')),'completed_passes':state[0] if state else 0,
                'cursor_active':bool(state and state[1]),'evaluator':EDITORIAL_VERSION,
                'stored_candidates':{key:counts.get(key,0) for key in EDITORIAL_PROFILES},
                'basis':'Stored projections; candidate reads revalidate current evidence, revision and scope.'}

    def list(self,profile='personal_story',limit=20):
        if profile not in EDITORIAL_PROFILES or not 1<=limit<=50:raise ValueError('Invalid editorial filter')
        with self.r.db() as db:
            db.execute('BEGIN')
            policy=self._policy(db)
            rows=db.execute("""SELECT e.asset_id,e.revision,e.payload FROM editorial_candidates e
                JOIN media_assets a ON a.id=e.asset_id AND a.revision=e.revision WHERE e.profile=?
                ORDER BY json_extract(e.payload,'$.readiness_score') DESC,e.asset_id LIMIT ?""",(profile,limit*3)).fetchall()
            items=[]
            for asset,rev,raw in rows:
                current=self._candidate(db,asset,rev,profile,policy)
                if current and current==json.loads(raw):items.append(current)
                if len(items)>=limit:break
            state=db.execute('SELECT passes FROM editorial_frontier WHERE id=1').fetchone()
        return {'profile':profile,'profiles':EDITORIAL_PROFILES,'completed_passes':state[0] if state else 0,'candidates':items}

class CutKeep(BaseModel):
    model_config=ConfigDict(extra='forbid')
    kind:Literal['destination_review','discovery','composition','fresh_capture']
    key:str=Field(min_length=1,max_length=128)
    expected_cut_id:str=Field(pattern='^[a-f0-9]{64}$')
    profile:str|None=Field(default=None,max_length=80)



class CutReaction(BaseModel):
    model_config=ConfigDict(extra='forbid')
    cut_id:str=Field(pattern='^[a-f0-9]{64}$')
    preference:Literal['more_like_this','less_like_this','neutral']


class CutTrim(BaseModel):
    model_config=ConfigDict(extra='forbid')
    parent_cut_id:str=Field(pattern='^[a-f0-9]{64}$')
    beat_index:int=Field(ge=0,le=11,strict=True)
    start_us:int=Field(ge=0,strict=True)
    end_us:int=Field(gt=0,strict=True)


class CutReplace(BaseModel):
    model_config=ConfigDict(extra='forbid')
    parent_cut_id:str=Field(pattern='^[a-f0-9]{64}$')
    beat_index:int=Field(ge=0,le=11,strict=True)
    alternative_id:str=Field(pattern='^[a-f0-9]{64}$')

class Production:
    def __init__(self,runtime):
        self.r=runtime;self.last_related_scan=0;self.last_neighbor_scan=0
        try:from .destination_rights import DestinationRights,LocalDestinationReceipts
        except ImportError:from destination_rights import DestinationRights,LocalDestinationReceipts
        self.destination_rights=DestinationRights(runtime)
        self.local_destination_receipts=LocalDestinationReceipts(runtime)
        with self.r.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS edit_recipes(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE IF NOT EXISTS production_opportunities(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,profile TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS media_relationships(id TEXT PRIMARY KEY,payload TEXT);
CREATE INDEX IF NOT EXISTS relationship_kind ON media_relationships(json_extract(payload,'$.kind')) WHERE json_valid(payload);
CREATE TABLE IF NOT EXISTS compositions(id TEXT PRIMARY KEY,current_revision TEXT);
CREATE TABLE IF NOT EXISTS composition_revisions(id TEXT PRIMARY KEY,composition_id TEXT,parent_id TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS editorial_track_drafts(id TEXT PRIMARY KEY,relationship_id TEXT NOT NULL,current_revision TEXT NOT NULL,updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS editorial_track_drafts_group ON editorial_track_drafts(relationship_id,updated,id);
CREATE TABLE IF NOT EXISTS editorial_track_revisions(id TEXT PRIMARY KEY,draft_id TEXT NOT NULL,parent_id TEXT,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS recipe_revisions(id TEXT PRIMARY KEY,recipe_id TEXT,parent_id TEXT,payload TEXT,created REAL);
CREATE TABLE IF NOT EXISTS cut_keeps(id TEXT PRIMARY KEY,payload TEXT NOT NULL,kept_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cut_preferences(cut_id TEXT PRIMARY KEY,preference TEXT NOT NULL,updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS render_requests(revision_id TEXT PRIMARY KEY,request_id TEXT NOT NULL,payload TEXT NOT NULL,cancelled INTEGER NOT NULL DEFAULT 0,updated REAL NOT NULL);''')
        self.capabilities=CapabilityInspections(runtime,self._render_plan,track_plan=self._technical_track_plan)
        self.playback=PlaybackSessions(runtime,self._playback_snapshot)
        self.discoveries=DiscoveryPlans(self)
        self.relationship_ledger=RelationshipLedger(self.r)
        self.editorial=EditorialFrontier(self.r)

    def _cut(self,kind,key,title,note,beats,profile=None,settings=None,provenance=None):
        if not beats or any(b['end_us']<=b['start_us'] for b in beats):
            raise ValueError('Cut requires positive source intervals')
        manifest={'schema_version':1,'contract':'companion-cut-v1','producer':kind,'producer_key':key,
                  'title':title,'director_note':note,'profile':profile,'beats':beats,
                  'duration_us':sum(b['end_us']-b['start_us'] for b in beats),
                  'settings':settings or {},'provenance':provenance or {}}
        return {'cut_id':digest(manifest),'manifest':manifest}

    def _review_cut(self,item):
        a=item['asset'];start,end=item['suggested_review_window']
        beat={'asset_id':a['asset_id'],'revision':a['revision'],'filename':a['filename'],
              'start_us':ticks(start),'end_us':ticks(min(end,a['duration'])),
              'role':'unclassified','source_duration_us':ticks(a['duration']),
              'geometry':a['geometry'],'description':item['observed_subject'],
              'evidence_id':item['evidence_id'],'evidence_fingerprint':item['evidence_fingerprint']}
        return self._cut('destination_review',a['asset_id'],EDITORIAL_PROFILES[item['profile']]['name'],
                         item['observed_subject'],[beat],item['profile'],
                         provenance={'basis':'sampled evidence; continuity unverified',
                                     'review_signals':item['review_signals'],'rights_clearance':'unknown'})

    def _discovery_cut(self,plan):
        beats=[]
        with self.r.db() as db:
            for source in plan['sources']:
                row=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(source['selection_id'],)).fetchone()
                if not row:raise ValueError('Discovery selection unavailable')
                clip=json.loads(row[0])
                if (clip['asset_id'],clip['revision'])!=(source['asset_id'],source['revision']):
                    raise ValueError('Discovery selection changed')
                a=db.execute('SELECT filename,revision FROM media_assets WHERE id=?',(source['asset_id'],)).fetchone()
                if not a or a[1]!=source['revision']:raise ValueError('Discovery source changed')
                beats.append({'asset_id':source['asset_id'],'revision':source['revision'],'filename':a[0],
                              'start_us':ticks(clip['start']),'end_us':ticks(clip['end']),
                              'role':'unclassified','selection_id':source['selection_id']})
        return self._cut('discovery',plan['opportunity_id'],plan['name'],
                         plan['evidence_basis']+'; '+plan['sequence_basis'],beats,
                         provenance={'relationship_id':plan['relationship_id'],
                                     'relationship_evidence':plan['relationship_evidence']})

    def _composition_cut(self,revision):
        item=self.composition(revision)
        if item['source_stale']:raise ValueError('Composition source changed')
        content=item['content']
        beats=[{'asset_id':b['source']['asset_id'],'revision':b['source']['revision'],
                'filename':item['source_names'][b['source']['asset_id']],
                'start_us':b['source_interval']['start'],'end_us':b['source_interval']['end'],
                'role':'unclassified','selection_id':b['selection_id'],
                'recipe_revision':b['recipe_revision']} for b in content['timeline']]
        return self._cut('composition',revision,item['name'],'Saved composition revision; review before delivery.',beats,
                         settings=content,provenance={'composition_id':item['composition_id'],
                                                     'parent_revision':item['parent_revision'],
                                                     'content_hash':item['content_hash']})

    @staticmethod
    def _role_hypotheses(beat):
        """Conservative lexical hints from a persisted observation, not visual proof."""
        text=beat.get('description','').casefold()
        if not text or not beat.get('evidence_id'):return []
        patterns={
            'establishing':r'\b(?:wide shot|panorama|overview|landscape|establishing shot)\b',
            'character':r'\b(?:portrait|person speaking|interview|reaction)\b',
            'action':r'\b(?:cutting|milling|assembling|machining|turning|walking|running|drilling|soldering|swimming)\b',
            'texture':r'\b(?:close.up|macro|detail|grain|texture|surface)\b',
            'payoff':r'\b(?:finished product|finished part|final result|completed project|reveal)\b',
            'transition':r'\b(?:camera pans|camera tilts|fade|whip pan|transition)\b'}
        result=[]
        for role,pattern in patterns.items():
            match=re.search(pattern,text)
            if match:result.append({'role':role,'matched_text':match.group(),'evidence_id':beat['evidence_id'],
                                     'basis':'description cue; editorial hypothesis, not verified story role'})
        return result

    def react_to_cut(self,body):
        """Explicit, reversible preference for an immutable Keep. No passive surveillance."""
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM cut_keeps WHERE id=?',(body.cut_id,)).fetchone():raise ValueError('Keep this Cut before recording a preference')
            if body.preference=='neutral':
                db.execute('DELETE FROM cut_preferences WHERE cut_id=?',(body.cut_id,))
            else:
                db.execute("""INSERT INTO cut_preferences VALUES(?,?,?) ON CONFLICT(cut_id)
                    DO UPDATE SET preference=excluded.preference,updated_at=excluded.updated_at""",(body.cut_id,body.preference,time.time()))
        return {'cut_id':body.cut_id,'preference':body.preference}

    def trim_keep(self,body):
        """Save a separate child idea with a locally narrowed interval, never edit the parent."""
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT payload FROM cut_keeps WHERE id=?',(body.parent_cut_id,)).fetchone()
            if not row:raise ValueError('Parent Keep not found')
            manifest=json.loads(row[0])
            if digest(manifest)!=body.parent_cut_id:raise ValueError('Parent Cut identity mismatch')
            if body.beat_index>=len(manifest['beats']):raise ValueError('Beat index unavailable')
            if manifest['settings']:raise ValueError('Use the existing composition trim workflow to preserve caption and output timing')
            original=manifest['beats'][body.beat_index]
            if not original['start_us']<=body.start_us<body.end_us<=original['end_us']:
                raise ValueError('Trim must stay within the saved interval')
            if (body.start_us,body.end_us)==(original['start_us'],original['end_us']):
                raise ValueError('Choose a changed interval')
            beats=json.loads(json.dumps(manifest['beats']))
            changed=beats[body.beat_index]
            changed.update(start_us=body.start_us,end_us=body.end_us)
            # The observation described the parent interval, not necessarily this trim.
            for key in ('selection_id','recipe_revision','evidence_id','evidence_fingerprint','description'):
                changed.pop(key,None)
            changed['role']='unclassified'
            cut=self._cut('remix',body.parent_cut_id,manifest['title'],
                'Operator-trimmed idea; parent evidence does not verify the new interval.',beats,manifest['profile'],
                provenance={'parent_cut_id':body.parent_cut_id,'operation':'trim','beat_index':body.beat_index,
                            'parent_interval_us':[original['start_us'],original['end_us']]})
            available=self._cut_availability(db,cut)
            if any(x!='current_reference' for x in available['source_states']):raise ValueError('Retained source changed; rebase in production workflow')
            db.execute('INSERT OR IGNORE INTO cut_keeps VALUES(?,?,?)',(cut['cut_id'],json.dumps(cut['manifest'],sort_keys=True,separators=(',',':'),allow_nan=False),time.time()))
            kept_at=db.execute('SELECT kept_at FROM cut_keeps WHERE id=?',(cut['cut_id'],)).fetchone()[0]
        return {**available,'kept_at':kept_at}

    @staticmethod
    def _creative_terms(text):
        stop=set('about above across after again along also appears around being before below between camera clip could described description does during each footage from have into just like more near only other over people person scene shows shown some than that their them then there these they this those through under video visible what when where which while with would your'.split())
        return {t for t in re.findall(r'[a-z0-9]{3,}',text.casefold()) if t not in stop and not t.isdigit()}

    def _cut_terms(self,manifest):
        terms=set()
        for beat in manifest['beats']:
            terms.update(self._creative_terms(beat.get('description','')))
        for topic in manifest.get('provenance',{}).get('relationship_evidence',{}).get('shared_concepts',[]):
            if isinstance(topic,str):terms.update(self._creative_terms(topic))
        topic=manifest.get('provenance',{}).get('shared_topic','')
        if isinstance(topic,str):terms.update(self._creative_terms(topic))
        return terms

    def _rank_cuts(self,db,cuts,profile):
        """Explicit saved preferences only; keep all candidates and immutable identities."""
        weights={};count=0
        rows=db.execute("""SELECT k.id,k.payload,p.preference FROM cut_preferences p
            JOIN cut_keeps k ON k.id=p.cut_id ORDER BY p.updated_at DESC,k.id LIMIT 128""").fetchall()
        for key,raw,preference in rows:
            m=json.loads(raw)
            if digest(m)!=key or m.get('profile') not in (None,profile):continue
            terms=self._cut_terms(m)
            if not terms:continue
            count+=1
            value=1 if preference=='more_like_this' else -1 if preference=='less_like_this' else 0
            for term in terms:weights[term]=max(-8,min(8,weights.get(term,0)+value))
        for cut in cuts:
            matches=sorted(self._cut_terms(cut['manifest']) & weights.keys())
            cut['ranking']={'preference_score':sum(weights[t] for t in matches),
                            'matched_preference_terms':[t for t in matches if weights[t]],
                            'basis':'explicit preference and descriptive term overlap; not quality or confidence'}
        cuts.sort(key=lambda c:-c['ranking']['preference_score'])
        return cuts,count

    @staticmethod
    def _destination_match(manifest,profile):
        """Describe profile context without changing or clearing a saved recipe."""
        config=EDITORIAL_PROFILES.get(profile)
        if not config:raise ValueError('Unknown creator profile')
        original=manifest.get('profile')
        text=' '.join(str(b.get('description','')) for b in manifest.get('beats',[])).casefold()
        topics=[t for t in config['topics'] if re.search(r'(?<!\w)'+re.escape(t.casefold())+r'(?!\w)',text)]
        kind='profile_bound' if original==profile else 'cross_profile' if original else 'unassigned'
        seconds=manifest.get('duration_us',0)/1_000_000
        low,high=config['preferred_seconds'] if manifest.get('producer')=='destination_review' else config['preferred_output_seconds']
        return {'selected_profile':profile,'profile_version':config['version'],'original_profile':original,
                'kind':kind,'matched_topics':topics,'within_preferred_duration':low<=seconds<=high,
                'requires_destination_review':True,'rights_clearance':'unknown','publication_authorized':False}

    def _replacement_candidates(self,db,manifest,beat_index,limit=8):
        if not 0<=beat_index<len(manifest['beats']):raise ValueError('Beat index unavailable')
        if manifest['settings']:raise ValueError('Use production workflow for composition timing')
        original=manifest['beats'][beat_index]
        terms=self._creative_terms(original.get('description',''))
        if not terms:return []
        original_roles={r['role'] for r in self._role_hypotheses(original)}
        desired=original['end_us']-original['start_us']
        excluded={b['asset_id'] for b in manifest['beats']}
        policy=self.editorial._policy(db)
        needles=sorted(terms)[:12]
        clauses=' OR '.join("instr(lower(json_extract(e.payload,'$.idea.observed_subject')),?)>0" for _ in needles)
        rows=db.execute("""SELECT a.id,a.revision,a.filename FROM editorial_candidates e
            JOIN media_assets a ON a.id=e.asset_id AND a.revision=e.revision
            WHERE e.profile='personal_story' AND ("""+clauses+""")
            ORDER BY json_extract(e.payload,'$.readiness_score') DESC,a.id LIMIT 128""",needles).fetchall()
        items=[]
        for asset,revision,filename in rows:
            if asset in excluded:continue
            result=self.editorial._evidence(db,asset,revision,policy)
            if not result:continue
            ref,scope,observations=result
            if scope not in ('private','personal','commercial_candidate'):continue
            if ref.get('capture_kind') in ('screenshot','screen_recording'):continue
            for obs in observations:
                overlap=sorted(terms & self._creative_terms(obs['description']))
                if not overlap:continue
                start=ticks(obs['start']);end=ticks(min(obs['end'],ref['duration']))
                if end-start<desired:continue
                beat={'asset_id':asset,'revision':revision,'filename':filename,'start_us':start,
                      'end_us':start+desired,'role':'unclassified','description':obs['description'],
                      'evidence_id':obs['id'],'evidence_fingerprint':obs['fingerprint']}
                roles={r['role'] for r in self._role_hypotheses(beat)}
                item={'beat':beat,'shared_terms':overlap,'shared_roles':sorted(roles & original_roles),
                      'basis':'description overlap and matching duration; continuity and quality unverified'}
                item['alternative_id']=digest(item);items.append(item)
        items.sort(key=lambda a:(-len(a['shared_roles']),-len(a['shared_terms']),a['alternative_id']))
        distinct=[];seen=set()
        for item in items:
            key=item['beat']['asset_id']
            if key in seen:continue
            seen.add(key);distinct.append(item)
            if len(distinct)>=limit:break
        return distinct

    def cut_alternatives(self,parent_cut_id,beat_index):
        with self.r.db() as db:
            db.execute('BEGIN')
            row=db.execute('SELECT payload FROM cut_keeps WHERE id=?',(parent_cut_id,)).fetchone()
            if not row:raise ValueError('Parent Keep not found')
            m=json.loads(row[0])
            if digest(m)!=parent_cut_id:raise ValueError('Parent Cut identity mismatch')
            return {'parent_cut_id':parent_cut_id,'beat_index':beat_index,
                    'alternatives':self._replacement_candidates(db,m,beat_index),'render_authorized':False}

    def replace_keep(self,body):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT payload FROM cut_keeps WHERE id=?',(body.parent_cut_id,)).fetchone()
            if not row:raise ValueError('Parent Keep not found')
            m=json.loads(row[0])
            if digest(m)!=body.parent_cut_id:raise ValueError('Parent Cut identity mismatch')
            alternative=next((a for a in self._replacement_candidates(db,m,body.beat_index)
                              if a['alternative_id']==body.alternative_id),None)
            if not alternative:raise ValueError('Alternative evidence changed; refresh choices')
            beats=json.loads(json.dumps(m['beats']));beats[body.beat_index]=alternative['beat']
            cut=self._cut('remix',body.parent_cut_id,m['title'],
                'Operator-selected replacement with shared descriptive evidence; review the new sequence.',
                beats,m['profile'],provenance={'parent_cut_id':body.parent_cut_id,'operation':'replace',
                    'beat_index':body.beat_index,'alternative_id':body.alternative_id,
                    'shared_terms':alternative['shared_terms'],'shared_roles':alternative['shared_roles']})
            available=self._cut_availability(db,cut)
            if any(x!='current_reference' for x in available['source_states']):raise ValueError('Other retained sources changed; resolve them before replacement')
            db.execute('INSERT OR IGNORE INTO cut_keeps VALUES(?,?,?)',(cut['cut_id'],json.dumps(cut['manifest'],sort_keys=True,separators=(',',':'),allow_nan=False),time.time()))
            kept_at=db.execute('SELECT kept_at FROM cut_keeps WHERE id=?',(cut['cut_id'],)).fetchone()[0]
        return {**available,'kept_at':kept_at}

    def _cut_availability(self,db,cut):
        states=[]
        for beat in cut['manifest']['beats']:
            row=db.execute('SELECT revision,source FROM media_assets WHERE id=?',(beat['asset_id'],)).fetchone()
            state='current_reference'
            if not row:state='missing'
            elif row[0]!=beat['revision']:state='revision_changed'
            elif row[1]=='apple_photos' and not db.execute("""SELECT 1 FROM native_assets n
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=? LIMIT 1""",
                (beat['asset_id'],beat['revision'])).fetchone():state='source_unavailable'
            states.append(state)
        preference=db.execute('SELECT preference FROM cut_preferences WHERE cut_id=?',(cut['cut_id'],)).fetchone()
        return {**cut,'source_states':states,'preference':preference[0] if preference else 'neutral',
                'role_hypotheses':[self._role_hypotheses(b) for b in cut['manifest']['beats']],
                'original_access_verified':False,
                'submission_ready':False,'render_authorized':False,'publishing_allowed':False}

    def _fresh_cut(self,day,profile):
        """A recent UTC capture-day proposal, built only from current saved observations."""
        from datetime import datetime,timezone,timedelta
        try:begin=datetime.strptime(day,'%Y-%m-%d').replace(tzinfo=timezone.utc)
        except (ValueError,TypeError):raise ValueError('Invalid capture day')
        if begin.strftime('%Y-%m-%d')!=day:raise ValueError('Invalid capture day')
        start_ms=int(begin.timestamp()*1000);end_ms=int((begin+timedelta(days=1)).timestamp()*1000)
        config=EDITORIAL_PROFILES.get(profile)
        if not config or not config['requires_commercial_scope']:raise ValueError('Unknown destination profile')
        with self.r.db() as db:
            db.execute('BEGIN')
            policy=self.editorial._policy(db)
            rows=db.execute("""SELECT DISTINCT a.id,a.revision,a.filename FROM editorial_candidates e
                JOIN media_assets a ON a.id=e.asset_id AND a.revision=e.revision
                JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
                WHERE e.profile='personal_story' AND
                ((json_extract(n.payload,'$.creation_date_ms')>=? AND json_extract(n.payload,'$.creation_date_ms')<?)
                OR a.filename LIKE ?) ORDER BY a.id LIMIT 128""",(start_ms,end_ms,day+'T%')).fetchall()
            options=[]
            for asset,revision,filename in rows:
                evidence=self.editorial._evidence(db,asset,revision,policy)
                if not evidence:continue
                ref,visibility,obs=evidence
                stamp=capture_timestamp(ref)
                if not stamp or not start_ms<=stamp[0]<end_ms or ref.get('capture_kind') in ('screenshot','screen_recording'):continue
                anchor=max(obs,key=lambda o:(o['end']-o['start'],len(o['description']),o['id']))
                text=anchor['description'].casefold()
                # Require positive evidence windows and a shared descriptive topic for multi-source suggestions.
                topics={t for t in config['topics'] if re.search(r'(?<!\w)'+re.escape(t.casefold())+r'(?!\w)',text)}
                if config['topics'] and not topics:continue
                left=ticks(anchor['start']);right=ticks(min(anchor['end'],ref['duration'],anchor['start']+20))
                if right-left<2_000_000:continue
                if profile=='blackbox_stock':continue # stock clips remain individual destination review items
                beat={'asset_id':asset,'revision':revision,'filename':filename,'start_us':left,'end_us':right,
                      'role':'unclassified','description':anchor['description'],'evidence_id':anchor['id'],
                      'evidence_fingerprint':anchor['fingerprint'],'capture_time_ms':stamp[0]}
                options.append((stamp[0],asset,topics,beat))
            options.sort(key=lambda x:(x[0],x[1]))
            if not options:return None
            common=sorted({t for _,_,topics,_ in options for t in topics})
            if not common:return None
            topic=max(common,key=lambda t:sum(t in row[2] for row in options))
            beats=[row[3] for row in options if topic in row[2]][:3]
            return self._cut('fresh_capture',day,'Fresh footage · '+topic,
                'Recent captures with sampled evidence of '+topic+'. Capture order is not verified narrative causality.',
                beats,profile,provenance={'capture_day_utc':day,'shared_topic':topic,'basis':'capture date and sampled descriptions; continuity, rights and creative intent unverified'})

    def cut_feed(self,profile='blackbox_stock',offset=0):
        """Live bounded projections; no media retrieval or production writes."""
        page=self.editorial.review_queue(profile,limit=6,offset=offset)
        cuts=[]
        for item in page['items']:
            try:cuts.append(self._review_cut(item))
            except ValueError:continue
        if offset==0 and profile!='blackbox_stock':
            from datetime import datetime,timezone,timedelta
            today=datetime.now(timezone.utc).date()
            recent=[]
            for i in range(7):
                fresh=self._fresh_cut((today-timedelta(days=i)).isoformat(),profile)
                if fresh:recent.append(fresh)
                if len(recent)>=3:break
            cuts=recent+cuts
        for plan in (self.discoveries.list(limit=6)['discoveries'] if offset==0 else []):
            try:cuts.append(self._discovery_cut(plan))
            except (ValueError,KeyError):continue
        with self.r.db() as db:
            revisions=[r[0] for r in db.execute('SELECT current_revision FROM compositions ORDER BY rowid DESC LIMIT 6')] if offset==0 else []
        for revision in revisions:
            try:cuts.append(self._composition_cut(revision))
            except (ValueError,KeyError):continue
        with self.r.db() as db:
            db.execute('BEGIN')
            result=[]
            for cut in cuts:
                available=self._cut_availability(db,cut)
                if any(x!='current_reference' for x in available['source_states']):continue
                if db.execute('SELECT 1 FROM cut_keeps WHERE id=?',(cut['cut_id'],)).fetchone():continue
                result.append(available)
            result,feedback=self._rank_cuts(db,result,profile)
            for cut in result:cut['destination_match']=self._destination_match(cut['manifest'],profile)
            # Keep the preference ordering within each destination context.
            result.sort(key=lambda c:({'profile_bound':0,'unassigned':1,'cross_profile':2}[c['destination_match']['kind']],
                                      -len(c['destination_match']['matched_topics'])))
        return {'cuts':result,'next_offset':page['next_offset'],'feedback_examples':feedback,'basis':'Live evidence projections; kept exact manifests omitted; explicit preference reranking within each page.'}

    def keep_cut(self,kind,key,expected_id,profile=None):
        """Resolve server-owned proposal again. Never trust a client-authored manifest."""
        # A retry of a completed Keep must return the original snapshot even if
        # the producer has advanced; never rewrite the snapshot.
        with self.r.db() as db:
            row=db.execute('SELECT payload,kept_at FROM cut_keeps WHERE id=?',(expected_id,)).fetchone()
            if row:
                manifest=json.loads(row[0])
                if digest(manifest)!=expected_id or (manifest['producer'],manifest['producer_key'],manifest['profile'])!=(kind,key,profile):
                    raise ValueError('Keep identity mismatch')
                return {**self._cut_availability(db,{'cut_id':expected_id,'manifest':manifest}),'kept_at':row[1]}
        if kind=='destination_review':
            page=self.editorial.review_queue(profile,limit=1,asset_id=key)
            if not page['items']:raise ValueError('Review evidence changed; refresh the feed')
            cut=self._review_cut(page['items'][0])
        elif kind=='discovery':
            plan=self.discoveries.get(key)
            if not plan:raise ValueError('Discovery changed; refresh the feed')
            cut=self._discovery_cut(plan)
        elif kind=='composition':cut=self._composition_cut(key)
        elif kind=='fresh_capture':
            cut=self._fresh_cut(key,profile)
            if not cut:raise ValueError('Fresh proposal changed; refresh the feed')
        else:raise ValueError('Unknown Cut producer')
        if cut['cut_id']!=expected_id:raise ValueError('Proposal changed; refresh before keeping')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            available=self._cut_availability(db,cut)
            if any(x!='current_reference' for x in available['source_states']):
                raise ValueError('Source changed; refresh before keeping')
            if kind in ('destination_review','fresh_capture'):
                for beat in cut['manifest']['beats']:
                    if evidence_fingerprint(db,beat['asset_id'],beat['revision'],beat['evidence_id'])!=beat['evidence_fingerprint']:
                        raise ValueError('Evidence changed; refresh before keeping')
            db.execute('INSERT OR IGNORE INTO cut_keeps VALUES(?,?,?)',
                       (cut['cut_id'],json.dumps(cut['manifest'],sort_keys=True,separators=(',',':'),allow_nan=False),time.time()))
            kept_at=db.execute('SELECT kept_at FROM cut_keeps WHERE id=?',(cut['cut_id'],)).fetchone()[0]
        return {**available,'kept_at':kept_at}

    def cut_shelf(self,limit=30,offset=0,profile=None):
        if not 1<=limit<=50 or not 0<=offset<=1_000_000:raise ValueError('Invalid Shelf page')
        if profile is not None and profile not in EDITORIAL_PROFILES:raise ValueError('Unknown creator profile')
        with self.r.db() as db:
            db.execute('BEGIN')
            rows=db.execute('SELECT id,payload,kept_at FROM cut_keeps ORDER BY kept_at DESC,id LIMIT ? OFFSET ?',
                            (limit+1,offset)).fetchall()
            items=[]
            for key,raw,kept_at in rows[:limit]:
                manifest=json.loads(raw)
                if digest(manifest)!=key:raise ValueError('Stored Cut identity mismatch')
                item={**self._cut_availability(db,{'cut_id':key,'manifest':manifest}),'kept_at':kept_at}
                if profile is not None:item['destination_match']=self._destination_match(manifest,profile)
                items.append(item)
        return {'cuts':items,'next_offset':offset+limit if len(rows)>limit else None}

    def interval_context(self,asset_id,revision,start,end):
        # Context is an inference, not a verified caption or rights assertion.
        with self.r.db() as db:
            rows=db.execute("SELECT r.id,r.payload FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.asset_id=? AND r.revision=? AND coalesce(c.active,1)=1 AND r.level='L0' ORDER BY r.rowid DESC LIMIT 32",(asset_id,revision)).fetchall()
        candidates=[]
        for key,raw in rows:
            try:
                record=json.loads(raw);value=record.get('value')
                if record.get('coverage')!='sampled_frames' or type(value) is not str or not value.strip():continue
                left,right=record.get('start_seconds'),record.get('end_seconds')
                if type(left) not in (int,float) or type(right) not in (int,float) or not 0<=left<=right<1e12:continue
                if right<start or left>end:continue
                # Only whole evidence windows within the proposed clip qualify as interval context.
                scoped=start<=left<=right<=end
                candidates.append((scoped,len(value.strip()),key,value.strip(),left,right))
            except (TypeError,ValueError,AttributeError):continue
        if not candidates:return None
        scoped,_,key,value,left,right=max(candidates)
        return {'description':value,'evidence_id':key,'source_revision':revision,'evidence_window':[left,right],
                'scope':'sampled_interval' if scoped else 'overlapping_asset_context',
                'operator_verified':False,'publication_keywords':[]}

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
        context=self.interval_context(asset['asset_id'],asset['revision'],selection['start'],selection['end'])
        proposals=[]
        for profile in profiles:
            key=digest({'refinement':refinement_id,'profile':profile,'version':1})
            recipe=self.create(Recipe(clip_id=selection['clip_id'],name='Inspected interval · '+profile,remove_audio=profile=='blackbox_stock'))
            proposal={'profile':profile,'selection_id':selection['clip_id'],'refinement_id':refinement_id,'recipe_id':recipe['recipe_id'],'recipe_revision':recipe['revision_id'],'quality_summary':refinement['summary'],'metadata':{'title':asset['filename'].rsplit('.',1)[0]+' · selected interval','description':'Draft source interval %.2f–%.2f seconds.'%(selection['start'],selection['end']),'publication_keywords':[],'state':'draft_requires_operator_review','basis':'source filename and measured interval; no caption generated'},'blockers':['Original-quality inspection required','Continuous-shot integrity and camera stability unverified','Rights clearance unknown','Destination policy review required'] if profile=='blackbox_stock' else ['Review interval and creative intent','Multi-source composition and captions not yet prepared','Rendering requires separate approval'],'submission_ready':False,'render_authorized':False,'media_written':False}
            if context:proposal['metadata']['semantic_context']=context
            with self.r.db() as db:db.execute('INSERT OR IGNORE INTO production_opportunities VALUES(?,?,?,?,?)',(key,asset['asset_id'],asset['revision'],profile,json.dumps(proposal)))
            proposals.append(key)
        return proposals
    def propose_next(self):
        with self.r.db() as db:
            row=db.execute("SELECT q.id FROM quality_refinements q JOIN media_assets a ON a.id=q.asset_id AND a.revision=q.revision WHERE q.state='completed' AND json_extract(q.payload,'$.refined_suggestion_id') IS NOT NULL AND NOT EXISTS(SELECT 1 FROM production_opportunities p WHERE json_extract(p.payload,'$.refinement_id')=q.id) ORDER BY q.updated LIMIT 1").fetchone()
        if not row:
            changed=self.discover_related()
            return bool(self.discoveries.reconcile()) or changed
        self.propose_refinement(row[0]);return True
    def opportunities(self):
        with self.r.db() as db:rows=db.execute('SELECT id,asset_id,revision,profile,payload FROM production_opportunities ORDER BY rowid DESC LIMIT 100').fetchall()
        result=[]
        for key,asset_id,revision,profile,payload in rows:
            asset=self.r.get(asset_id)
            if profile=='blackbox_stock' and asset.get('privacy',{}).get('visibility')!='commercial_candidate':continue
            draft=json.loads(payload);stale=asset['revision']!=revision
            # Recompute the evidence projection on read; keep original immutable draft bytes.
            draft['metadata'].pop('semantic_context',None)
            if not stale:
                with self.r.db() as db:clip=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(draft['selection_id'],)).fetchone()
                if clip:
                    selection=json.loads(clip[0])
                    if selection.get('asset_id')==asset_id and selection.get('revision')==revision:
                        context=self.interval_context(asset_id,revision,selection['start'],selection['end'])
                        if context:draft['metadata']['semantic_context']=context
            result.append({'opportunity_id':key,'asset_id':asset_id,'source_revision':revision,'source_stale':stale,'privacy':asset.get('privacy'),**draft})
        return {'opportunities':result}

    def discover_related(self):
        if time.monotonic()-self.last_related_scan<60:return False
        self.last_related_scan=time.monotonic()
        # Bounded derived suggestions, not a full-library graph or another worker.
        # Invalid cached JSON and inactive concept nodes cannot generate suggestions.
        with self.r.db() as db:
            rows=db.execute("SELECT r.id,r.asset_id,r.revision,r.payload FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.id LIKE 'concepts:%' AND coalesce(c.active,1)=1 AND CASE WHEN json_valid(r.payload) THEN json_type(r.payload,'$.candidates')='array' AND json_array_length(r.payload,'$.candidates')>0 ELSE 0 END ORDER BY r.rowid DESC LIMIT 600").fetchall()
        selections={}
        for item in self.r.native.perception.quality.suggestions()['suggestions']:
            if not item['stale']:selections.setdefault(item['asset_id'],item)
        generic={'people','children','indoors','outdoors','buildings','travel','artwork'}
        assets={}
        for node,asset,revision,payload in rows:
            if asset not in selections:continue
            if asset not in assets and len(assets)>=80:continue
            try:
                record=json.loads(payload)
                candidates=record.get('candidates')
                timestamp=record.get('start_seconds')
                if (type(candidates) is not list or type(timestamp) not in (int,float) or
                        not 0<=timestamp<1000000000000 or
                        any(type(candidate) is not dict or type(candidate.get('label')) is not str or
                            not candidate['label'].strip() for candidate in candidates)):
                    continue
            except (AttributeError,TypeError,ValueError):
                continue
            start,end=selections[asset].get('start'),selections[asset].get('end')
            if type(start) not in (int,float) or type(end) not in (int,float) or not 0<=start<end<1000000000000 or not start<=timestamp<=end:continue
            entry=assets.setdefault(asset,{'asset_id':asset,'revision':revision,'selection_id':selections[asset]['clip_id'],'concepts':set(),'label_support':{},'evidence_ids':[]})
            for candidate in candidates:
                if candidate['label'] not in generic:entry['label_support'].setdefault(candidate['label'],set()).add(round(timestamp,6))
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
            if dict(db.execute("SELECT id,payload FROM media_relationships WHERE id NOT LIKE 'visual-neighbors:%'"))==dict(selected):return False
            db.execute("DELETE FROM media_relationships WHERE id NOT LIKE 'visual-neighbors:%'")
            db.executemany('INSERT INTO media_relationships VALUES(?,?)',selected)
        return bool(selected)

    def hydrate_related(self,policy):
        """One bounded, owner-only neighbor hydration from already persisted vectors."""
        if time.monotonic()-self.last_neighbor_scan<30:return False
        self.last_neighbor_scan=time.monotonic()
        from array import array
        import math
        with self.r.db() as db:
            query="""SELECT r.id,r.asset_id,r.revision,r.space,r.vector FROM retrieval_records r
                JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision
                LEFT JOIN context_nodes c ON c.node_id=r.id
                LEFT JOIN media_relationships m ON m.id='visual-neighbors:'||r.asset_id
                WHERE r.provider='apple_photos' AND r.level='L3' AND r.id LIKE '%:visual:%'
                AND r.vector IS NOT NULL AND r.synced=1 AND coalesce(c.active,1)=1
                AND EXISTS(SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                    WHERE n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
                    AND json_extract(n.payload,'$.media_type')='video'
                    AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screen_recording','screenshot')))
                AND (m.id IS NULL OR json_extract(m.payload,'$.revision')!=a.revision
                    OR NOT EXISTS(SELECT 1 FROM retrieval_records seed LEFT JOIN context_nodes sc ON sc.node_id=seed.id
                        WHERE seed.id=json_extract(m.payload,'$.node_id') AND seed.asset_id=a.id
                        AND seed.revision=a.revision AND seed.vector IS NOT NULL AND coalesce(sc.active,1)=1))"""
            args=[int(policy.include_screen_media)]
            if policy.asset_ids:query+=' AND a.id IN ('+','.join('?' for _ in policy.asset_ids)+')';args.extend(policy.asset_ids)
            row=db.execute(query+' ORDER BY CASE WHEN m.id IS NULL THEN 0 ELSE 1 END,r.asset_id,r.id LIMIT 1',args).fetchone()
        if not row:return False
        node,asset,rev,space,blob=row
        vector=array('f');vector.frombytes(blob)
        if len(vector)!=json.loads(space)['dimensions'] or not all(math.isfinite(v) for v in vector):return False
        try:matches=self.r.native.retrieval.backend.search(space,list(vector),40,{'provider':'apple_photos','level':'L3'})
        except Exception:return False
        found=[];seen={asset}
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            def current(identity):
                return db.execute("""SELECT r.asset_id,r.revision FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision
                    LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.id=? AND r.space=? AND r.level='L3'
                    AND r.id LIKE '%:visual:%' AND r.vector IS NOT NULL AND coalesce(c.active,1)=1
                    AND EXISTS(SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                        WHERE n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
                        AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screen_recording','screenshot')))""",(identity,space,int(policy.include_screen_media))).fetchone()
            origin=current(node)
            if not origin or tuple(origin)!=(asset,rev):return False
            for match in matches:
                score=match.get('semantic_score')
                if type(score) not in (float,int) or not math.isfinite(score) or score<.65:continue
                target=current(match['id'])
                if not target or target[0] in seen:continue
                if policy.asset_ids and target[0] not in policy.asset_ids:continue
                seen.add(target[0]);found.append({'asset_id':target[0],'revision':target[1],'node_id':match['id'],'similarity':round(score,6)})
                if len(found)>=5:break
            payload={'kind':'visual_neighbors','asset_id':asset,'revision':rev,'space':space,'node_id':node,'checked_at':time.time(),
                     'neighbors':found,'coverage':'one sampled frame; approximate same-space similarity, not same event or identity'}
            db.execute('INSERT OR REPLACE INTO media_relationships VALUES(?,?)',('visual-neighbors:'+asset,json.dumps(payload)))
        return True

    def visual_neighbors(self,db,asset,revision):
        row=db.execute('SELECT payload FROM media_relationships WHERE id=?',('visual-neighbors:'+asset,)).fetchone()
        if not row:return {'state':'pending','neighbors':[]}
        record=json.loads(row[0])
        if record.get('revision')!=revision:return {'state':'stale','neighbors':[]}
        def valid(a,rev,node):
            return db.execute("""SELECT 1 FROM retrieval_records r JOIN media_assets m ON m.id=r.asset_id AND m.revision=r.revision
                LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.id=? AND r.asset_id=? AND r.revision=? AND r.space=?
                AND r.vector IS NOT NULL AND coalesce(c.active,1)=1 AND EXISTS(SELECT 1 FROM native_assets n
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE n.asset_id=m.id AND json_extract(n.payload,'$.revision')=m.revision)""",
                (node,a,rev,record['space'])).fetchone()
        if not valid(asset,revision,record['node_id']):return {'state':'stale','neighbors':[]}
        values=[n for n in record['neighbors'] if valid(n['asset_id'],n['revision'],n['node_id'])]
        return {'state':'sampled','neighbors':values,'coverage':record['coverage']}

    def seed_discovery(self, asset_id, revision, limit=6, *, _db=None):
        """Read-only source-anchored discovery using existing evidence admission.

        Similarity is an operator review candidate, never proof of a shared event.
        """
        if (type(asset_id) is not str or not re.fullmatch(r'[a-f0-9]{64}',asset_id)
                or type(revision) is not str or not 1<=len(revision)<=128
                or type(limit) is not int or not 2<=limit<=6):
            raise ValueError('Exact seed identity and bounded candidate limit required')
        def pending(state):
            return {'seed_asset_id':asset_id,'seed_revision':revision,'state':state,
                    'sources':[],'scene_intervals':[],'requires_review':True,
                    'event_verified':False,'render_authorized':False,'media_acquired':False}
        from contextlib import nullcontext
        with (self.r.db() if _db is None else nullcontext(_db)) as db:
            if _db is None:db.execute('BEGIN')
            neighbors=self.visual_neighbors(db,asset_id,revision)
            if neighbors['state']!='sampled':return pending(neighbors['state'])
            row=db.execute("SELECT payload FROM media_relationships WHERE id=?",
                           ('visual-neighbors:'+asset_id,)).fetchone()
            if not row:return pending('unavailable')
            try:
                evidence=json.loads(row[0]);seed=evidence['node_id']
                if not isinstance(seed,str) or not seed:return pending('unavailable')
                matches=[{'asset_id':asset_id,'revision':revision,'node_id':seed}]
                ordered=sorted(neighbors['neighbors'],key=lambda n:(-n['similarity'],n['asset_id']))
                matches.extend({'asset_id':n['asset_id'],'revision':n['revision'],
                                'node_id':n['node_id']} for n in ordered)
                if len(matches)<2:return pending('no_current_neighbors')
                candidates=contextual_candidates(db,{'visual':{'matches':matches}},6,
                                                discovery_type='story',expanded=True)
                qualified={(s['asset_id'],s['revision']):s for s in candidates['sources']}
                root=qualified.get((asset_id,revision))
                if root is None:return pending('seed_evidence_unavailable')
                selected=[root]
                for n in ordered:
                    source=qualified.get((n['asset_id'],n['revision']))
                    if source is not None and source not in selected:selected.append(source)
                    if len(selected)>=limit:break
                if len(selected)<2:return pending('neighbor_evidence_unavailable')
                selected.sort(key=lambda s:(s['capture_time_ms'] is None,
                                            s['capture_time_ms'] or 0,s['asset_id']))
                try:from .discovery_plans import contextual_delivery
                except ImportError:from discovery_plans import contextual_delivery
                delivery=contextual_delivery(selected)
                try:from .discovery_plans import contextual_fingerprint
                except ImportError:from discovery_plans import contextual_fingerprint
                fingerprints=[contextual_fingerprint(db,s['asset_id'],s['revision'],e['record_id'],e['channel'])
                              for s in selected for e in s['evidence']]
                if not all(fingerprints):return pending('evidence_unavailable')
                candidate_id=digest({'seed_asset_id':asset_id,'seed_revision':revision,'limit':limit,
                                     'sources':selected,'fingerprints':fingerprints})
                return {'kind':'seed_anchored_visual_candidate','candidate_id':candidate_id,
                        'seed_asset_id':asset_id,'seed_revision':revision,
                        'seed_evidence_id':seed,
                        'state':'reviewable' if delivery['scene_intervals'] else 'membership_only',
                        'sources':selected,'source_count':len(selected),
                        **delivery,'requires_review':True,'event_verified':False,
                        'project_verified':False,'render_authorized':False,
                        'execution_authorized':False,'media_acquired':False,
                        'basis':'Current same-space sampled visual neighbors; intervals require their own observations',
                        'coverage':'Bounded vector neighborhood, not complete library search'}
            except (KeyError,TypeError,ValueError,sqlite3.Error):
                return pending('evidence_unavailable')

    def save_seed_discovery(self,asset_id,revision,candidate_id,limit=6,*,confirmed=False):
        """Persist only the exact reviewed candidate in the canonical relationship ledger."""
        if confirmed is not True:raise PermissionError('Explicit seed candidate review required')
        if type(candidate_id) is not str or not re.fullmatch(r'[a-f0-9]{64}',candidate_id):
            raise ValueError('Exact seed candidate identity required')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            result=self.seed_discovery(asset_id,revision,limit,_db=db)
            if result.get('candidate_id')!=candidate_id:
                raise ValueError('Seed candidate changed; review again')
            key=self.relationship_ledger.save_context(db,{**result,'discovery_type':'story'},
                                                     'Visual seed '+asset_id)
            if not key:raise ValueError('At least two current sources required')
            return {**result,'relationship_id':key,'saved':True,'publishing_allowed':False}

    def relationships(self,candidate_rows=None):
        # Read-only reconciliation of the rebuildable suggestion cache.
        # Saved selections, current revisions and active concept support must match.
        with self.r.db() as db:
            db.execute('BEGIN')  # Stable SQLite snapshot for the cached relation and all evidence queries.
            rows=candidate_rows if candidate_rows is not None else db.execute("SELECT id,payload FROM media_relationships WHERE id NOT LIKE 'visual-neighbors:%' LIMIT 20").fetchall()
            eligible=[]
            for key,payload in rows:
                try:
                    relation=json.loads(payload)
                    sources=relation['sources']
                    shared=relation['shared_concepts']
                    if (relation.get('kind')!='shared_inferred_concepts' or not isinstance(shared,list) or
                            len(shared)<2 or any(type(label) is not str or not label.strip() for label in shared) or
                            len(set(shared))!=len(shared) or not isinstance(sources,list) or len(sources)!=2):
                        continue
                    valid=[]
                    scene_intervals=[]
                    for source in sources:
                        asset_id=source['asset_id']
                        revision=source['revision']
                        identifiers=source['evidence_ids']
                        expected=source['concept_sample_times']
                        if type(expected) is not dict or set(expected)!=set(shared):break
                        if any(type(expected[label]) is not list or len(expected[label])<2 or any(type(t) not in (int,float) or not 0<=t<1000000000000 for t in expected[label]) or expected[label]!=sorted(set(expected[label])) for label in shared):break
                        if not isinstance(identifiers,list) or not identifiers or len(set(identifiers))!=len(identifiers):
                            break
                        asset=db.execute('SELECT revision FROM media_assets WHERE id=?',(asset_id,)).fetchone()
                        clip=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(source['selection_id'],)).fetchone()
                        if not asset or asset[0]!=revision or not clip:
                            break
                        selection=json.loads(clip[0])
                        if selection.get('asset_id')!=asset_id or selection.get('revision')!=revision:
                            break
                        start,end=selection.get('start'),selection.get('end')
                        if type(start) not in (int,float) or type(end) not in (int,float) or not 0<=start<end<1000000000000:break
                        support={label:set() for label in shared}
                        for evidence_id in identifiers:
                            evidence=db.execute("SELECT r.payload FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.id=? AND r.asset_id=? AND r.revision=? AND r.id LIKE 'concepts:%' AND coalesce(c.active,1)=1",(evidence_id,asset_id,revision)).fetchone()
                            if not evidence:
                                break
                            record=json.loads(evidence[0])
                            timestamp=record.get('start_seconds')
                            if type(timestamp) not in (int,float) or not 0 <= timestamp < 1000000000000:
                                break
                            if not start<=timestamp<=end:break
                            sample=round(timestamp,6)
                            for candidate in record.get('candidates',[]):
                                label=candidate.get('label')
                                if label in support:
                                    support[label].add(sample)
                        else:
                            if all(sorted(support[label])==expected.get(label) and len(support[label])>=2 for label in shared):
                                valid.append(asset_id)
                                scene_intervals.append({'asset_id':asset_id,'revision':revision,
                                    'selection_id':source['selection_id'],'start_us':ticks(start),'end_us':ticks(end)})
                                continue
                        break
                    if len(valid)==2 and len(set(valid))==2:
                        eligible.append((key,{**relation,'scene_intervals':scene_intervals}))
                except (AttributeError,KeyError,TypeError,ValueError,IndexError,sqlite3.Error):
                    continue
        result=[]
        for key,relation in eligible:
            try:
                sources=[self.r.get(x['asset_id']) for x in relation['sources']]
                if any(a['revision']!=s['revision'] for a,s in zip(sources,relation['sources'])):
                    continue
                result.append({'relationship_id':key,**relation,'assets':self.r.native.perception.enrich_cards(sources)})
            except (KeyError,ValueError):
                continue
        return {'relationships':result,'coverage':'bounded current indexed assets with saved selections',
                'narrative_evidence':'Use current authorized speech records for narrative review',
                'temporal_relationships':'Use capture timeline for provider timestamp comparisons; chronology requires review'}

    @staticmethod
    def _contextual_plan(db,key,profile=None,*,current=True,chapter_id=None):
        if chapter_id is not None:
            report=Production._chapter_report(db,key,profile,current=current)
            chapter=next((c for c in report['chapters'] if c['chapter_id']==chapter_id),None)
            if not chapter:raise ValueError('Chapter evidence changed or is unavailable')
            return chapter['plan']
        if profile is None:return contextual_editorial_proposal(db,key,current=current)
        if profile not in EDITORIAL_PROFILES:raise ValueError('Unknown creator profile')
        return contextual_destination_proposal(db,key,profile,EDITORIAL_PROFILES[profile],current=current)

    @staticmethod
    def _chapter_report(db,key,profile=None,*,current=True):
        try:from .discovery_plans import contextual_chapter_proposal
        except ImportError:from discovery_plans import contextual_chapter_proposal
        if profile is not None and profile not in EDITORIAL_PROFILES:raise ValueError('Unknown creator profile')
        return contextual_chapter_proposal(db,key,profile,EDITORIAL_PROFILES.get(profile),current=current)

    def contextual_chapters(self,key,profile=None):
        with self.r.db() as db:
            db.execute('BEGIN')
            return self._chapter_report(db,key,profile)

    @staticmethod
    def _editorial_shared_group(db,key):
        """Read-only plugin cannot infer sharing of private groups or transcripts."""
        row=db.execute("SELECT payload FROM contextual_relationships WHERE id=? AND kind='contextual_collection_candidate'",(key,)).fetchone()
        if not row:return False
        group=json.loads(row[0])
        sources=group.get('sources',[])
        if not sources:return False
        for source in sources:
            scope=db.execute('SELECT visibility FROM asset_scopes WHERE asset_id=?',(source['asset_id'],)).fetchone()
            if not scope or scope[0] not in ('personal','commercial_candidate'):return False
            for entry in source.get('evidence',[]):
                if entry.get('modality')=='speech' or ':speech:' in entry['record_id'] or entry.get('predicate') in ('visible_poster_description','sampled_frame_caption_summary'):return False
                observation=db.execute('SELECT payload FROM retrieval_records WHERE id=?',(entry['record_id'],)).fetchone()
                if not observation or json.loads(observation[0]).get('modality')=='audio':return False
        return True

    def editorial_library(self,limit=20,offset=0,*,shared=False):
        """Bounded cross-project recall from canonical saved groups, not a second store."""
        if not 1<=limit<=50 or not 0<=offset<=1000000:raise ValueError('Invalid editorial library page')
        result=[]
        with self.r.db() as db:
            db.execute('BEGIN')
            rows=db.execute("""SELECT id,payload FROM contextual_relationships
                WHERE kind='contextual_collection_candidate' AND state='current'
                ORDER BY updated DESC,id LIMIT ? OFFSET ?""",(limit+1,offset)).fetchall()
            for key,raw in rows[:limit]:
                try:
                    if shared and not self._editorial_shared_group(db,key):continue
                    plan=self._contextual_plan(db,key)
                    group=json.loads(raw)
                    entry={'relationship_id':key,'discovery_type':plan['discovery_type'],
                           'source_count':plan['source_count'],'supported_scene_count':len(plan['scenes']),
                           'review_duration_us':plan['duration_us'],'requires_review':True}
                    if not shared:entry.update(title=group.get('title','Saved group'),speech_sources=plan['speech_sources'])
                    result.append(entry)
                except (ValueError,TypeError,KeyError):continue
        # Do not disclose private row counts or cursor positions to the restricted transport.
        return {'projects':result,**({} if shared else {'next_offset':offset+limit if len(rows)>limit else None}),
                'scope':'shared visual-only group summaries' if shared else 'operator current saved groups',
                'publication_history_verified':False,'execution_authorized':False}

    def shared_editorial_proposal(self,key,profile=None):
        with self.r.db() as db:
            db.execute('BEGIN')
            if not self._editorial_shared_group(db,key):raise ValueError('Shared project unavailable')
            plan=self._contextual_plan(db,key,profile)
            # A query-derived title is not a separately shared field.
            return {k:v for k,v in plan.items() if k not in ('title','plan_id')}

    def expand_saved_group(self,key,limit=50,preview_id=None):
        if not re.fullmatch(r'[a-f0-9]{64}',key) or not 2<=limit<=50:raise ValueError('Invalid group expansion request')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE' if preview_id else 'BEGIN')
            row=db.execute("SELECT payload FROM contextual_relationships WHERE id=? AND kind='contextual_collection_candidate' AND state='current'",(key,)).fetchone()
            if not row:raise ValueError('Saved group unavailable')
            group=json.loads(row[0])
            if discovery_identity(group)!=key or not RelationshipLedger.valid(db,group,relationship_policy(db)):
                raise ValueError('Saved group evidence changed')
            query=group['title']
            if discovery_identity(query.strip().casefold())!=group['query_digest']:
                raise ValueError('Original query was truncated; search again with the full query')
            sources=group['sources']
            hits=[{'node_id':source['evidence'][i]['record_id'],'asset_id':source['asset_id'],'revision':source['revision']}
                for i in range(max(len(s['evidence']) for s in sources)) for source in sources
                if i<len(source['evidence']) and source['evidence'][i]['channel']=='text']
            result=expand_contextual_candidates(db,{'text':{'matches':hits}},query,limit,discovery_type=group['discovery_type'])
            identity=digest({'original_group':key,'result':result})
            if preview_id and preview_id!=identity:raise ValueError('Expansion changed; review again')
            saved=self.relationship_ledger.save_context(db,result,query) if preview_id else None
            response={**result,'title':query,'title_basis':'query_label','query':query,
                'original_group_id':key,'original_source_count':len(sources),'expansion_id':identity,
                'relationship_id':saved,'media_acquired':False}
        if saved:
            response['enrichment']=self._project_demand(result)
        return response

    def project_interest(self,key):
        """Refresh demand from current evidence; saved membership stays immutable."""
        return self._project_demand(self.expand_saved_group(key))

    def replenish_project_demand(self):
        """Fair bounded upkeep in the existing relationship worker; no new grants."""
        now=time.monotonic()
        if now<getattr(self,'_project_replenish_after',0) or self.r.native.maintenance:return 0
        self._project_replenish_after=now+300
        with self.r.db() as db:
            policy=self.editorial._policy(db)
            if not (policy.get('enabled') and policy.get('semantic_enrichment')):return 0
            cursor=getattr(self,'_project_replenish_cursor',0)
            rows=db.execute("SELECT rowid,id FROM contextual_relationships WHERE kind='contextual_collection_candidate' AND state='current' AND coalesce(json_extract(payload,'$.automatic_refinement'),0)=0 AND rowid>? ORDER BY rowid LIMIT 2",(cursor,)).fetchall()
            if not rows:
                self._project_replenish_cursor=0
                return 0
        try:from .project_refinement import refinement_action
        except ImportError:from project_refinement import refinement_action
        recorded=0
        for position,key in rows:
            self._project_replenish_cursor=position
            try:
                preview=self.expand_saved_group(key)
                with self.r.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    old=db.execute("SELECT payload FROM contextual_relationships WHERE id=? AND state='current'",(key,)).fetchone()
                    if not old:raise ValueError('Refinement parent unavailable')
                    previous=json.loads(old[0])
                    policy=relationship_policy(db)
                    if discovery_identity(previous)!=key or not RelationshipLedger.valid(db,previous,policy):
                        raise ValueError('Refinement parent evidence changed')
                    current=db.execute("""SELECT id,payload FROM contextual_relationships
                        WHERE kind='contextual_collection_candidate' AND state='current'
                        AND json_extract(payload,'$.automatic_refinement')=1
                        AND json_extract(payload,'$.refines_group_id')=?
                        ORDER BY updated DESC,id LIMIT 1""",(key,)).fetchone()
                    prior=json.loads(current[1]) if current else None
                    if prior is not None and (discovery_identity(prior)!=current[0]
                            or not RelationshipLedger.valid(db,prior,policy)):
                        db.execute("UPDATE contextual_relationships SET state='superseded' WHERE id=?",(current[0],))
                        prior=None;current=None
                    action=refinement_action(previous['sources'],
                        prior['sources'] if prior is not None else None,preview['sources'])
                    if action=='publish':
                        self.relationship_ledger.save_context(db,preview,preview['query'],automatic_parent=key)
                    elif action=='revert_to_original':
                        db.execute("""UPDATE contextual_relationships SET state='superseded'
                            WHERE kind='contextual_collection_candidate' AND state='current'
                            AND json_extract(payload,'$.automatic_refinement')=1
                            AND json_extract(payload,'$.refines_group_id')=?""",(key,))
                recorded+=self._project_demand(preview,limit=6)['priority_recorded']
            except (ValueError,KeyError):continue # stale/revoked evidence cannot create demand
        return recorded

    def _project_demand(self,preview,limit=12):
        """Offer bounded scheduler hints, never jobs or acquisition permissions."""
        missing=[s for s in preview['sources'] if not s['scene_intervals']]
        candidates=[]
        with self.r.db() as db:
            db.execute('BEGIN')
            policy=self.editorial._policy(db)
            if not policy.get('enabled') or not policy.get('semantic_enrichment'):
                return {'priority_recorded':0,'remaining_candidates':len(missing),'reason':'enrichment_disabled'}
            now=time.time()
            for source in missing:
                asset,rev=source['asset_id'],source['revision']
                if policy.get('asset_ids') and asset not in policy['asset_ids']:continue
                if db.execute("""SELECT 1 FROM indexing_progress WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped'""",
                    (asset,rev,asset,rev,asset,rev)).fetchone():continue
                row=db.execute("""SELECT n.agent_id,n.local_id,coalesce(d.updated,0),coalesce(d.expires,0)
                    FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                    JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
                    LEFT JOIN intelligence_demand d ON d.owner=n.agent_id AND d.asset_id=n.asset_id AND d.revision=?
                    WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision
                    AND json_extract(n.payload,'$.media_type')='video'
                    AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screen_recording','screenshot'))
                    ORDER BY g.last_seen DESC,n.agent_id LIMIT 1""",
                    (rev,rev,asset,int(policy.get('include_screen_media',False)))).fetchone()
                if row and row[3]<=now:candidates.append((row[2],asset,rev,row[0],row[1]))
        candidates.sort()
        recorded=sum(int(self.r.native.record_interest(owner,local,rev,'select'))
                     for _,asset,rev,owner,local in candidates[:limit])
        return {'priority_recorded':recorded,'remaining_candidates':len(candidates)-recorded,
                'missing_timed_sources':len(missing),'media_acquired':False,
                'basis':'Bounded scheduler hints; existing consent, cooldown and resource policies apply'}

    def contextual_proposal(self,key,profile=None,chapter_id=None):
        with self.r.db() as db:
            db.execute('BEGIN')
            return self._contextual_plan(db,key,profile,chapter_id=chapter_id)

    @staticmethod
    def _track_plan(db,key,profile=None,chapter_id=None,*,expanded_broll=False,current=True):
        plan=Production._contextual_plan(db,key,profile,chapter_id=chapter_id,current=current)
        supplemental=None
        if expanded_broll:
            if not chapter_id:raise ValueError('Expanded B-roll requires an exact chapter')
            report=Production._chapter_report(db,key,profile,current=current)
            supplemental=[s for c in report['chapters'] if c['chapter_id']!=chapter_id
                          for s in c['plan']['scenes'] if s['evidence_modality']=='visual'
                          and s['interval_basis']=='observed_interval']
        observations={}
        for scene in plan['scenes']+(supplemental or []):
            row=db.execute('SELECT payload FROM retrieval_records WHERE id=? AND asset_id=? AND revision=?',
                (scene['evidence_id'],scene['asset_id'],scene['revision'])).fetchone()
            if not row:raise ValueError('Track evidence unavailable')
            observations[scene['evidence_id']]=json.loads(row[0])
        result=editorial_track_review(plan,observations,supplemental_visual=supplemental)
        return {**result,**({'chapter_id':chapter_id} if chapter_id else {})}

    def contextual_tracks(self,key,profile=None,chapter_id=None,*,expanded_broll=False):
        with self.r.db() as db:
            db.execute('BEGIN')
            return self._track_plan(db,key,profile,chapter_id,expanded_broll=expanded_broll)

    @staticmethod
    def _track_content(plan,edits=None):
        if not plan['tracks']['picture']:raise ValueError('No supported picture intervals')
        candidates={x['evidence_id']:x for x in plan['tracks']['broll_candidates']}
        passages={x['evidence_id']:x for x in plan['tracks']['dialogue']}
        if edits is None:
            edits=[OverlayEdit(evidence_id=x['evidence_id'],timeline_start_us=x['timeline_start_us']) for x in candidates.values()]
        overlays=[];seen=set()
        for edit in edits:
            item=candidates.get(edit.evidence_id)
            if not item or edit.evidence_id in seen:raise ValueError('Unknown or duplicate B-roll evidence')
            seen.add(edit.evidence_id)
            parent=passages[item['supports_evidence_id']]
            start=edit.timeline_start_us;end=start+item['duration_us']
            if not parent['timeline_start_us']<=start<end<=parent['timeline_start_us']+parent['duration_us']:
                raise ValueError('Overlay must remain inside its supported dialogue passage')
            overlays.append({**item,'timeline_start_us':start,'role':'review_selected_broll'})
        overlays.sort(key=lambda x:(x['timeline_start_us'],x['evidence_id']))
        if any(a['timeline_start_us']+a['duration_us']>b['timeline_start_us'] for a,b in zip(overlays,overlays[1:])):
            raise ValueError('Overlapping B-roll overlays')
        return {'schema_version':1,'kind':'editorial_multitrack_draft','relationship_id':plan['relationship_id'],
            **({'chapter_id':plan['chapter_id']} if plan.get('chapter_id') else {}),
            **({'expanded_broll':True} if plan.get('expanded_broll') else {}),
            'profile':plan['profile'],'track_plan_id':plan['track_plan_id'],'rate':plan['rate'],'duration_us':plan['duration_us'],
            'tracks':{'picture':plan['tracks']['picture'],'dialogue':plan['tracks']['dialogue'],'broll':overlays},
            'audio_policy':plan['audio_policy'],'requires_review':True,'alignment_verified':False,
            'execution_authorized':False,'render_authorized':False,'publishing_allowed':False}

    @staticmethod
    def _splice_content(db,key,cut_us):
        try:from .music_passage_review import splice_review_content
        except ImportError:from music_passage_review import splice_review_content
        row=db.execute("SELECT payload FROM render_jobs WHERE id=? AND state='completed'",(key,)).fetchone()
        if not row:raise ValueError('Completed alignment receipt unavailable')
        receipt=json.loads(row[0])
        if receipt.get('job_id')!=key:raise ValueError('Alignment receipt identity mismatch')
        content=splice_review_content(receipt,cut_us)
        for item in content['tracks']['picture']:
            row=db.execute('SELECT revision FROM media_assets WHERE id=?',(item['asset_id'],)).fetchone()
            if not row or row[0]!=item['revision']:raise ValueError('Splice source revision changed')
            rows=db.execute("""SELECT json_extract(n.payload,'$.duration') FROM native_assets n
                JOIN media_agents a ON a.id=n.agent_id AND a.revoked=0
                WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=?""",
                (item['asset_id'],item['revision'])).fetchall()
            if not any(type(d) in (int,float) and d*1000000+1>=item['end_us'] for d, in rows):
                raise ValueError('Current splice source unavailable')
        return content

    def splice_review(self,key,cut_us,confirmed=False):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE' if confirmed else 'BEGIN')
            content=self._splice_content(db,key,cut_us)
            draft_id=digest({'kind':'waveform_bound_splice','receipt_id':key,'cut_us':cut_us})
            revision=digest({'draft_id':draft_id,'parent_revision':None,'content':content})
            result={'draft_id':draft_id,'revision_id':revision,'parent_revision':None,
                    'content':content,'state':'review_only','media_written':False,'execution_authorized':False}
            if confirmed is True:
                db.execute('INSERT OR IGNORE INTO editorial_track_revisions VALUES(?,?,?,?)',
                    (revision,draft_id,None,json.dumps(result,sort_keys=True)))
                db.execute('INSERT OR IGNORE INTO editorial_track_drafts VALUES(?,?,?,?)',
                    (draft_id,key,revision,time.time()))
                return self._read_track_revision(db,draft_id,revision)
            return {**result,'state':'proposed','saved':False}

    def save_track_draft(self,key,body):
        if body.confirmed is not True:raise ValueError('Explicit review and save confirmation required')
        if bool(body.draft_id)!=bool(body.expected_revision):raise ValueError('Edits require draft ID and expected revision')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            plan=self._track_plan(db,key,body.profile,body.chapter_id,**({'expanded_broll':True} if body.expanded_broll else {}))
            if plan['track_plan_id']!=body.track_plan_id:raise ValueError('Track proposal changed; review again')
            content=self._track_content(plan,body.overlays)
            key_id=digest({'kind':'editorial_multitrack_draft','relationship_id':key,'track_plan_id':body.track_plan_id})
            if body.draft_id and body.draft_id!=key_id:raise ValueError('Draft origin mismatch')
            row=db.execute('SELECT current_revision FROM editorial_track_drafts WHERE id=?',(key_id,)).fetchone()
            parent=row[0] if row else None
            if parent:
                current=self._read_track_revision(db,key_id,parent)
                # Same content can be retried without creating a new revision.
                if current['content']==content and (not body.expected_revision or body.expected_revision in (parent,current['parent_revision'])):return current
                if body.expected_revision!=parent:raise ValueError('Draft changed; reload current revision')
            elif body.expected_revision:raise ValueError('Draft unavailable')
            revision=digest({'draft_id':key_id,'parent_revision':parent,'content':content})
            result={'draft_id':key_id,'revision_id':revision,'parent_revision':parent,'content':content,
                'state':'review_only','media_written':False,'execution_authorized':False}
            db.execute('INSERT INTO editorial_track_revisions VALUES(?,?,?,?)',(revision,key_id,parent,json.dumps(result,sort_keys=True)))
            db.execute("""INSERT INTO editorial_track_drafts VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                current_revision=excluded.current_revision,updated=excluded.updated""",(key_id,key,revision,time.time()))
            return result

    @staticmethod
    def _read_track_revision(db,draft_id,revision,*,review_only=False):
        row=db.execute('SELECT parent_id,payload FROM editorial_track_revisions WHERE id=? AND draft_id=?',(revision,draft_id)).fetchone()
        if not row:raise ValueError('Draft revision unavailable')
        item=json.loads(row[1]);content=item['content']
        if item['draft_id']!=draft_id or item['revision_id']!=revision or item['parent_revision']!=row[0] or digest({
            'draft_id':draft_id,'parent_revision':row[0],'content':content})!=revision:
            raise ValueError('Draft integrity check failed')
        if content.get('audio_policy')=='waveform_bound_splice_audition':
            review=content['splice_review']
            if Production._splice_content(db,review['receipt_id'],review['cut_us'])!=content:
                raise ValueError('Splice source evidence changed')
            return {'draft_id':draft_id,'revision_id':revision,'parent_revision':row[0],'content':content,
                    'state':'review_only','media_written':False,'execution_authorized':False}
        # Read-only recall may inspect a retired automatic suggestion when its
        # exact original sources and evidence still validate. Editing, render
        # admission and execution retain the current-group fence.
        plan=Production._track_plan(db,content['relationship_id'],content['profile'],content.get('chapter_id'),
            current=not review_only,**({'expanded_broll':True} if content.get('expanded_broll') else {}))
        if plan['track_plan_id']!=content['track_plan_id']:raise ValueError('Draft source evidence changed')
        edits=[OverlayEdit(evidence_id=x['evidence_id'],timeline_start_us=x['timeline_start_us']) for x in content['tracks']['broll']]
        if Production._track_content(plan,edits)!=content:raise ValueError('Draft track validation failed')
        result={'draft_id':draft_id,'revision_id':revision,'parent_revision':row[0],'content':content,
            'state':'review_only','media_written':False,'execution_authorized':False}
        if review_only:
            group=db.execute("SELECT state FROM contextual_relationships WHERE id=? AND kind='contextual_collection_candidate'",
                (content['relationship_id'],)).fetchone()
            if group and group[0]=='superseded':result['source_group_superseded']=True
        return result

    def _technical_track_plan(self,db,draft_id,revision):
        row=db.execute('SELECT current_revision FROM editorial_track_drafts WHERE id=?',(draft_id,)).fetchone()
        if not row or row[0]!=revision:raise ValueError('Current track draft revision required')
        try:from .multitrack_render import build_track_render_plan
        except ImportError:from multitrack_render import build_track_render_plan
        draft=self._read_track_revision(db,draft_id,revision)
        if draft['content'].get('profile')!='personal_story':raise ValueError('Personal draft required')
        return build_track_render_plan(draft)

    def get_track_draft(self,draft_id,revision=None,*,review_only=False):
        with self.r.db() as db:
            db.execute('BEGIN')
            row=db.execute('SELECT current_revision FROM editorial_track_drafts WHERE id=?',(draft_id,)).fetchone()
            if not row:raise ValueError('Draft unavailable')
            return self._read_track_revision(db,draft_id,revision or row[0],review_only=review_only)

    def list_track_drafts(self,key,limit=20,offset=0):
        if not 1<=limit<=50 or not 0<=offset<=1000000:raise ValueError('Invalid draft page')
        with self.r.db() as db:
            db.execute('BEGIN')
            rows=db.execute('SELECT id,current_revision FROM editorial_track_drafts WHERE relationship_id=? ORDER BY updated DESC,id LIMIT ? OFFSET ?',
                (key,limit+1,offset)).fetchall()
            drafts=[]
            for draft,rev in rows[:limit]:
                try:drafts.append(self._read_track_revision(db,draft,rev,review_only=True))
                except ValueError:continue
            return {'drafts':drafts,'next_offset':offset+limit if len(rows)>limit else None,'execution_authorized':False}


    def recall_editorial_library(self,limit=20,offset=0):
        """Current, validated drafts across projects. Never infer publication."""
        if not 1<=limit<=50 or not 0<=offset<=1000000:raise ValueError('Invalid production recall page')
        result=[]
        with self.r.db() as db:
            db.execute('BEGIN')
            rows=db.execute("""SELECT c.id,r.id,r.payload FROM compositions c JOIN composition_revisions r ON r.id=c.current_revision
                WHERE json_extract(r.payload,'$.content.relationship_evidence.kind')='contextual_editorial_review'
                ORDER BY r.rowid DESC LIMIT ? OFFSET ?""",(limit+1,offset)).fetchall()
            for composition_id,revision,raw in rows[:limit]:
                try:
                    content=json.loads(raw);snapshot=content['content']['relationship_evidence']
                    self.validate_contextual_origin(db,snapshot)
                    result.append({'composition_id':composition_id,'revision_id':revision,'title':content['name'],
                        'relationship_id':snapshot['contextual_relationship_id'],'profile':snapshot.get('profile'),
                        'plan_id':snapshot['contextual_plan_id'],'duration_us':content['content']['duration'],
                        'scene_count':len(content['content']['timeline']),'state':'saved_draft',
                        'publication_state':'not_established','render_authorized':False})
                except (ValueError,TypeError,KeyError):continue
        return {'productions':result,'next_offset':offset+limit if len(rows)>limit else None,
                'publication_history_verified':False,'scope':'current validated contextual drafts'}

    def recall_contextual_productions(self,key,limit=20):
        """Recall existing current composition revisions, not publication history."""
        if not re.fullmatch(r'[a-f0-9]{64}',key) or not 1<=limit<=50:
            raise ValueError('Invalid production recall filter')
        result=[]
        with self.r.db() as db:
            db.execute('BEGIN')
            rows=db.execute("""SELECT c.id,r.id,r.payload FROM compositions c JOIN composition_revisions r ON r.id=c.current_revision
                WHERE json_extract(r.payload,'$.content.relationship_evidence.contextual_relationship_id')=?
                ORDER BY r.rowid DESC LIMIT ?""",(key,limit+1)).fetchall()
            for composition_id,revision,raw in rows[:limit]:
                content=json.loads(raw);snapshot=content['content']['relationship_evidence']
                try:self.validate_contextual_origin(db,snapshot)
                except ValueError:continue
                result.append({'composition_id':composition_id,'revision_id':revision,'title':content['name'],
                    'profile':snapshot.get('profile'),'plan_id':snapshot['contextual_plan_id'],
                    'duration_us':content['content']['duration'],'scene_count':len(content['content']['timeline']),
                    'state':'saved_draft','publication_state':'not_established','render_authorized':False})
        return {'productions':result,'truncated':len(rows)>limit,'scope':'current validated project composition revisions',
                'publication_history_verified':False}

    def contextual_draft(self,key,plan_id,profile=None):
        plan=self.contextual_proposal(key,profile)
        if plan['plan_id']!=plan_id or not plan['draft_available']:
            raise ValueError('Proposal changed or lacks two supported sources; review again')
        try:from .native_agents import VirtualClip
        except ImportError:from native_agents import VirtualClip
        selections=[]
        for index,scene in enumerate(plan['scenes']):
            clip=self.r.native.clip(VirtualClip(asset_id=scene['asset_id'],revision=scene['revision'],
                start=scene['start_us']/1000000,end=scene['end_us']/1000000,
                name='Project scene '+plan_id[:20]+' '+str(index+1)))
            selections.append({'asset_id':scene['asset_id'],'revision':scene['revision'],'selection_id':clip['clip_id']})
        snapshot={'kind':'contextual_editorial_review','contextual_relationship_id':key,'contextual_plan_id':plan_id,
            'sources':selections,'sequence_basis':plan['sequence_basis'],'scenes':plan['scenes']}
        if profile is not None:snapshot.update(profile=profile,profile_digest=plan['profile_digest'])
        return self.compose(Composition(name=plan['title'],selection_ids=[s['selection_id'] for s in selections],
            relationship_id=key),discovery_evidence=snapshot)

    @staticmethod
    def validate_contextual_origin(db,snapshot,*,current=False):
        if not snapshot or snapshot.get('kind')!='contextual_editorial_review':return
        plan=Production._contextual_plan(db,snapshot['contextual_relationship_id'],snapshot.get('profile'),current=current)
        if plan['plan_id']!=snapshot['contextual_plan_id'] or plan['scenes']!=snapshot['scenes']:
            raise ValueError('Contextual composition evidence changed; review the source group')

    def compose_discovery(self,plan):
        return self.compose(Composition(name=plan["name"],selection_ids=[x["selection_id"] for x in plan["sources"]],relationship_id=plan["relationship_id"]),discovery_evidence=plan["relationship_evidence"])

    def compose(self,body,discovery_evidence=None):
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
                if discovery_evidence is not None:
                    snapshot=discovery_evidence
                elif row:snapshot=json.loads(row[0])
                else:raise ValueError('Relationship changed; refresh the suggestion')
                if {s['selection_id'] for s in snapshot['sources']}!=set(body.selection_ids):raise ValueError('Relationship selections do not match composition')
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
            self.validate_contextual_origin(db,snapshot,current=not bool(body.composition_id))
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
        payload=json.loads(row[2])
        if (type(payload) is not dict or any(key in payload for key in
                ('composition_id','revision_id','parent_revision','render_authorized','media_written'))):
            raise ValueError('Malformed composition revision payload')
        assets={x['source']['asset_id']:self.r.get(x['source']['asset_id']) for x in payload['content']['timeline']};stale=any(assets[x['source']['asset_id']]['revision']!=x['source']['revision'] for x in payload['content']['timeline'])
        return {'composition_id':row[0],'revision_id':revision,'parent_revision':row[1],**payload,'source_names':{key:a['filename'] for key,a in assets.items()},'source_stale':stale,'render_authorized':False,'media_written':False,'playback':'source-by-source review only; not continuous composition playback'}

    def playback_manifest(self,revision):
        with self.r.db() as db:
            db.execute('BEGIN')
            report,_=self._playback_snapshot(db,revision,time.time())
            return report

    def _playback_snapshot(self,db,revision,now):
        preflight=self._render_plan(db,revision)
        current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(preflight['plan']['composition_id'],)).fetchone()
        if not current or current[0]!=revision:raise ValueError('Composition changed; review its current revision')
        references={}
        for item in preflight['plan']['segments']:
            asset=item['source']['asset_id']
            if asset in references:continue
            rows=db.execute("SELECT n.agent_id,a.last_seen,n.payload,n.local_id FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0",(asset,)).fetchall()
            references[asset]=[{'agent_id':row[0],'last_seen':row[1],'local_identifier':row[3],**{k:v for k,v in json.loads(row[2]).items() if k in ('revision','duration','media_type')}} for row in rows]
        return build_playback_manifest(preflight,references,now),references

    def render_plan(self,revision):
        # One SQLite read snapshot. No source access, jobs, or database writes.
        with self.r.db() as db:
            db.execute('BEGIN')
            return self._render_plan(db,revision)

    def _render_plan(self,db,revision):
        row=db.execute('SELECT composition_id,payload FROM composition_revisions WHERE id=?',(revision,)).fetchone()
        if not row:raise ValueError('Composition unavailable')
        payload=json.loads(row[1])
        if (type(payload) is not dict or any(key in payload for key in
                ('composition_id','revision_id','parent_revision','render_authorized','media_written'))):
            raise ValueError('Malformed composition revision payload')
        composition={**payload,'composition_id':row[0],'revision_id':revision}
        content=composition['content']
        self.validate_contextual_origin(db,content.get('relationship_evidence'))
        Output.model_validate(content['output'])
        validate_captions([Caption.model_validate(cue) for cue in content.get('captions',[])],content['duration'])
        recipes={};selections={};sources={}
        for item in content['timeline']:
            asset=item['source']['asset_id']
            if asset not in sources:
                source=db.execute('SELECT source,revision FROM media_assets WHERE id=?',(asset,)).fetchone()
                if not source:raise ValueError('Composition source unavailable')
                refs=db.execute("SELECT n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0",(asset,)).fetchall()
                sources[asset]={'provider':source[0],'revision':source[1],'references':[metadata for ref in refs if (metadata:=current_native_reference(ref[0])) is not None]}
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
            denied={'render_authorized':False,'media_written':False,'publishing_allowed':False}
            try:result=json.loads(row[0])
            except (TypeError,ValueError):return {'state':'source_or_plan_changed',**denied}
            if not isinstance(result,dict) or not isinstance(result.get('spec'),dict):
                return {'state':'source_or_plan_changed',**denied}
            if row[1]:
                return {**result,'state':'cancelled',**denied}
            current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(result['spec'].get('composition_id'),)).fetchone()
            if not current or current[0]!=revision:
                return {**result,'state':'superseded',**denied}
            try:
                preflight=self._render_plan(db,revision)
                spec=result['spec']
                checked=build_render_request(preflight,spec['plan_id'],spec['profile'],spec['caption_delivery'],result['preparation_confirmed'])
                if (preflight['plan_id']!=spec['plan_id'] or
                        json.dumps(checked,sort_keys=True,separators=(',', ':'),allow_nan=False) !=
                        json.dumps(result,sort_keys=True,separators=(',', ':'),allow_nan=False)):
                    raise ValueError('Preparation request differs from the current source and plan')
            except (KeyError,TypeError,ValueError,OverflowError) as error:
                return {'state':'source_or_plan_changed','detail':str(error),**denied}
            return result

    def media_preflight(self,revision,return_request=False):
        # No original reads, native jobs, or admission side effects.
        with self.r.db() as db:
            db.execute('BEGIN')
            row=db.execute('SELECT payload,cancelled FROM render_requests WHERE revision_id=?',(revision,)).fetchone()
            if not row or row[1]:raise ValueError('Active preparation request required')
            request=json.loads(row[0])
            if (not isinstance(request,dict) or request.get('state')!='awaiting_media_preflight' or
                    request.get('preparation_confirmed') is not True or
                    not isinstance(request.get('spec'),dict) or
                    not all(key in request['spec'] for key in ('plan_id','profile','caption_delivery'))):
                raise ValueError('Malformed or inactive preparation request')
            plan=self._render_plan(db,revision)
            current=db.execute('SELECT current_revision FROM compositions WHERE id=?',(plan['plan']['composition_id'],)).fetchone()
            if not current or current[0]!=revision:raise ValueError('Composition changed; review its current revision')
            spec=request['spec']
            checked=build_render_request(plan,spec['plan_id'],spec['profile'],spec['caption_delivery'],request['preparation_confirmed'])
            if (json.dumps(checked,sort_keys=True,separators=(',', ':'),allow_nan=False) !=
                    json.dumps(request,sort_keys=True,separators=(',', ':'),allow_nan=False)):
                raise ValueError('Preparation request no longer matches the saved specification')
            sources={}
            for item in plan['plan']['segments']:
                asset=item['source']['asset_id']
                if asset in sources:continue
                refs=db.execute("SELECT n.agent_id,a.last_seen,n.payload FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0",(asset,)).fetchall()
                representations=db.execute("SELECT payload FROM media_representations WHERE asset_id=? AND kind='fast'",(asset,)).fetchall()
                reference_reports=[]
                for agent,last_seen,raw in refs:
                    metadata=current_native_reference(raw)
                    if (metadata is None or type(agent) is not str or not agent or
                            type(last_seen) not in (int,float) or not 0<=last_seen<1000000000000):
                        continue
                    reference_reports.append({'agent_id':agent,'last_seen':last_seen,
                                              **{key:value for key,value in metadata.items()
                                                 if key in ('revision','duration','media_type')}})
                representation_reports=[]
                for (raw,) in representations:
                    metadata=safe_json_object(raw)
                    if metadata is not None and type(metadata.get('evidence',{})) is dict:
                        representation_reports.append(metadata)
                sources[asset]={'references':reference_reports,'representations':representation_reports}
            now=time.time()
            inspections=self.capabilities.latest_for_plan(db,revision,request['request_id'],plan,now)
        try:bridge_free=shutil.disk_usage(self.r.inventory.path.parent).free
        except OSError:bridge_free=None
        governor=self.r.native.retrieval.governor.status()
        report=assess_execution(request,plan,sources,governor,now,bridge_free,inspections)
        return (report,request) if return_request else report

    def render_admission(self,revision):
        # Same SQLite read snapshot for current request and derived source evidence.
        # No follow-on request read that could mix two different revisions.
        preflight,request=self.media_preflight(revision,return_request=True)
        return assess_admission(preflight,request)

    def cancel_render_request(self,revision,request_id):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT request_id,payload FROM render_requests WHERE revision_id=?',(revision,)).fetchone()
            if not row or row[0]!=request_id:raise ValueError('Render request changed; reload before cancelling')
            db.execute('UPDATE render_requests SET cancelled=1,updated=? WHERE revision_id=? AND cancelled=0',(time.time(),revision))
            db.execute("UPDATE capability_inspections SET state='cancelled',result=NULL WHERE revision=? AND request_id=? AND state IN ('queued','claimed','completed')",(revision,request_id))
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
    def executor():
        service=getattr(production,'rendering',None)
        if service is None:raise HTTPException(403,'Render executor requires a separately commissioned source resolver and execution grant')
        return service

    def speech():
        service=getattr(production,'transcription',None)
        if service is None:raise HTTPException(403,'Local speech requires the on-device adapter and a separate audio-analysis grant')
        return service

    def recognized_records(asset_id=None):
        try:from .transcription import speech_record_active
        except ImportError:from transcription import speech_record_active
        result=[]
        with production.r.db() as db:
            db.execute('BEGIN')
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcripts'").fetchone():return result
            sql="SELECT t.payload FROM transcripts t JOIN media_assets a ON a.id=t.asset_id AND a.revision=t.revision WHERE t.state='completed'"
            rows=db.execute(sql+(" AND t.asset_id=?" if asset_id else '')+' ORDER BY t.rowid DESC LIMIT 30',(asset_id,) if asset_id else ()).fetchall()
            for raw, in rows:
                item=json.loads(raw);segments=[]
                for index,segment in enumerate(item.get('segments',[])[:256]):
                    key=item['id']+':speech:'+str(index)
                    active=db.execute('SELECT r.payload,coalesce(c.active,1) FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.id=?',(key,)).fetchone()
                    if active and active[1] and speech_record_active(db,key,item['asset_id'],item['revision'],json.loads(active[0])):segments.append(segment)
                if segments:
                    text=' '.join(s['text'] for s in segments)
                    result.append({**item,'segments':segments,'text':text,'summary':text[:240]})
        return result

    @app.get('/api/media/narratives')
    def narratives(req:Request):
        require_auth(req)
        items=recognized_records()
        return {'narratives':[{'asset':production.r.get(item['asset_id']),'excerpt':item['summary'],'segments':item['segments'],'basis':'timestamped on-device speech recognition; operator review required','potential_uses':['standalone_narrative','captioned_composition'],'operator_verified':False} for item in items],'state':'available' if items else 'awaiting_authorized_speech'}

    @app.get('/api/media/assets/{asset_id}/transcript')
    def transcript(req:Request,asset_id:str):
        require_auth(req)
        items=recognized_records(asset_id)
        if items:return items[0]
        if getattr(production,'transcription',None) is None:return {'state':'not_available','asset_id':asset_id,'segments':[]}
        try:return speech().get(asset_id)
        except ValueError as error:raise HTTPException(404,str(error))

    @app.post('/api/media/assets/{asset_id}/transcript')
    def transcribe(req:Request,asset_id:str,body:dict):
        require_auth(req)
        try:return speech().start(asset_id,body.get('confirmed') is True)
        except PermissionError as error:raise HTTPException(403,str(error))
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/compositions/{revision}/transcript-captions')
    def transcript_captions(req:Request,revision:str):
        require_auth(req)
        try:return speech().composition_captions(revision)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/rendering')
    def rendering_status(req:Request):
        require_auth(req)
        return {'executor_available':getattr(production,'rendering',None) is not None,'execution_requires_separate_grant':True,'publishing_allowed':False}

    @app.get('/api/media/destination-delivery')
    def destination_delivery_status(req:Request):
        require_auth(req)
        service=getattr(production,'destination_deliveries',None)
        if service is None:
            return {'configured':False,'commissioned':False,
                    'publication_authorized':False,'resumable_upload':False,
                    'supported_staging':['configured_ftps_staging'],
                    'unsupported_destinations':['blackbox','youtube','facebook'],
                    'youtube':{'state':'not_connected','visibility':'private','upload_authorized':False,
                               'commissioning':'protected_vault_and_owner_connection_required'}}
        return {**service.adapter.capabilities(),'publication_authorized':False}

    @app.get('/api/media/destination-receipts')
    def destination_receipts(req:Request,limit:int=20):
        require_auth(req)
        try:return {'receipts':production.local_destination_receipts.list(limit)}
        except ValueError as error:raise HTTPException(422,str(error))

    @app.get('/api/media/destination-receipts/{key}')
    def destination_receipt(req:Request,key:str):
        require_auth(req)
        try:return production.local_destination_receipts.get(key)
        except ValueError:raise HTTPException(404,'Local receipt unavailable')

    @app.post('/api/media/compositions/{revision}/renders')
    def start_render(req:Request,revision:str,body:ExecuteCompositionRender):
        require_auth(req)
        try:return executor().submit(revision,body.plan_id,body.confirmed,mode=body.mode) if body.mode!='source_transfer' else executor().submit(revision,body.plan_id,body.confirmed)
        except PermissionError as error:raise HTTPException(403,str(error))
        except ValueError as error:raise HTTPException(409,str(error))

    @app.post('/api/media/compositions/{revision}/stream-review')
    async def stream_review(req:Request,revision:str,body:ExecuteStream):
        require_auth(req)
        import asyncio
        import threading
        from queue import Queue, Full, Empty
        from fastapi.responses import StreamingResponse
        try:from .render_executor import RenderCancelled
        except ImportError:from render_executor import RenderCancelled
        service=executor()
        if body.confirmed is not True:
            raise HTTPException(403,'Explicit review confirmation required')
        try:
            plan=production.render_plan(revision)
            if plan['plan_id']!=body.plan_id:
                raise ValueError('Saved render plan changed')
        except ValueError as error:raise HTTPException(409,str(error))
        queue=Queue(maxsize=1)
        stop=threading.Event()
        outcome={}
        drained=False
        def put(kind,value=None):
            while not stop.is_set():
                try:
                    queue.put((kind,value),timeout=.1)
                    return True
                except Full:pass
            return False
        def producer():
            try:
                def sink(chunk):
                    if not put('chunk',chunk):raise RenderCancelled()
                result=service.stream_saved(revision,body.plan_id,True,sink,
                                     maximum_bytes=body.maximum_bytes,cancel_event=stop,alignment_review=body.alignment_review)
                outcome['job_id']=result['job_id']
                put('end')
            except Exception as error:
                put('error',error)
        worker=threading.Thread(target=producer,daemon=True)
        worker.start()
        async def retire():
            # A send failure can bypass async-generator finalization. Own worker
            # lifetime at the response boundary as well as in the iterator.
            import anyio
            stop.set()
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(worker.join,4)
            if worker.is_alive():
                raise RuntimeError('Review stream cleanup exceeded bounded shutdown')
        class ReviewResponse(StreamingResponse):
            async def __call__(self,scope,receive,send):
                sent=False
                try:
                    await super().__call__(scope,receive,send)
                    sent=drained
                finally:
                    await retire()
                    if outcome.get('job_id'):
                        service.record_stream_transport(outcome['job_id'],'sent' if sent else 'interrupted')
        async def receive():
            while True:
                if await req.is_disconnected():
                    raise RenderCancelled()
                try:return queue.get_nowait()
                except Empty:await asyncio.sleep(.02)
        try:
            kind,value=await receive()
            if kind=='error':
                raise HTTPException(403 if isinstance(value,PermissionError) else 409,
                                    'Review stream could not start')
            if kind!='chunk':raise HTTPException(409,'Empty review stream')
        except BaseException:
            await retire()
            if outcome.get('job_id'):
                service.record_stream_transport(outcome['job_id'],'interrupted')
            raise
        async def iterator():
            nonlocal drained
            try:
                yield value
                while True:
                    kind,chunk=await receive()
                    if kind=='end':
                        drained=True
                        return
                    if kind=='error':raise RuntimeError('Review stream interrupted')
                    yield chunk
            finally:stop.set()
        return ReviewResponse(iterator(),media_type='video/mp4',
                                 headers={'Cache-Control':'private, no-store',
                                          'X-Composition-Delivery':'temporary-review-only',
                                          'X-Publishing-Allowed':'false'})

    @app.get('/api/media/editorial/track-drafts/{draft_id}/render-plan')
    def track_render_plan(req:Request,draft_id:str,revision:str):
        require_auth(req)
        try:
            try:from .multitrack_render import build_track_render_plan
            except ImportError:from multitrack_render import build_track_render_plan
            return build_track_render_plan(production.get_track_draft(draft_id,revision))
        except ValueError as error:raise HTTPException(409,str(error))

    @app.post('/api/media/editorial/track-drafts/{draft_id}/renders')
    def start_track_render(req:Request,draft_id:str,body:ExecuteTrackRender):
        require_auth(req)
        try:return executor().submit_tracks(draft_id,body.revision,body.plan_id,body.confirmed,mode=body.mode) if body.mode!='source_transfer' else executor().submit_tracks(draft_id,body.revision,body.plan_id,body.confirmed)
        except PermissionError as error:raise HTTPException(403,str(error))
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/compositions/{revision}/renders')
    def list_render_jobs(req:Request,revision:str,limit:int=20,offset:int=0):
        require_auth(req)
        if not re.fullmatch(r'[a-f0-9]{64}',revision) or not 1<=limit<=50 or not 0<=offset<=10000:
            raise HTTPException(422,'Exact revision and bounded page required')
        service=getattr(production,'rendering',None)
        if service is None:return {'revision':revision,'jobs':[],'next_offset':None,'executor_available':False,'execution_authorized':False,'publishing_allowed':False}
        try:return service.list_jobs(revision,limit,offset)
        except ValueError as error:raise HTTPException(422,str(error))

    @app.get('/api/media/renders/{key}')
    def render_status(req:Request,key:str):
        require_auth(req)
        try:return executor().status(key)
        except ValueError as error:raise HTTPException(404,str(error))

    @app.post('/api/media/renders/{key}/splice-review')
    def splice_review(req:Request,key:str,body:SpliceReview):
        require_auth(req)
        try:return production.splice_review(key,body.cut_us,body.confirmed)
        except (ValueError,KeyError,TypeError) as error:raise HTTPException(409,str(error))

    @app.delete('/api/media/renders/{key}')
    def cancel_render(req:Request,key:str):
        require_auth(req)
        try:return executor().cancel(key)
        except ValueError as error:raise HTTPException(404,str(error))

    @app.post('/api/media/renders/{key}/release')
    def release_render(req:Request,key:str):
        """Discard temporary generated bytes; preserve the saved composition."""
        require_auth(req)
        try:return executor().release_temporary(key)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/renders/{key}/destination-review')
    def local_destination_review(req:Request,key:str,profile:str,stock_segment_index:int|None=None):
        """Read-only destination review of the exact validated local artifact."""
        require_auth(req)
        if profile not in EDITORIAL_PROFILES or not re.fullmatch(r'[a-f0-9]{32}',key):
            raise HTTPException(422,'Exact render and configured destination profile required')
        from contextlib import ExitStack
        try:
            service=executor()
            with ExitStack() as stack:
                stack.enter_context(service.artifact_lease(key,'video'))
                job=service.status(key)
                receipt=stack.enter_context(service.artifact_lease(key,'metadata'))
                if receipt.stat().st_size>4*1024**2:raise ValueError('Render receipt exceeds bounded review')
                manifest=json.loads(receipt.read_text(encoding='utf-8'))
                artifact=job['artifact'];lineage=manifest['lineage']
                if (manifest.get('artifact_verified') is not True or manifest.get('publishing_allowed') is not False
                    or manifest.get('asset_id')!=digest(lineage)
                    or lineage.get('artifact')!=artifact or lineage.get('composition_revision')!=job['revision']
                    or lineage.get('plan_id')!=job['plan_id'] or lineage.get('request_id')!=job['request_id']):
                    raise ValueError('Render receipt identity changed')
                config=EDITORIAL_PROFILES[profile]
                width,height=artifact['width'],artifact['height'];duration=artifact['duration_us']
                aspect=config['aspect_preference'];bounds=config['preferred_output_seconds']
                aspect_met={'any':True,'landscape':width>height,'vertical':height>width,
                            'vertical_or_square':height>=width}.get(aspect,False)
                checks={'aspect_preference_met':aspect_met,
                        'duration_preference_met':bounds[0]*1000000<=duration<=bounds[1]*1000000,
                        'independent_stock_interval':profile!='blackbox_stock'}
                stock_intervals=[]
                if profile=='blackbox_stock' and not lineage.get('tracks'):
                    for i,segment in enumerate(lineage['segments']):
                        source=segment['source'];interval=segment['source_interval']
                        stock_intervals.append({'index':i,'source':source,'source_interval':interval,
                            'timeline_start':segment['timeline_start'],'duration':segment['duration']})
                selected=None
                if stock_segment_index is not None:
                    if profile!='blackbox_stock' or not 0<=stock_segment_index<len(stock_intervals):
                        raise ValueError('Independent stock segment unavailable')
                    selected=stock_intervals[stock_segment_index]
                    checks['independent_stock_interval']=True
                    duration=selected['duration']
                    checks['duration_preference_met']=bounds[0]*1000000<=duration<=bounds[1]*1000000
                fidelity=lineage.get('multitrack_fidelity') or lineage.get('native_fidelity')
                if lineage.get('tracks'):
                    checks['sampled_track_fidelity_met']=bool(fidelity and fidelity.get('status')=='sampled_match'
                        and fidelity.get('artifact_sha256')==artifact['sha256'])
                captions=None
                if job.get('captions_url'):
                    path=stack.enter_context(service.artifact_lease(key,'captions'))
                    if path.stat().st_size>4*1024**2:raise ValueError('Caption sidecar exceeds bounded review')
                    raw=path.read_bytes();captions={'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}
                try:from .destination_rights import source_lineage
                except ImportError:from destination_rights import source_lineage
                sources=source_lineage(lineage)
                if selected:
                    sources=[s for s in sources if s['asset_id']==selected['source']['asset_id']
                             and s['revision']==selected['source']['revision']]
                    if len(sources)!=1:raise ValueError('Stock source identity unavailable')
                    captions=None  # Whole-composition captions do not describe an independent excerpt.
                binding={'schema_version':2,'job_id':key,'revision':job['revision'],'plan_id':job['plan_id'],
                         'request_id':job['request_id'],'artifact':artifact,'profile':profile,
                         'profile_digest':digest(config),'aspect_preference':aspect,'preferred_output_seconds':bounds,
                         'checks':checks,'captions':captions,'artifact_verified':True,
                         'source_lineage':sources,'requires_commercial_scope':config['requires_commercial_scope'],
                         'stock_intervals':stock_intervals,'selected_stock_interval':selected,
                         'stock_quality_basis':'rendered_excerpt_original_quality_unverified' if selected else None,
                         'local_review_ready':all(checks.values()),
                         'publication_authorized':False,'destination_delivery_verified':False}
                review={**binding,'review_id':digest(binding)}
                rights=production.destination_rights.current(review)
                return {**review,'rights_review':rights,'rights_cleared':rights['rights_cleared']}
        except (ValueError,KeyError,TypeError,OSError) as error:
            raise HTTPException(409,'Validated local artifact or destination receipt unavailable') from None

    @app.post('/api/media/renders/{key}/destination-rights')
    def destination_rights_record(req:Request,key:str,body:DestinationRightsReview):
        require_auth(req)
        review=local_destination_review(req,key,body.profile,body.stock_segment_index)
        if review['review_id']!=body.review_id:
            raise HTTPException(409,'Destination review changed')
        try:return production.destination_rights.record(review,[d.model_dump() for d in body.decisions],body.confirmed)
        except PermissionError as error:raise HTTPException(403,str(error))
        except ValueError as error:raise HTTPException(422,str(error))

    @app.delete('/api/media/renders/{key}/destination-rights')
    def destination_rights_revoke(req:Request,key:str,profile:str,review_id:str,confirmed:bool=False,stock_segment_index:int|None=None):
        require_auth(req)
        review=local_destination_review(req,key,profile,stock_segment_index)
        if review['review_id']!=review_id:raise HTTPException(409,'Destination review changed')
        try:return production.destination_rights.revoke(review,confirmed)
        except PermissionError as error:raise HTTPException(403,str(error))

    @app.post('/api/media/renders/{key}/destination-export')
    def destination_export(req:Request,key:str,body:DestinationExport):
        require_auth(req)
        if not body.confirmed:raise HTTPException(403,'Explicit local export confirmation required')
        review=local_destination_review(req,key,body.profile,body.stock_segment_index)
        if review['review_id']!=body.review_id:
            raise HTTPException(409,'Destination review changed')
        from fastapi.responses import FileResponse,Response
        from starlette.concurrency import run_in_threadpool
        from contextlib import ExitStack
        import asyncio,threading
        service=executor()
        class LocalExport(Response):
            async def __call__(self,scope,receive,send):
                stopped=threading.Event()
                receipt_id=None
                def check():
                    if stopped.is_set() or service._closing:raise ValueError('Export cancelled')
                async def disconnect():
                    while True:
                        if (await receive())['type']=='http.disconnect':
                            stopped.set()
                            return
                watcher=asyncio.create_task(disconnect())
                stack=ExitStack()
                try:
                    try:
                        validation={}
                        path,sha,w,h=await run_in_threadpool(stack.enter_context,
                            service.destination_export(key,review,check,validation))
                        receipt_id=await run_in_threadpool(production.local_destination_receipts.validated,
                            review,validation,'local_mp4')
                    except (ValueError,OSError,TimeoutError,KeyError):
                        if not stopped.is_set():await Response(status_code=409)(scope,receive,send)
                        return
                    headers={'Cache-Control':'private, no-store','X-Review-Id':body.review_id,
                        'X-Delivery-Receipt':receipt_id,'X-Video-SHA256':sha,'X-Video-Size':f'{w}x{h}',
                        'X-Duration-Preference':'met' if review['checks']['duration_preference_met'] else 'outside'}
                    response=FileResponse(path,media_type='video/mp4',headers=headers,
                        filename=f'{body.profile}-{sha[:12]}.mp4')
                    await response({**scope,'headers':[(k,v) for k,v in scope['headers'] if k!=b'range']},receive,send)
                    await run_in_threadpool(production.local_destination_receipts.event,receipt_id,'response_sent')
                finally:
                    try:
                        await run_in_threadpool(stack.close)
                        if receipt_id:await run_in_threadpool(production.local_destination_receipts.event,receipt_id,'temporary_released')
                    finally:
                        watcher.cancel()
                        await asyncio.gather(watcher,return_exceptions=True)
        return LocalExport()

    @app.post('/api/media/renders/{key}/destination-bundle')
    def destination_bundle(req:Request,key:str,body:DestinationExport):
        """Download a reviewed local package. This grants no publication rights."""
        require_auth(req)
        if not body.confirmed:raise HTTPException(403,'Explicit local export confirmation required')
        review=local_destination_review(req,key,body.profile,body.stock_segment_index)
        if review['review_id']!=body.review_id:raise HTTPException(409,'Destination review changed')
        from fastapi.responses import Response
        from starlette.concurrency import run_in_threadpool
        from contextlib import ExitStack
        import asyncio,threading
        try:from .render_executor import destination_bundle_bytes
        except ImportError:from render_executor import destination_bundle_bytes
        service=executor()
        class LocalBundle(Response):
            async def __call__(self,scope,receive,send):
                stopped=threading.Event()
                def check():
                    if stopped.is_set() or service._closing:raise ValueError('Export cancelled')
                async def disconnect():
                    while True:
                        if (await receive())['type']=='http.disconnect':
                            stopped.set()
                            return
                watcher=asyncio.create_task(disconnect())
                stack=ExitStack()
                iterator=None
                receipt_id=None
                try:
                    try:
                        validation={}
                        path,sha,w,h=await run_in_threadpool(stack.enter_context,
                            service.destination_export(key,review,check,validation))
                        captions=None
                        if review['captions'] is not None:
                            cap=await run_in_threadpool(stack.enter_context,service.artifact_lease(key,'captions'))
                            if cap.stat().st_size>4*1024**2:raise ValueError('Caption exceeds limit')
                            captions=await run_in_threadpool(cap.read_bytes)
                        receipt_id=await run_in_threadpool(production.local_destination_receipts.validated,
                            review,validation,'local_bundle')
                        iterator=destination_bundle_bytes(path,sha,w,h,review,captions,check,validation,receipt_id)
                        part=await run_in_threadpool(next,iterator,None)
                        check()
                    except (ValueError,OSError,TimeoutError,KeyError):
                        if not stopped.is_set():await Response(status_code=409)(scope,receive,send)
                        return
                    headers=[(b'content-type',b'application/zip'),(b'cache-control',b'private, no-store'),
                        (b'x-review-id',body.review_id.encode()),
                        (b'x-delivery-receipt',receipt_id.encode()),
                        (b'content-disposition',('attachment; filename="'+body.profile+'-'+body.review_id[:12]+'.zip"').encode())]
                    await send({'type':'http.response.start','status':200,'headers':headers})
                    while part is not None:
                        check()
                        await send({'type':'http.response.body','body':part,'more_body':True})
                        part=await run_in_threadpool(next,iterator,None)
                    await send({'type':'http.response.body','body':b'','more_body':False})
                    await run_in_threadpool(production.local_destination_receipts.event,receipt_id,'response_sent')
                finally:
                    stopped.set()
                    try:
                        if iterator is not None:await run_in_threadpool(iterator.close)
                    finally:
                        try:
                            await run_in_threadpool(stack.close)
                            if receipt_id:await run_in_threadpool(production.local_destination_receipts.event,receipt_id,'temporary_released')
                        finally:
                            watcher.cancel()
                            await asyncio.gather(watcher,return_exceptions=True)
        return LocalBundle()

    @app.get('/api/media/renders/{key}/files/{role}')
    def render_file(req:Request,key:str,role:str,download:bool=False):
        require_auth(req)
        from fastapi.responses import FileResponse
        from contextlib import ExitStack
        service=executor()
        class LeasedResponse(FileResponse):
            async def __call__(self, scope, receive, send):
                with ExitStack() as stack:
                    try:
                        from starlette.concurrency import run_in_threadpool
                        await run_in_threadpool(stack.enter_context,service.artifact_lease(key,role))
                    except (ValueError,FileNotFoundError) as error:
                        from starlette.responses import Response
                        await Response(status_code=409 if 'checksum' in str(error) else 404)(scope,receive,send)
                        return
                    await super().__call__(scope,receive,send)
        try:
            path=service.output(key,role)
            return LeasedResponse(path,media_type={'video':'video/mp4','captions':'text/vtt','metadata':'application/json'}[role],filename=path.name if download else None,headers={'Cache-Control':'private, no-store'})
        except (ValueError,FileNotFoundError,KeyError):raise HTTPException(404,'Deliverable unavailable')

    @app.get('/api/media/assets/{asset_id}/seed-discovery')
    def seed_discovery(req:Request,asset_id:str,revision:str,limit:int=6):
        require_auth(req)
        try:return production.seed_discovery(asset_id,revision,limit)
        except ValueError as error:raise HTTPException(422,str(error)) from None


    @app.post('/api/media/assets/{asset_id}/seed-discovery')
    def save_seed_discovery(req:Request,asset_id:str,body:SaveSeedDiscovery):
        require_auth(req)
        try:return production.save_seed_discovery(asset_id,body.revision,body.candidate_id,body.limit,confirmed=body.confirmed)
        except PermissionError as error:raise HTTPException(403,str(error))
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/relationships')
    def relationships(req:Request):
        require_auth(req)
        production.discover_related()
        return production.relationships()
    @app.get('/api/media/relationships/collections')
    def relationship_collections(req:Request,kind:str|None=None,limit:int=20,discovery_type:str|None=None):
        require_auth(req)
        try:return production.relationship_ledger.list(kind,limit,discovery_type=discovery_type)
        except ValueError as error:raise HTTPException(422,str(error)) from error

    @app.get('/api/media/editorial/library')
    def editorial_library(req:Request,limit:int=20,offset:int=0):
        require_auth(req)
        try:return production.editorial_library(limit,offset)
        except ValueError as error:raise HTTPException(422,str(error))

    @app.get('/api/media/editorial/productions')
    def editorial_productions(req:Request,limit:int=20,offset:int=0):
        require_auth(req)
        try:return production.recall_editorial_library(limit,offset)
        except ValueError as error:raise HTTPException(422,str(error))

    @app.get('/api/media/editorial/profiles')
    def editorial_profiles(req:Request):
        require_auth(req)
        return {'profiles':[{'id':key,**{k:config[k] for k in ('name','objective','version','preferred_output_seconds','requires_commercial_scope','aspect_preference','publication_authorized')}} for key,config in EDITORIAL_PROFILES.items()]}

    @app.get('/api/media/relationships/collections/{key}/proposal')
    def contextual_proposal(req:Request,key:str,profile:str|None=None,chapter_id:str|None=None):
        require_auth(req)
        try:return production.contextual_proposal(key,profile,chapter_id)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/relationships/collections/{key}/chapters')
    def contextual_chapters(req:Request,key:str,profile:str|None=None):
        require_auth(req)
        try:return production.contextual_chapters(key,profile)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/relationships/collections/{key}/expand')
    def expand_saved_group(req:Request,key:str,limit:int=50):
        require_auth(req)
        try:return production.expand_saved_group(key,limit)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.post('/api/media/relationships/collections/{key}/expand')
    def save_expanded_group(req:Request,key:str,expansion_id:str,limit:int=50):
        require_auth(req)
        if not re.fullmatch(r'[a-f0-9]{64}',expansion_id):raise HTTPException(422,'Exact expansion identity required')
        try:return production.expand_saved_group(key,limit,expansion_id)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.post('/api/media/relationships/collections/{key}/interest')
    def project_interest(req:Request,key:str):
        require_auth(req)
        try:return production.project_interest(key)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/relationships/collections/{key}/tracks')
    def contextual_tracks(req:Request,key:str,profile:str|None=None,chapter_id:str|None=None,expanded_broll:bool=False):
        require_auth(req)
        try:return production.contextual_tracks(key,profile,chapter_id,expanded_broll=expanded_broll)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.post('/api/media/relationships/collections/{key}/track-drafts')
    def save_track_draft(req:Request,key:str,body:TrackDraft):
        require_auth(req)
        try:return production.save_track_draft(key,body)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/relationships/collections/{key}/track-drafts')
    def list_track_drafts(req:Request,key:str,limit:int=20,offset:int=0):
        require_auth(req)
        try:return production.list_track_drafts(key,limit,offset)
        except ValueError as error:raise HTTPException(422,str(error))

    @app.get('/api/media/editorial/track-drafts/{draft_id}')
    def get_track_draft(req:Request,draft_id:str,revision:str|None=None):
        require_auth(req)
        try:return production.get_track_draft(draft_id,revision,review_only=True)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.get('/api/media/relationships/collections/{key}/productions')
    def contextual_productions(req:Request,key:str,limit:int=20):
        require_auth(req)
        try:return production.recall_contextual_productions(key,limit)
        except ValueError as error:raise HTTPException(422,str(error))

    @app.post('/api/media/relationships/collections/{key}/draft')
    def contextual_draft(req:Request,key:str,plan_id:str,profile:str|None=None):
        require_auth(req)
        try:return production.contextual_draft(key,plan_id,profile)
        except ValueError as error:raise HTTPException(409,str(error))

    @app.post('/api/media/relationships/capture-year')
    def reconcile_capture_year(req:Request,year:int):
        require_auth(req)
        try:return production.relationship_ledger.reconcile_capture_year(year)
        except ValueError as error:raise HTTPException(422,str(error)) from error

    @app.get('/api/media/discoveries/context')
    def discovery_context(req:Request,query:str,limit:int=20,visual:bool=False,discovery_type:str='collection',expand:bool=False):
        return build_context(req,query,limit,visual,False,discovery_type,expand)

    @app.post('/api/media/relationships/context')
    def persist_context(req:Request,query:str,limit:int=20,visual:bool=False,discovery_type:str='collection',expand:bool=False):
        return build_context(req,query,limit,visual,True,discovery_type,expand)

    def build_context(req,query,limit,visual,persist,discovery_type,expand):
        require_auth(req)
        if discovery_type not in ('collection','project','topic','story','tutorial'):raise HTTPException(422,'Invalid discovery type')
        if not query.strip() or len(query)>1000 or not 2<=limit<=50:raise HTTPException(422,'Invalid contextual discovery query')
        native=production.r.native
        channels={'text':native.search(query,limit=50,provider='apple_photos',media_type='video')}
        if visual:
            try:channels['visual']=native.perception.search(query,'operator',None,'video')
            except (ValueError,OSError):pass
        with production.r.db() as db:
            db.execute('BEGIN IMMEDIATE' if persist else 'BEGIN')
            try:
                result=(expand_contextual_candidates(db,channels,query,limit,discovery_type=discovery_type) if expand else
                    contextual_candidates(db,channels,limit,discovery_type=discovery_type,query=query))
            except ValueError as error:raise HTTPException(422,str(error))
            relationship_id=production.relationship_ledger.save_context(db,result,query) if persist else None
        return {**result,'title':query.strip()[:120],'title_basis':'query_label',
                'channels':list(channels),'query':query,'visual_requested':visual,'relationship_id':relationship_id}

    @app.get('/api/media/discoveries/capture-sessions')
    def discovery_capture_sessions(req:Request,start_ms:int,end_ms:int,limit:int=30,gap_minutes:int=30):
        require_auth(req)
        with production.r.db() as db:
            db.execute('BEGIN')
            try:
                return capture_sessions(db,start_ms,end_ms,limit=limit,gap_minutes=gap_minutes)
            except ValueError as error:raise HTTPException(422,str(error)) from error

    @app.get('/api/media/discoveries/event-reviews')
    def event_reviews(req:Request,start_ms:int,end_ms:int,limit:int=6):
        require_auth(req)
        if not 1<=limit<=10 or not 0<end_ms-start_ms<=3*86400000:
            raise HTTPException(422,'Choose a capture range of at most three days')
        try:
            from .discovery_plans import event_review_manifest,timeline_dependencies
            from .transcription import event_audio_evidence
        except ImportError:
            from discovery_plans import event_review_manifest,timeline_dependencies
            from transcription import event_audio_evidence
        with production.r.db() as db:
            db.execute('BEGIN')
            try:
                report=capture_sessions(db,start_ms,end_ms,limit=limit,_geo=True)
                policy=production.editorial._policy(db)
                events=[]
                geo_sets=[{s['asset_id'] for s in g['sources']} for g in report['geographic']['sessions']]
                for group in report['sessions']:
                    evidence={};observations={};network_required=0;deferred=0
                    now=time.time()
                    for source in group['sources']:
                        key=(source['asset_id'],source['revision'])
                        observed=production.editorial._evidence(db,*key,policy,event_review=True)
                        failure=db.execute("""SELECT max(next_attempt) FROM source_acquisition_failures f
                            JOIN media_agents g ON g.id=f.agent_id AND g.revoked=0
                            WHERE f.asset_id=? AND f.revision=? AND f.reason='source_network_required'""",key).fetchone()
                        if failure and failure[0] is not None:
                            network_required+=1
                            deferred+=int(failure[0]>now)
                        if observed:
                            ref,visibility,items=observed
                            observations[key]=items
                            usable=[o for o in items if o['end']>o['start']]
                            if usable:evidence[key]=max(usable,key=lambda o:(o['end']-o['start'],len(o['description']),o['id']))
                    ids={s['asset_id'] for s in group['sources']}
                    located=max((len(ids&g) for g in geo_sets),default=0)
                    audio=event_audio_evidence(db,group['sources'])
                    events.append({'event_id':group['session_id'],'kind':'event_candidate','start_ms':group['start_ms'],
                        'end_ms':group['end_ms'],'sources':group['sources'],'located_together_count':located,
                        'described_count':len(evidence),'basis':'Capture-time proximity; location corroboration when available. Event identity and continuity require review.',
                        'highlight_eligible_count':sum(bool((o:=evidence.get((s['asset_id'],s['revision']))) and min(s['duration_seconds'],o['end'])-max(0,o['start'])>=2) for s in group['sources']),
                        'network_required_count':network_required,'network_retry_deferred_count':deferred,
                        'short':event_review_manifest(group,evidence,mode='short'),
                        'highlights':event_review_manifest(group,evidence,mode='highlights'),
                        'archive':event_review_manifest(group,evidence,mode='archive'),
                        'timeline_intelligence':timeline_dependencies(db,group,observations,policy,now=now,audio_evidence=audio),
                        'audio':audio,
                        'event_verified':False,'publishing_allowed':False})
                return {'events':events,'session_count':report['session_count'],'truncated':report['truncated'],
                        'scope':report['scope'],'execution_authorized':False}
            except ValueError as error:raise HTTPException(422,str(error)) from error

    @app.post('/api/media/discoveries/event-reviews/{event_id}/interest')
    def event_interest(req:Request,event_id:str,start_ms:int,end_ms:int):
        """Bounded operator demand, not an acquisition or cloud permission."""
        require_auth(req)
        if not re.fullmatch(r'[a-f0-9]{64}',event_id) or not 0<end_ms-start_ms<=3*86400000:
            raise HTTPException(422,'Invalid event scope')
        with production.r.db() as db:
            db.execute('BEGIN')
            policy=production.editorial._policy(db)
            if not policy.get('enabled') or not policy.get('semantic_enrichment'):
                return {'priority_recorded':0,'reason':'enrichment_disabled'}
            report=capture_sessions(db,start_ms,end_ms,limit=10)
            group=next((g for g in report['sessions'] if g['session_id']==event_id),None)
            if not group:raise HTTPException(409,'Event membership changed; refresh events')
            now=time.time()
            candidates=[]
            for source in group['sources']:
                asset,rev=source['asset_id'],source['revision']
                observed=production.editorial._evidence(db,asset,rev,policy,event_review=True)
                described=bool(observed and any(min(source['duration_seconds'],o['end'])-max(0,o['start'])>=2 for o in observed[2]))
                if described:
                    if not policy.get('temporal_depth'):continue
                    try:from .temporal_depth import windows
                    except ImportError:from temporal_depth import windows
                    expected=2*len(windows(source['duration_seconds']))
                    completed=db.execute("SELECT count(*) FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='completed'",(asset,rev)).fetchone()[0]
                    if completed>=expected:continue
                if policy.get('asset_ids') and asset not in policy['asset_ids']:continue
                if db.execute("""SELECT 1 FROM indexing_progress WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM semantic_enrichment WHERE asset_id=? AND revision=? AND state='stopped'
                    UNION ALL SELECT 1 FROM temporal_depth_jobs WHERE asset_id=? AND revision=? AND state='stopped'""",
                    (asset,rev,asset,rev,asset,rev)).fetchone():continue
                row=db.execute("""SELECT n.agent_id,n.local_id,coalesce(d.updated,0),coalesce(d.expires,0)
                    FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                    LEFT JOIN intelligence_demand d ON d.owner=n.agent_id AND d.asset_id=n.asset_id AND d.revision=?
                    WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=?
                    ORDER BY g.last_seen DESC,n.agent_id LIMIT 1""",(rev,asset,rev)).fetchone()
                if row and row[3]<=now:candidates.append((row[2],source['capture_time_ms'],asset,rev,row[0],row[1]))
            candidates.sort()
            # Spread first demand across the event rather than only its opening.
            count=min(12,len(candidates))
            selected=[candidates[round(i*(len(candidates)-1)/max(1,count-1))] for i in range(count)]
        recorded=0
        for _,_,asset,rev,owner,local in selected:
            recorded+=int(production.r.native.record_interest(owner,local,rev,'select',event_id=event_id))
        return {'priority_recorded':recorded,'remaining_candidates':max(0,len(candidates)-recorded),
                'basis':'Existing bounded scheduler hints; no override of consent, stopped work, cooldowns or resource budgets'}

    @app.get('/api/media/discoveries')
    def discoveries(req:Request,limit:int|None=None,before:int|None=None):
        require_auth(req)
        try:
            if limit is None and before is None:return production.discoveries.list()
            return production.discoveries.page(12 if limit is None else limit,before)
        except ValueError as error:raise HTTPException(422,str(error)) from error
    @app.post('/api/media/discoveries/reconcile')
    def reconcile_discoveries(req:Request,limit:int|None=None):
        require_auth(req)
        if limit is not None and not 1<=limit<=20:raise HTTPException(422,'Invalid saved discovery page size')
        production.discover_related()
        inserted=production.discoveries.reconcile(force=True)
        return {'inserted':inserted,**(production.discoveries.list() if limit is None else production.discoveries.page(limit))}
    @app.post('/api/media/discoveries/{key}/draft')
    def draft_discovery(req:Request,key:str):
        require_auth(req)
        try:return production.discoveries.draft(key)
        except ValueError as error:raise HTTPException(409,str(error))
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
    @app.get('/api/media/compositions/{revision}/playback-manifest')
    def playback_manifest(req:Request,revision:str):
        require_auth(req)
        try:
            from fastapi.responses import JSONResponse
            return JSONResponse(production.playback_manifest(revision),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/compositions/{revision}/playback-sessions')
    def request_playback(req:Request,revision:str,body:PlaybackRequest):
        require_auth(req)
        from fastapi.responses import JSONResponse
        try:return JSONResponse(production.playback.create(revision,body.manifest_id,body.confirmed),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/compositions/{revision}/playback-sessions')
    def latest_playback(req:Request,revision:str):
        require_auth(req)
        from fastapi.responses import JSONResponse
        try:return JSONResponse(production.playback.status(revision),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/compositions/{revision}/playback-sessions/{key}')
    def playback_status(req:Request,revision:str,key:str):
        require_auth(req)
        from fastapi.responses import JSONResponse
        try:return JSONResponse(production.playback.status(revision,key),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.delete('/api/media/compositions/{revision}/playback-sessions/{key}')
    def cancel_playback(req:Request,revision:str,key:str):
        require_auth(req)
        from fastapi.responses import JSONResponse
        try:return JSONResponse(production.playback.status(revision,key,cancel=True),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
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
    @app.get('/api/media/compositions/{revision}/render-admission')
    def render_admission(req:Request,revision:str):
        require_auth(req)
        try:
            from fastapi.responses import JSONResponse
            return JSONResponse(production.render_admission(revision),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/editorial/track-drafts/{draft_id}/{revision}/capability-inspections')
    def request_track_inspection(req:Request,draft_id:str,revision:str,body:CapabilityRequest):
        require_auth(req)
        try:
            from fastapi.responses import JSONResponse
            return JSONResponse(production.capabilities.create_technical(draft_id,revision,body.request_id,body.asset_id,body.confirmed),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/compositions/{revision}/capability-inspections')
    def request_inspection(req:Request,revision:str,body:CapabilityRequest):
        require_auth(req)
        try:
            from fastapi.responses import JSONResponse
            return JSONResponse(production.capabilities.create(revision,body.request_id,body.asset_id,body.confirmed),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/compositions/{revision}/capability-inspections/{key}')
    def inspection_status(req:Request,revision:str,key:str):
        require_auth(req)
        try:
            from fastapi.responses import JSONResponse
            return JSONResponse(production.capabilities.status(revision,key),headers={'Cache-Control':'private, no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.delete('/api/media/compositions/{revision}/capability-inspections/{key}')
    def cancel_inspection(req:Request,revision:str,key:str):
        require_auth(req)
        try:return production.capabilities.status(revision,key,cancel=True)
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
    @app.get('/api/media/editorial-status')
    def editorial_status(req:Request):
        require_auth(req)
        return production.editorial.status()
    @app.get('/api/media/editorial-opportunities')
    def editorial_opportunities(req:Request,profile:str='personal_story',limit:int=20):
        require_auth(req)
        try:return production.editorial.list(profile,limit)
        except ValueError as error:raise HTTPException(400,str(error))
    @app.get('/api/media/private-review-queue')
    def private_review_queue(req:Request,profile:str='blackbox_stock',limit:int=12,offset:int=0):
        require_auth(req)
        try:return production.editorial.review_queue(profile,limit,offset)
        except ValueError as error:raise HTTPException(400,str(error))
    @app.get('/api/media/cuts/feed')
    def cut_feed(req:Request,profile:str='blackbox_stock',offset:int=0):
        require_auth(req)
        try:return production.cut_feed(profile,offset)
        except ValueError as error:raise HTTPException(400,str(error))
    @app.get('/api/media/cuts/shelf')
    def cut_shelf(req:Request,limit:int=30,offset:int=0,profile:str|None=None):
        require_auth(req)
        try:return production.cut_shelf(limit,offset,profile)
        except ValueError as error:raise HTTPException(400,str(error))
    @app.post('/api/media/cuts/keep')
    def keep_cut(req:Request,body:CutKeep):
        require_auth(req)
        try:return production.keep_cut(body.kind,body.key,body.expected_cut_id,body.profile)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/cuts/react')
    def react_to_cut(req:Request,body:CutReaction):
        require_auth(req)
        try:return production.react_to_cut(body)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/cuts/trim')
    def trim_keep(req:Request,body:CutTrim):
        require_auth(req)
        try:return production.trim_keep(body)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/cuts/{parent_cut_id}/alternatives')
    def cut_alternatives(req:Request,parent_cut_id:str,beat_index:int=0):
        require_auth(req)
        try:return production.cut_alternatives(parent_cut_id,beat_index)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/cuts/replace')
    def replace_cut(req:Request,body:CutReplace):
        require_auth(req)
        try:return production.replace_keep(body)
        except ValueError as error:raise HTTPException(409,str(error))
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
