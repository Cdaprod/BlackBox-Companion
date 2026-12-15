"""Private creator decisions, series and observed publications in canonical SQLite.

Editorial intent is distinct from publication evidence. No media is acquired,
publication performed, or source-use linkage inferred from titles/profiles.
"""
import hashlib
import json
import re
from datetime import datetime,timezone
from urllib.parse import urlparse
from urllib.request import Request as ProviderRequest,urlopen
from urllib.error import URLError
import xml.etree.ElementTree as ET
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def now():return datetime.now(timezone.utc).isoformat()

class SourceReference(BaseModel):
    model_config=ConfigDict(extra='forbid')
    kind:Literal['asset','project','composition','track_draft']
    id:str=Field(min_length=1,max_length=256)
    revision:str=Field(min_length=1,max_length=256)

class Decision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    source:SourceReference
    choice:Literal['accepted','rejected','deferred','reuse_allowed','reuse_avoid','used_in_publication']
    note:str=Field(default='',max_length=2000)
    publication_id:str|None=Field(default=None,pattern='^[a-f0-9]{64}$')
    expected_decision_id:str|None=Field(default=None,pattern='^[a-f0-9]{64}$')
    confirmed:bool=Field(strict=True)

class Series(BaseModel):
    model_config=ConfigDict(extra='forbid')
    title:str=Field(min_length=1,max_length=160)
    profile:str=Field(min_length=1,max_length=80)
    episodes:list[SourceReference]=Field(max_length=50)
    expected_revision:str|None=Field(default=None,pattern='^[a-f0-9]{64}$')
    confirmed:bool=Field(strict=True)

SCHEMA='''CREATE TABLE IF NOT EXISTS creator_decisions(id TEXT PRIMARY KEY,payload TEXT NOT NULL,recorded TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS creator_series(id TEXT PRIMARY KEY,current_revision TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS creator_series_revisions(id TEXT PRIMARY KEY,series_id TEXT NOT NULL,parent_id TEXT,payload TEXT NOT NULL,recorded TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS creator_publication_observations(id TEXT PRIMARY KEY,provider TEXT NOT NULL,provider_id TEXT NOT NULL,payload TEXT NOT NULL,observed TEXT NOT NULL,UNIQUE(provider,provider_id));
CREATE TABLE IF NOT EXISTS creator_publication_receipts(id TEXT PRIMARY KEY,payload TEXT NOT NULL,observed TEXT NOT NULL);'''

class CreatorMemory:
    def __init__(self,runtime):
        self.r=runtime
        with self.r.db() as db:db.executescript(SCHEMA)

    def _current(self,ref):
        p=self.r.native.production
        if ref.kind=='asset':
            current=self.r.get(ref.id)
            if current['revision']!=ref.revision:raise ValueError('Asset revision changed')
            if current.get('source')=='apple_photos':
                with self.r.db() as db:
                    if not db.execute('''SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0 WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=?''',(ref.id,ref.revision)).fetchone():raise ValueError('Source authorization unavailable')
        elif ref.kind=='project':
            current=p.contextual_proposal(ref.id)
            if current['plan_id']!=ref.revision:raise ValueError('Project plan revision changed')
        elif ref.kind=='composition':
            value=p.composition(ref.revision)
            if value.get('composition_id')!=ref.id:raise ValueError('Composition identity mismatch')
            if value.get('source_stale'):raise ValueError('Composition source changed')
        else:p.get_track_draft(ref.id,ref.revision)
        return True

    def _latest_decision(self,db,ref):
        row=db.execute("SELECT id,payload FROM creator_decisions WHERE json_extract(payload,'$.source.kind')=? AND json_extract(payload,'$.source.id')=? AND json_extract(payload,'$.source.revision')=? ORDER BY rowid DESC LIMIT 1",(ref.kind,ref.id,ref.revision)).fetchone()
        if not row:return None
        content=json.loads(row[1])
        if digest(content)!=row[0]:raise ValueError('Stored decision integrity check failed')
        return dict(decision_id=row[0],**content)

    def decide(self,body):
        if body.confirmed is not True:raise ValueError('Explicit editorial decision confirmation required')
        if (body.choice=='used_in_publication')!=bool(body.publication_id):raise ValueError('Publication linkage required only for recorded prior usage')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._current(body.source)
            if body.publication_id and not db.execute('SELECT 1 FROM creator_publication_observations WHERE id=?',(body.publication_id,)).fetchone():raise ValueError('Observed publication unavailable')
            content=body.model_dump(exclude={'confirmed','expected_decision_id'})
            if body.publication_id:content['usage_link_verification']='operator_recorded_assertion_not_provider_lineage'
            ref=body.source
            previous=self._latest_decision(db,ref)
            if previous and {k:v for k,v in previous.items() if k not in ('parent_decision_id','decision_id')}==content:
                return {**previous,'publication_authorized':False}
            parent=previous['decision_id'] if previous else None
            if body.expected_decision_id!=parent:raise ValueError('Decision changed; reload current decision before editing')
            content['parent_decision_id']=parent;key=digest(content)
            db.execute('INSERT OR IGNORE INTO creator_decisions VALUES(?,?,?)',(key,json.dumps(content,sort_keys=True),now()))
        return {'decision_id':key,**content,'publication_authorized':False}

    def save_series(self,body,profiles):
        if body.confirmed is not True:raise ValueError('Explicit series confirmation required')
        if body.profile not in profiles or not body.title.strip():raise ValueError('Unknown creator profile or empty title')
        episodes=[ref.model_dump() for ref in body.episodes]
        if len({digest(ref) for ref in episodes})!=len(episodes):raise ValueError('Duplicate series episode')
        content={'title':body.title.strip(),'profile':body.profile,'episodes':episodes,'state':'proposed_series','publication_verified':False}
        key=digest({'title':content['title'].casefold(),'profile':body.profile})
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for ref in body.episodes:self._current(ref)
            old=db.execute('SELECT current_revision FROM creator_series WHERE id=?',(key,)).fetchone()
            parent=old[0] if old else None
            if parent:
                previous=json.loads(db.execute('SELECT payload FROM creator_series_revisions WHERE id=?',(parent,)).fetchone()[0])
                if previous==content:return {'series_id':key,'revision_id':parent,**content}
            if body.expected_revision!=parent:raise ValueError('Series changed; reload revision before editing')
            revision=digest({'series_id':key,'parent_id':parent,'content':content})
            db.execute('INSERT INTO creator_series_revisions VALUES(?,?,?,?,?)',(revision,key,parent,json.dumps(content,sort_keys=True),now()))
            db.execute('INSERT OR REPLACE INTO creator_series VALUES(?,?)',(key,revision))
        return {'series_id':key,'revision_id':revision,**content}

    def observe_publications(self,receipt,confirmed):
        """Accept only the internal public-provider collector's bounded receipt."""
        if confirmed is not True:raise ValueError('Explicit history import confirmation required')
        provider=receipt.get('provider')
        if provider=='facebook':validate_facebook_receipt(receipt)
        else:validate_youtube_receipt(receipt)
        receipt_id=digest(receipt)
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            previous=db.execute("SELECT payload FROM creator_publication_receipts WHERE json_extract(payload,'$.provider')=? ORDER BY rowid DESC LIMIT 1",(provider,)).fetchone()
            if previous and json.loads(previous[0])['channel_id']!=receipt['channel_id']:raise ValueError('Account channel identity changed; existing history retained')
            for item in receipt['publications']:
                key=digest({'provider':provider,'provider_id':item['provider_id']})
                value={**item,'provider':provider,'account_url':receipt['account_url'],'channel_id':receipt['channel_id'],'verification':'anonymous_public_browser_observation' if provider=='facebook' else 'official_public_feed_observation','receipt_id':receipt_id,'source_lineage':[],'source_lineage_verified':False}
                db.execute('INSERT INTO creator_publication_observations VALUES(?,?,?,?,?) ON CONFLICT(provider,provider_id) DO UPDATE SET payload=excluded.payload,observed=excluded.observed WHERE excluded.observed>=creator_publication_observations.observed',(key,provider,item['provider_id'],json.dumps(value,sort_keys=True),receipt['observed_at']))
            db.execute('INSERT OR IGNORE INTO creator_publication_receipts VALUES(?,?,?)',(receipt_id,json.dumps(receipt,sort_keys=True),receipt['observed_at']))
        return {'receipt_id':receipt_id,'observations':len(receipt['publications']),'coverage':receipt['coverage'],'publication_authorized':False}

    def recall(self,limit=20):
        if type(limit) is not int or not 1<=limit<=100:raise ValueError('Invalid memory limit')
        with self.r.db() as db:
            decisions=[dict(decision_id=key,**json.loads(raw)) for key,raw in db.execute('SELECT id,payload FROM creator_decisions ORDER BY rowid DESC LIMIT ?',(limit,))]
            series=[dict(series_id=key,revision_id=rev,**json.loads(raw)) for key,rev,raw in db.execute('SELECT s.id,s.current_revision,r.payload FROM creator_series s JOIN creator_series_revisions r ON r.id=s.current_revision ORDER BY s.rowid DESC LIMIT ?',(limit,))]
            counts=dict(db.execute('SELECT provider,count(*) FROM creator_publication_observations GROUP BY provider').fetchall())
            publications=[dict(observation_id=key,**json.loads(raw),observed_at=stamp) for key,raw,stamp in db.execute('SELECT id,payload,observed FROM creator_publication_observations ORDER BY observed DESC,id LIMIT ?',(limit,))]
        decisions=[item for item in decisions if digest({k:v for k,v in item.items() if k!='decision_id'})==item['decision_id']]
        for item in decisions:
            try:self._current(SourceReference(**item['source']));item['source_state']='current'
            except (ValueError,KeyError):
                item['source_state']='stale_or_unavailable'
                item['source']=None;item['note']=None
        for item in series:
            item['episode_states']=[]
            current_episodes=[]
            for ref in item['episodes']:
                try:self._current(SourceReference(**ref));state='current'
                except (ValueError,KeyError):state='stale_or_unavailable'
                item['episode_states'].append(state)
                current_episodes.append(ref if state=='current' else None)
            item['episodes']=current_episodes
        return {'decisions':decisions,'series':series,'publication_observations':publications,'publication_counts':counts,'publication_authorized':False,'network_accessed':False}

    def publication_context(self,observation_id):
        if not re.fullmatch(r'[a-f0-9]{64}',observation_id):raise ValueError('Invalid publication identity')
        with self.r.db() as db:
            row=db.execute('SELECT payload FROM creator_publication_observations WHERE id=?',(observation_id,)).fetchone()
            if not row:raise ValueError('Observed publication unavailable')
            item=json.loads(row[0]);linked=item.get('linked_youtube_ids',[])
            related=[]
            for key in linked:
                match=db.execute("SELECT id FROM creator_publication_observations WHERE provider='youtube' AND provider_id=?",(key,)).fetchone()
                if match:related.append(match[0])
            # Only the newest decision for an exact source revision can establish an operator usage assertion.
            recorded=db.execute("""SELECT d.id,d.payload FROM creator_decisions d
                WHERE json_extract(d.payload,'$.publication_id')=?
                AND json_extract(d.payload,'$.choice')='used_in_publication'
                AND NOT EXISTS (SELECT 1 FROM creator_decisions newer WHERE newer.rowid>d.rowid
                    AND json_extract(newer.payload,'$.source.kind')=json_extract(d.payload,'$.source.kind')
                    AND json_extract(newer.payload,'$.source.id')=json_extract(d.payload,'$.source.id')
                    AND json_extract(newer.payload,'$.source.revision')=json_extract(d.payload,'$.source.revision'))
                ORDER BY d.rowid DESC LIMIT 51""",(observation_id,)).fetchall()
        usage_links=[]
        for decision_id,raw in recorded[:50]:
            try:
                decision=json.loads(raw)
                if digest(decision)!=decision_id or decision.get('usage_link_verification')!='operator_recorded_assertion_not_provider_lineage':
                    continue
                source=SourceReference(**decision['source'])
                self._current(source)
            except (ValueError,KeyError,TypeError):
                continue
            usage_links.append({'decision_id':decision_id,'source':source.model_dump(),
                'usage_link_verification':'operator_recorded_assertion_not_provider_lineage'})
        # Sharing someone else's link does not establish authorship or source use.
        query=item.get('caption') if item.get('kind')=='native_reel' else None
        stops={'the','and','with','from','this','that','these','those','there','here','have','were','will','just','some','video','footage','scene','show','shows','showing','looks','like','very','really','your','they','them','then','than','into','could','would','about','what','when','where','until','best'}
        def terms(text):return {w for w in re.findall(r'[^\W_]+',text.casefold()) if len(w)>=4 and w not in stops}
        query_terms=terms(query or '')
        candidates=self.r.native.retrieval.search('',None,' '.join(sorted(query_terms))[:1000],limit=30,audience='operator') if len(query_terms)>=2 else {'matches':[]}
        matches=[]
        for match in candidates.get('matches',[]):
            value=match.get('observation',{}).get('value')
            shared=query_terms&terms(value) if isinstance(value,str) else set()
            if len(shared)>=2:matches.append({**match,'shared_caption_terms':sorted(shared)})
        return {'observation_id':observation_id,'related_publication_ids':related,
            'operator_usage_links':usage_links,'operator_usage_links_truncated':len(recorded)>50,
            'source_candidates':matches[:10],'candidate_basis':'at_least_two_current_caption_terms' if query else 'no_original_media_caption',
            'source_lineage_verified':False,'ownership_verified':False,'network_accessed':False}

    def review_brief(self,profile,limit=3):
        """Bounded orchestration of existing plans and memory, without acquisition or writes."""
        if type(limit) is not int or not 1<=limit<=3:raise ValueError('Review at most three projects')
        try:from .production import EDITORIAL_PROFILES
        except ImportError:from production import EDITORIAL_PROFILES
        if profile not in EDITORIAL_PROFILES:raise ValueError('Unknown creator profile')
        p=self.r.native.production
        memory=self.recall(100)
        latest={}
        def decision_for(kind,key,revision):
            # Recall is a bounded display history, never the decision policy.
            identity=(kind,key,revision)
            if identity not in latest:
                ref=SourceReference(kind=kind,id=key,revision=revision)
                with self.r.db() as db:decision=self._latest_decision(db,ref)
                if decision:self._current(ref)
                latest[identity]=decision
            return latest[identity]
        projects=[]
        for item in p.editorial_library(limit)['projects']:
            key=item['relationship_id']
            try:
                proposal=p.contextual_proposal(key)
                decision=decision_for('project',key,proposal['plan_id'])
                if decision and decision['choice']=='rejected':continue
                report=p.contextual_chapters(key,profile)
                chapters=[]
                for chapter in report['chapters'][:3]:
                    scenes=chapter['plan']['scenes']
                    avoided=[s['evidence_id'] for s in scenes if (d:=decision_for('asset',s['asset_id'],s['revision'])) and d['choice'] in ('rejected','reuse_avoid')]
                    if avoided:
                        chapters.append({'chapter_id':chapter['chapter_id'],'state':'requires_reselection','avoided_evidence_ids':avoided})
                        continue
                    stock=report['output_kind']=='independent_stock_candidates'
                    tracks=None if stock else p.contextual_tracks(key,profile,chapter['chapter_id'])
                    if tracks and tracks['speech_available']:
                        expanded=p.contextual_tracks(key,profile,chapter['chapter_id'],expanded_broll=True)
                        if expanded['tracks']['broll_candidates']:
                            tracks=expanded
                        avoided=[s['evidence_id'] for s in tracks['tracks']['broll_candidates']
                                 if (d:=decision_for('asset',s['asset_id'],s['revision']))
                                 and d['choice'] in ('rejected','reuse_avoid')]
                        if avoided:
                            chapters.append({'chapter_id':chapter['chapter_id'],'state':'requires_reselection','avoided_evidence_ids':avoided})
                            continue
                    chapters.append({'chapter_id':chapter['chapter_id'],'plan':chapter['plan'],'tracks':tracks,
                        'state':'independent_stock_review' if stock else 'speech_backed_review' if tracks['speech_available'] else 'awaiting_speech_for_dialogue_edit',
                        'blockers':['Rights and technical quality require source review'] if stock else ['Narrative meaning and A/V continuity require review']+([] if tracks['speech_available'] else ['Authorized recognized speech is missing'])})
                projects.append({'relationship_id':key,'title':item['title'],'chapter_plan_id':report['chapter_plan_id'],
                    'chapters':chapters,'unreviewed_chapters':max(0,report['chapter_count']-3),'unplanned_sources':report['unplanned_sources'],
                    'excluded_scope_sources':report.get('excluded_scope_sources',0),
                    'state':'review_available' if chapters else 'awaiting_destination_scope' if report.get('excluded_scope_sources') else 'awaiting_timed_evidence',
                    'blockers':[] if chapters else ['Current destination requires commercial-candidate source scope; private personal-story review remains available without changing permissions'] if report.get('excluded_scope_sources') else ['No complete source intervals fit this destination']})
            except (ValueError,KeyError):
                projects.append({'relationship_id':key,'state':'source_changed','blockers':['Reload current project evidence']})
        content={'kind':'creator_editorial_review_brief','profile':profile,'projects':projects,
            'publication_counts':memory['publication_counts'],'decision_count':len(memory['decisions']),
            'series_count':len(memory['series']),'bounds':{'projects':limit,'chapters_per_project':3},
            'basis':'Current canonical destination plans, independent tracks and source-bound creator decisions',
            'narrative_verified':False,'execution_authorized':False,'publishing_allowed':False,'media_acquired':False}
        return {'brief_id':digest(content),**content}


def _official_bytes(url,opener=urlopen):
    request=ProviderRequest(url,headers={'User-Agent':'BlackBoxCompanion-public-history/1.0'})
    with opener(request,timeout=20) as response:
        final=urlparse(response.url)
        if final.scheme!='https' or final.hostname not in ('www.youtube.com','youtube.com'):raise ValueError('Unexpected official provider redirect')
        data=response.read(4000001)
        if len(data)>4000000:raise ValueError('Public history response exceeds limit')
        return data


def collect_youtube_history(account_url,opener=urlopen):
    if account_url!='https://www.youtube.com/@Cdaprod':raise ValueError('Only configured public creator account is supported')
    data=_official_bytes(account_url+'/videos',opener).decode('utf-8')
    marker=re.search(r'(?:var )?ytInitialData\s*=\s*',data)
    if not marker:raise ValueError('Official channel metadata unavailable')
    metadata=json.JSONDecoder().raw_decode(data[marker.end():])[0].get('metadata',{}).get('channelMetadataRenderer',{})
    channel=metadata.get('externalId','');vanity=urlparse(metadata.get('vanityChannelUrl',''))
    if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',channel) or vanity.hostname not in ('www.youtube.com','youtube.com') or vanity.path.casefold()!='/@cdaprod':raise ValueError('Official channel account identity mismatch')
    url='https://www.youtube.com/feeds/videos.xml?channel_id='+channel
    root=ET.fromstring(_official_bytes(url,opener));ns={'a':'http://www.w3.org/2005/Atom','yt':'http://www.youtube.com/xml/schemas/2015'}
    publications=[]
    for entry in root.findall('a:entry',ns)[:15]:
        if entry.findtext('yt:channelId',namespaces=ns)!=channel:raise ValueError('Feed entry belongs to another account')
        video=entry.findtext('yt:videoId',namespaces=ns)
        publications.append({'provider_id':video,'url':'https://www.youtube.com/watch?v='+str(video),'title':entry.findtext('a:title',namespaces=ns),'published_at':entry.findtext('a:published',namespaces=ns)})
    receipt={'provider':'youtube','account_url':account_url,'channel_id':channel,'evidence_url':url,'observed_at':now(),'coverage':'recent_feed_only','publications':publications}
    validate_youtube_receipt(receipt);return receipt


def validate_youtube_receipt(receipt):
    if receipt.get('provider')!='youtube' or receipt.get('account_url')!='https://www.youtube.com/@Cdaprod' or receipt.get('coverage')!='recent_feed_only':raise ValueError('Unsupported provider evidence')
    channel=receipt.get('channel_id','')
    if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',channel) or receipt.get('evidence_url')!='https://www.youtube.com/feeds/videos.xml?channel_id='+channel:raise ValueError('Invalid provider evidence identity')
    observed=datetime.fromisoformat(receipt['observed_at'])
    if observed.tzinfo is None or observed>datetime.now(timezone.utc):raise ValueError('Invalid observation time')
    items=receipt.get('publications')
    if type(items) is not list or len(items)>15 or len({i.get('provider_id') for i in items})!=len(items):raise ValueError('Invalid publication page')
    for item in items:
        key=item.get('provider_id','');title=item.get('title');stamp=datetime.fromisoformat(item['published_at'])
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}',key) or item.get('url')!='https://www.youtube.com/watch?v='+key or not isinstance(title,str) or not 1<=len(title)<=1000 or stamp.tzinfo is None or stamp>observed:raise ValueError('Invalid observed publication')


class ConfirmHistory(BaseModel):
    model_config=ConfigDict(extra='forbid')
    confirmed:bool=Field(strict=True)

class FacebookPublication(BaseModel):
    model_config=ConfigDict(extra='forbid')
    provider_id:str=Field(pattern=r'^(?:reel:[0-9]{8,25}|post:pfbid[A-Za-z0-9]{10,150})$')
    url:str=Field(max_length=256)
    kind:Literal['native_reel','post','link_share']
    audience:Literal['public']
    caption:str|None=Field(default=None,max_length=5000)
    title:str|None=Field(default=None,max_length=1000)
    published_at:None=None
    published_display:str|None=Field(default=None,max_length=160)
    timestamp_timezone:Literal['unknown']='unknown'
    duration_seconds:float|None=Field(default=None,gt=0,le=86400,allow_inf_nan=False)
    linked_youtube_ids:list[str]=Field(default_factory=list,max_length=10)

class FacebookHistory(BaseModel):
    model_config=ConfigDict(extra='forbid')
    provider:Literal['facebook']
    account_url:Literal['https://www.facebook.com/davidacannan']
    channel_id:Literal['davidacannan']
    evidence_url:Literal['https://www.facebook.com/davidacannan']
    observed_at:str
    coverage:Literal['partial_public_browser']
    method:Literal['anonymous_public_browser']
    restriction:Literal['login_gate_after_public_observations']
    publications:list[FacebookPublication]=Field(min_length=1,max_length=50)

def validate_facebook_receipt(receipt):
    evidence=FacebookHistory.model_validate(receipt)
    observed=datetime.fromisoformat(evidence.observed_at)
    if observed.tzinfo is None or observed>datetime.now(timezone.utc):raise ValueError('Invalid observation time')
    seen=set()
    for item in evidence.publications:
        category,key=item.provider_id.split(':',1)
        expected=('https://www.facebook.com/reel/'+key+'/' if category=='reel' else 'https://www.facebook.com/davidacannan/posts/'+key)
        if item.url!=expected or item.provider_id in seen or (category=='reel')!=(item.kind=='native_reel'):raise ValueError('Invalid public Facebook publication identity')
        if any(not re.fullmatch(r'[A-Za-z0-9_-]{11}',key) for key in item.linked_youtube_ids):raise ValueError('Invalid linked YouTube identity')
        seen.add(item.provider_id)

class ImportFacebook(BaseModel):
    model_config=ConfigDict(extra='forbid')
    receipt:FacebookHistory
    confirmed:bool=Field(strict=True)


def install(app,require_auth,memory,profiles):
    from fastapi import HTTPException,Request
    from fastapi.responses import JSONResponse
    # Resolve forward annotations in FastAPI without depending on companion globals.
    globals()['Request']=Request
    def respond(action):
        try:return JSONResponse(action(),headers={'Cache-Control':'private, no-store'})
        except (ValueError,KeyError) as error:raise HTTPException(409,str(error))
        except (URLError,TimeoutError):raise HTTPException(503,'Official publication provider unavailable; prior observations retained')
    @app.get('/api/media/editorial/memory')
    def recall(req:Request,limit:int=20):
        require_auth(req);return respond(lambda:memory().recall(limit))
    @app.get('/api/media/editorial/memory/review-brief')
    def review_brief(req:Request,profile:str,limit:int=3):
        require_auth(req);return respond(lambda:memory().review_brief(profile,limit))
    @app.post('/api/media/editorial/memory/decisions')
    def decision(req:Request,body:Decision):
        require_auth(req);return respond(lambda:memory().decide(body))
    @app.post('/api/media/editorial/memory/series')
    def series(req:Request,body:Series):
        require_auth(req);return respond(lambda:memory().save_series(body,profiles()))
    @app.post('/api/media/editorial/memory/publications/youtube/import')
    def youtube_history(req:Request,body:ConfirmHistory):
        require_auth(req)
        if body.confirmed is not True:raise HTTPException(409,'Explicit public history import confirmation required')
        return respond(lambda:memory().observe_publications(collect_youtube_history('https://www.youtube.com/@Cdaprod'),True))
    @app.post('/api/media/editorial/memory/publications/facebook/import')
    def facebook_history(req:Request,body:ImportFacebook):
        require_auth(req)
        return respond(lambda:memory().observe_publications(body.receipt.model_dump(),body.confirmed))
    @app.get('/api/media/editorial/memory/publications/{observation_id}/context')
    def publication_context(req:Request,observation_id:str):
        require_auth(req);return respond(lambda:memory().publication_context(observation_id))
