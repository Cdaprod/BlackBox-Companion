"""Native local-only audio lease and evidence regression."""
import time
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from test_native_agents import native,reference
from bridge.native_agents import install
from bridge.progressive import IndexingPolicy

def test_native_audio_opt_in_idle_lease_and_revocation(native):
    owner=native.pair('Mac')
    other=native.pair('Other')
    asset=native.discover(owner['agent_id'],reference())['assets'][0]['asset_id']
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native,auth)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
    base='/api/media/agent/audio'
    headers={'authorization':'Bearer '+owner['token']}
    foreign={'authorization':'Bearer '+other['token']}
    with TestClient(app) as c:
        assert c.post(base+'/claim').status_code==401
        assert c.post(base+'/claim',headers=headers).json()['reason']=='authorization_required'
        assert c.get('/api/media/audio/status',headers=headers).status_code==401
        assert c.post(base+'/grant',headers=headers,json={'enabled':True}).status_code==200
        native.keyword_busy=True
        assert c.post(base+'/claim',headers=headers).json()['reason']=='visual_or_interactive_busy'
        native.keyword_busy=False
        job=c.post(base+'/claim',headers=headers).json()['job']
        assert job['asset_id']==asset and job['network_allowed'] is False
        assert job['start_us']==0 and job['end_us']==10_000_000
        assert c.post(base+'/claim',headers=headers).json()['reason']=='capacity'
        url=base+'/'+job['lease']+'/receipt'
        sample={'state':'completed','bins':[{'start_us':0,'end_us':1_000_000,'rms':.3,'zero_crossing':.2,'bands':[.125]*8}]}
        assert c.post(url,headers=foreign,json=sample).status_code==409
        assert c.post(url,headers=headers,json={**sample,'bins':[dict(sample['bins'][0],end_us=11_000_000)]}).status_code==422
        assert c.post(url,headers=headers,json=sample).status_code==200
        assert c.post(url,headers=headers,json=sample).status_code==409
        result=c.get('/api/media/audio/status',headers={'x-owner':'yes'}).json()
        assert result['states']['completed']['chunks']==1 and not result['vectorization_required']
        assert c.post(base+'/grant',headers=headers,json={'enabled':False}).status_code==200
        assert c.get('/api/media/audio/status',headers={'x-owner':'yes'}).json()['states']=={}
        assert c.post(base+'/claim',headers=headers).json()['reason']=='authorization_required'

def test_audio_revision_and_stopped_work(native):
    from bridge.transcription import NativeAudio,AudioGrant,AudioReceipt
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    lane=NativeAudio(native)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
    lane.grant(owner,AudioGrant(enabled=True))
    job=lane.claim(owner)['job']
    native.discover(owner,reference('r2'))
    with pytest.raises(HTTPException) as err:lane.receive(owner,job['lease'],AudioReceipt(state='no_track'))
    assert err.value.status_code==409
    with native.r.db() as db:
        db.execute("UPDATE audio_chunks SET lease_until=0")
        db.execute("UPDATE audio_admission SET updated=0")
        db.execute("INSERT INTO semantic_enrichment(asset_id,revision,state) VALUES(?,?,'stopped')",(asset,'r2'))
    assert lane.claim(owner)['job'] is None


def test_native_speech_receipt_and_event_audio_evidence(native):
    from bridge.transcription import NativeAudio,AudioGrant,AudioReceipt,event_audio_evidence,repair_speech_vectors,speech_record_active
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    lane=NativeAudio(native)
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
    lane.grant(owner,AudioGrant(enabled=True,speech=True))
    job=lane.claim(owner)['job']
    assert job['speech'] and job['classify']
    assert lane.active(owner,job['lease'])
    native.keyword_busy=True
    assert not lane.active(owner,job['lease'])
    native.keyword_busy=False
    receipt=AudioReceipt(state='completed',bins=[
        dict(start_us=0,end_us=1_000_000,rms=.3,zero_crossing=.2,bands=[1]+[0]*7),
        dict(start_us=1_000_000,end_us=2_000_000,rms=.3,zero_crossing=.2,bands=[0,1]+[0]*6)],
        classification_state='completed',classifications=[dict(start_us=0,end_us=4_000_000,label='speech',confidence=.9)],
        speech_state='completed',words=[dict(start_us=0,end_us=1_000_000,text='Precision'),dict(start_us=1_000_000,end_us=2_500_000,text='machining')])
    lane.receive(owner,job['lease'],receipt)
    sources=[dict(asset_id=asset,revision='r1',capture_time_ms=0,duration_seconds=10)]
    with native.r.db() as db:
        evidence=event_audio_evidence(db,sources)
        assert evidence['observed_sources']==1 and len(evidence['boundaries'])==1
        assert not evidence['continuity_verified']
        identity,payload=db.execute("SELECT id,payload FROM retrieval_records WHERE id LIKE '%:speech:%'").fetchone()
        assert speech_record_active(db,identity,asset,'r1',__import__('json').loads(payload))
    assert repair_speech_vectors(native,policy)==1
    lane.grant(owner,AudioGrant(enabled=False))
    with native.r.db() as db:
        assert not speech_record_active(db,identity,asset,'r1',__import__('json').loads(payload))
        assert event_audio_evidence(db,sources)['observed_sources']==0


@pytest.mark.parametrize('invalidation',['speech_disabled','source_revision','agent_revoked','speech_replaced'])
def test_typed_cross_date_collections_preserve_speech_and_revalidate(native,invalidation,monkeypatch):
    import json
    from bridge.discovery_plans import contextual_candidates,CONTEXT_DISCOVERY_TYPES
    from bridge.transcription import NativeAudio,AudioGrant,AudioReceipt
    owner=native.pair('Synthetic editorial context')['agent_id']
    assets=[]
    for index,stamp in enumerate((1_617_444_000_000,1_775_210_400_000)):
        body=reference()
        body.assets[0].local_identifier='editorial-'+str(index)
        body.assets[0].cloud_identifier='editorial-'+str(index)
        body.assets[0].creation_date_ms=stamp
        assets.append(native.discover(owner,body)['assets'][0]['asset_id'])
    lane=NativeAudio(native)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
    lane.grant(owner,AudioGrant(enabled=True,speech=True))
    for _ in assets:
        with native.r.db() as db:db.execute('UPDATE audio_admission SET updated=0')
        job=lane.claim(owner)['job']
        lane.receive(owner,job['lease'],AudioReceipt(state='completed',
            bins=[dict(start_us=0,end_us=1_000_000,rms=.3,zero_crossing=.2,bands=[.125]*8)],
            speech_state='completed',words=[dict(start_us=1_000_000,end_us=3_000_000,text='CNC cabinet wiring')]))
    with native.r.db() as db:
        speech=db.execute("SELECT id,asset_id,revision FROM retrieval_records WHERE id LIKE '%:speech:%' ORDER BY asset_id").fetchall()
        assert len(speech)==2
        native.retrieval._write(db,'editorial-visual',assets[0],'r1','','L3','apple_photos',
            {'predicate':'sampled_video_description','value':'Wiring terminal blocks','start_seconds':4,'end_seconds':6},None)
    channels={'text':{'matches':[{'node_id':node,'asset_id':asset,'revision':rev} for node,asset,rev in speech]+
        [dict(node_id='editorial-visual',asset_id=assets[0],revision='r1')]}}
    ledger=native.production.relationship_ledger
    identities=[]
    for discovery_type in CONTEXT_DISCOVERY_TYPES:
        with native.r.db() as db:
            result=contextual_candidates(db,channels,discovery_type=discovery_type,query='CNC cabinet')
            key=ledger.save_context(db,result,'CNC cabinet')
            assert ledger.save_context(db,result,'CNC cabinet')==key
        identities.append(key)
        group=ledger.list(discovery_type=discovery_type)['relationships'][0]
        assert group['relationship_id']==key and group['discovery_type']==discovery_type
        assert group['title']=='CNC cabinet' and group['title_basis']=='query_label'
        assert not group['project_verified'] and not group['execution_authorized']
        assert [s['asset_id'] for s in group['sources']]==assets
        assert group['modality_coverage']==dict(source_count=2,speech_sources=2,visual_sources=1,
            multimodal_sources=1,scope='selected_retrieved_evidence',complete_library_coverage=False)
        clips=[s for s in group['scene_intervals'] if s['evidence_modality']=='speech']
        assert len(clips)==2
        assert all((s['start_us'],s['end_us'],s['excerpt'],s['provenance'])==
            (1_000_000,3_000_000,'CNC cabinet wiring','apple_speech_on_device') for s in clips)
        with native.r.db() as db:
            stored=json.loads(db.execute('SELECT payload FROM contextual_relationships WHERE id=?',(key,)).fetchone()[0])
            assert any(e['modality']=='speech' and e['provenance']=='apple_speech_on_device'
                for s in stored['sources'] for e in s['evidence'])
    assert len(set(identities))==len(CONTEXT_DISCOVERY_TYPES)
    with pytest.raises(ValueError):ledger.list(discovery_type='invented')
    with native.r.db() as db:
        with pytest.raises(ValueError):contextual_candidates(db,channels,discovery_type='invented')
    from bridge.production import install as install_production
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    monkeypatch.setattr(native,'search',lambda *args,**kwargs:channels['text'])
    install_production(app,native.production,auth)
    headers={'x-owner':'yes'}
    params={'query':'CNC cabinet','discovery_type':'project'}
    with TestClient(app) as client:
        assert client.get('/api/media/discoveries/context',params=params).status_code==401
        preview=client.get('/api/media/discoveries/context',params=params,headers=headers)
        assert preview.status_code==200,preview.text
        assert preview.json()['modality_coverage']['speech_sources']==2
        assert preview.json()['discovery_type']=='project'
        narratives=client.get('/api/media/narratives',headers=headers)
        assert len(narratives.json()['narratives'])==2
        assert all(n['excerpt']=='CNC cabinet wiring' for n in narratives.json()['narratives'])
        assert client.get('/api/media/assets/'+assets[0]+'/transcript',headers=headers).json()['segments']
        unsupported=client.get('/api/media/discoveries/context',params=dict(params,query='recital'),headers=headers)
        assert unsupported.json()['sources']==[] and unsupported.json()['scene_intervals']==[]
        persisted=client.post('/api/media/relationships/context',params=params,headers=headers)
        assert persisted.status_code==200,persisted.text
        assert persisted.json()['relationship_id']==identities[CONTEXT_DISCOVERY_TYPES.index('project')]
        assert len(client.get('/api/media/relationships/collections',params={'discovery_type':'project'},headers=headers).json()['relationships'])==1
        assert client.get('/api/media/discoveries/context',params=dict(params,discovery_type='invented'),headers=headers).status_code==422
        group_id=identities[CONTEXT_DISCOVERY_TYPES.index('project')]
        base='/api/media/relationships/collections/'+group_id
        assert client.get(base+'/proposal').status_code==401
        proposal=client.get(base+'/proposal',headers=headers).json()
        assert proposal['draft_available'] and proposal['speech_sources']==2 and proposal['duration_us']==4_000_000
        assert [scene['asset_id'] for scene in proposal['scenes']]==assets
        assert client.post(base+'/draft',params={'plan_id':'wrong'},headers=headers).status_code==409
        draft=client.post(base+'/draft',params={'plan_id':proposal['plan_id']},headers=headers)
        assert draft.status_code==200,draft.text
        saved=draft.json()
        assert saved['content']['duration']==4_000_000
        assert saved['content']['relationship_evidence']['contextual_plan_id']==proposal['plan_id']
        assert not saved['media_written'] and not saved['render_authorized']
        assert client.post(base+'/draft',params={'plan_id':proposal['plan_id']},headers=headers).json()['revision_id']==saved['revision_id']
        assert client.get('/api/media/editorial/profiles').status_code==401
        assert len(client.get('/api/media/editorial/profiles',headers=headers).json()['profiles'])>=4
        extended=client.get(base+'/proposal',params={'profile':'personal_story'},headers=headers).json()
        assert client.get(base+'/tracks').status_code==401
        tracks=client.get(base+'/tracks',params={'profile':'personal_story'},headers=headers).json()
        assert tracks['base_plan_id']==extended['plan_id']
        assert tracks['duration_us']==4_000_000 and tracks['speech_available']
        assert [x['timeline_start_us'] for x in tracks['tracks']['dialogue']]==[0,2_000_000]
        assert len(tracks['tracks']['picture'])==2
        assert tracks['tracks']['broll_candidates']==[]  # Only one shared meaningful term.
        assert not tracks['execution_authorized'] and not tracks['alignment_verified']
        assert client.get(base+'/tracks',params={'profile':'blackbox_stock'},headers=headers).status_code==409
        track_body={'track_plan_id':tracks['track_plan_id'],'profile':'personal_story','confirmed':True}
        assert client.post(base+'/track-drafts',json=track_body).status_code==401
        assert client.post(base+'/track-drafts',json=dict(track_body,confirmed=False),headers=headers).status_code==409
        assert client.post(base+'/track-drafts',json=dict(track_body,track_plan_id='0'*64),headers=headers).status_code==409
        track_saved=client.post(base+'/track-drafts',json=track_body,headers=headers)
        assert track_saved.status_code==200,track_saved.text
        track_saved=track_saved.json()
        assert track_saved['content']['duration_us']==4_000_000 and not track_saved['execution_authorized']
        assert track_saved['content']['tracks']['dialogue']==tracks['tracks']['dialogue']
        assert client.post(base+'/track-drafts',json=track_body,headers=headers).json()==track_saved
        assert client.post(base+'/track-drafts',json=dict(track_body,overlays=[{'evidence_id':'invented','timeline_start_us':0}]),headers=headers).status_code==409
        assert client.get(base+'/track-drafts',headers=headers).json()['drafts']==[track_saved]
        track_url='/api/media/editorial/track-drafts/'+track_saved['draft_id']
        assert client.get(track_url).status_code==401
        assert client.get(track_url,headers=headers).json()==track_saved

        assert extended['schema_version']==2 and extended['duration_us']==6_000_000
        assert len(extended['scenes'])==3 and extended['speech_sources']==2
        assert extended['plan_id']!=proposal['plan_id']
        assert client.post(base+'/draft',params={'plan_id':extended['plan_id']},headers=headers).status_code==409
        advanced=client.post(base+'/draft',params={'plan_id':extended['plan_id'],'profile':'personal_story'},headers=headers)
        assert advanced.status_code==200,advanced.text
        advanced=advanced.json()
        assert advanced['content']['duration']==6_000_000
        assert advanced['content']['destination']=='personal'
        assert client.post(base+'/draft',params={'plan_id':extended['plan_id'],'profile':'personal_story'},headers=headers).json()['revision_id']==advanced['revision_id']
        assert client.get(base+'/productions').status_code==401
        recalled=client.get(base+'/productions',headers=headers).json()
        assert {x['revision_id'] for x in recalled['productions']}=={saved['revision_id'],advanced['revision_id']}
        assert not recalled['publication_history_verified']
        assert all(x['publication_state']=='not_established' for x in recalled['productions'])
        assert client.get('/api/media/editorial/library').status_code==401
        library=client.get('/api/media/editorial/library',headers=headers).json()
        assert len(library['projects'])==len(CONTEXT_DISCOVERY_TYPES)
        assert not library['publication_history_verified']
        assert client.get('/api/media/editorial/productions').status_code==401
        all_drafts=client.get('/api/media/editorial/productions',headers=headers).json()
        assert {x['revision_id'] for x in all_drafts['productions']}=={saved['revision_id'],advanced['revision_id']}
        assert native.production.editorial_library(shared=True)['projects']==[]
        with pytest.raises(ValueError):native.production.shared_editorial_proposal(group_id)
        for profile in ('cdaprod_youtube_shorts','cdaprod_youtube_long_form','blackbox_stock'):
            blocked=client.get(base+'/proposal',params={'profile':profile},headers=headers).json()
            assert blocked['excluded_scope_sources']==2 and blocked['scenes']==[] and not blocked['draft_available']
        for asset in assets:native.retrieval.set_scope(asset,'commercial_candidate')
        assert native.production.editorial_library(shared=True)['projects']==[]  # Shared asset scope is not speech export consent.
        with pytest.raises(ValueError):native.production.shared_editorial_proposal(group_id)
        short=client.get(base+'/proposal',params={'profile':'cdaprod_youtube_shorts'},headers=headers).json()
        long=client.get(base+'/proposal',params={'profile':'cdaprod_youtube_long_form'},headers=headers).json()
        stock=client.get(base+'/proposal',params={'profile':'blackbox_stock'},headers=headers).json()
        assert short['draft_available'] and long['draft_available'] and short['plan_id']!=long['plan_id']
        assert not long['duration_preference_met'] and not long['publishing_allowed']
        assert stock['output_kind']=='independent_stock_candidates' and not stock['draft_available']
        assert stock['scenes']==[]  # No visual interval meets stock duration preferences.
        assert client.post(base+'/draft',params={'plan_id':stock['plan_id'],'profile':'blackbox_stock'},headers=headers).status_code==409
        for asset in assets:native.retrieval.set_scope(asset,'private')


    # Vector recovery must not invalidate unchanged recognized words, timestamps or grants.
    from bridge.transcription import repair_speech_vectors
    assert repair_speech_vectors(native,IndexingPolicy(enabled=True,semantic_enrichment=True))==2
    for discovery_type,key in zip(CONTEXT_DISCOVERY_TYPES,identities):
        group=ledger.list(discovery_type=discovery_type)['relationships'][0]
        assert group['relationship_id']==key
        assert group['modality_coverage']['speech_sources']==2
    assert native.production.contextual_proposal(group_id)['plan_id']==proposal['plan_id']
    with native.r.db() as db:
        native.production.validate_contextual_origin(db,saved['content']['relationship_evidence'])
    if invalidation=='speech_disabled':lane.grant(owner,AudioGrant(enabled=True,speech=False))
    else:
        with native.r.db() as db:
            if invalidation=='source_revision':db.execute('UPDATE media_assets SET revision=? WHERE id=?',('r2',assets[0]))
            elif invalidation=='agent_revoked':db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(owner,))
            else:db.execute("UPDATE retrieval_records SET payload=json_set(payload,'$.value','forged replacement') WHERE id=?",(speech[0][0],))
    assert ledger.list('contextual_collection_candidate')['relationships']==[]
    assert native.production.recall_contextual_productions(group_id)['productions']==[]
    assert native.production.recall_editorial_library()['productions']==[]
    assert native.production.editorial_library()['projects']==[]
    with pytest.raises(ValueError):native.production.contextual_tracks(group_id,'personal_story')
    assert native.production.list_track_drafts(group_id)['drafts']==[]
    with pytest.raises(ValueError):native.production.get_track_draft(track_saved['draft_id'])


    with native.r.db() as db, pytest.raises(ValueError):
        native.production.validate_contextual_origin(db,saved['content']['relationship_evidence'])
    with pytest.raises(ValueError):native.production.contextual_draft(group_id,proposal['plan_id'])

    with TestClient(app) as client:
        assert client.get('/api/media/relationships/collections',params={'discovery_type':'project'},headers=headers).json()['relationships']==[]
        assert len(client.get('/api/media/narratives',headers=headers).json()['narratives'])<2
        assert client.get('/api/media/discoveries/context',params=params,headers=headers).json()['modality_coverage']['speech_sources']<2
    with native.r.db() as db:
        fresh=contextual_candidates(db,channels,discovery_type='project')
    assert fresh['modality_coverage']['speech_sources']<2


def test_audio_prioritizes_locality_and_obeys_shared_cooldown(native):
    from bridge.transcription import NativeAudio,AudioGrant,AudioReceipt
    owner=native.pair('Mac')['agent_id']
    assets=[]
    for i in range(3):
        body=reference()
        body.assets[0].local_identifier='audio-locality-'+str(i)
        body.assets[0].cloud_identifier='audio-locality-'+str(i)
        assets.append(native.discover(owner,body)['assets'][0]['asset_id'])
    lane=NativeAudio(native)
    now=time.time()
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,assets[0],'r1','source_network_required',2,now+3600))
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,assets[1],'r1','source_network_required',1,now-1))
        for asset in assets[:2]:
            db.execute('INSERT INTO intelligence_demand VALUES(?,?,?,?,?,?,?)',(owner,asset,'r1',3,now,now,now+3600))
    lane.grant(owner,AudioGrant(enabled=True))
    first=lane.claim(owner)['job']
    assert first['asset_id']==assets[2] and first['network_allowed'] is False
    lane.receive(owner,first['lease'],AudioReceipt(state='no_track'))
    with native.r.db() as db:db.execute('UPDATE audio_admission SET updated=0')
    second=lane.claim(owner)['job']
    assert second['asset_id']==assets[1] and second['network_allowed'] is False
    lane.receive(owner,second['lease'],AudioReceipt(state='no_track'))
    with native.r.db() as db:db.execute('UPDATE audio_admission SET updated=0')
    assert lane.claim(owner)['job'] is None
    with native.r.db() as db:
        db.execute('UPDATE source_acquisition_failures SET next_attempt=0')
        db.execute('UPDATE audio_admission SET updated=0')
    assert lane.claim(owner)['job']['asset_id']==assets[0]


def test_audio_scope_filters_before_candidate_limit(native):
    from bridge.transcription import NativeAudio,AudioGrant
    owner=native.pair('Mac')['agent_id']
    assets=[]
    for i in range(132):
        body=reference()
        body.assets[0].local_identifier='audio-scope-'+str(i)
        body.assets[0].cloud_identifier='audio-scope-'+str(i)
        assets.append(native.discover(owner,body)['assets'][0]['asset_id'])
    selected=max(assets)
    lane=NativeAudio(native)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,asset_ids=[selected]).model_dump_json(),))
    lane.grant(owner,AudioGrant(enabled=True))
    assert lane.claim(owner)['job']['asset_id']==selected


def test_audio_prefers_fresh_visual_success_and_unattempted_sources(native):
    from bridge.transcription import NativeAudio,AudioGrant,AudioReceipt
    owner=native.pair('Mac')['agent_id']
    assets=[]
    for i in range(3):
        body=reference()
        body.assets[0].local_identifier='audio-fresh-'+str(i)
        body.assets[0].cloud_identifier='audio-fresh-'+str(i)
        assets.append(native.discover(owner,body)['assets'][0]['asset_id'])
    lane=NativeAudio(native)
    now=time.time()
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        for i,asset in enumerate(assets):
            key='visual-fresh-'+str(i)
            db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',(key,owner,'{}',0))
            db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',(key,asset,'r1','completed',now+i-10,'{}',None))
    lane.grant(owner,AudioGrant(enabled=True))
    first=lane.claim(owner)['job']
    assert first['asset_id']==assets[2]
    lane.receive(owner,first['lease'],AudioReceipt(state='network_required'))
    with native.r.db() as db:
        db.execute('UPDATE audio_admission SET updated=0')
        db.execute('UPDATE audio_chunks SET next_attempt=0')
    second=lane.claim(owner)['job']
    assert second['asset_id']==assets[1]
    assert second['network_allowed'] is False
    lane.receive(owner,second['lease'],AudioReceipt(state='no_track'))
    with native.r.db() as db:db.execute('UPDATE audio_admission SET updated=0')
    assert lane.claim(owner)['job']['asset_id']==assets[0]


def test_shared_visual_editorial_library_revalidates_all_source_scopes(native):
    from bridge.discovery_plans import contextual_candidates
    owner=native.pair('Mac')['agent_id']
    assets=[]
    for i in range(2):
        body=reference()
        body.assets[0].local_identifier='shared-visual-'+str(i)
        body.assets[0].cloud_identifier='shared-visual-'+str(i)
        assets.append(native.discover(owner,body)['assets'][0]['asset_id'])
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        for i,asset in enumerate(assets):
            native.retrieval._write(db,'shared-visual-evidence-'+str(i),asset,'r1','','L3','apple_photos',
                {'predicate':'sampled_video_description','value':'CNC cabinet wiring','start_seconds':1,'end_seconds':3},None)
        hits=[dict(node_id='shared-visual-evidence-'+str(i),asset_id=asset,revision='r1') for i,asset in enumerate(assets)]
        result=contextual_candidates(db,{'text':{'matches':hits}},discovery_type='project',query='CNC cabinet')
        key=native.production.relationship_ledger.save_context(db,result,'CNC cabinet')
    assert key
    assert native.production.editorial_library()['projects'][0]['relationship_id']==key
    assert native.production.editorial_library(shared=True)['projects']==[]
    native.retrieval.set_scope(assets[0],'personal')
    assert native.production.editorial_library(shared=True)['projects']==[]
    native.retrieval.set_scope(assets[1],'commercial_candidate')
    view=native.production.editorial_library(shared=True)['projects'][0]
    assert view['relationship_id']==key and 'title' not in view
    proposal=native.production.shared_editorial_proposal(key)
    assert len(proposal['scenes'])==2 and 'title' not in proposal and 'plan_id' not in proposal
    native.retrieval.set_scope(assets[0],'private')
    assert native.production.editorial_library(shared=True)['projects']==[]
    with pytest.raises(ValueError):native.production.shared_editorial_proposal(key)


def test_editorial_tracks_preserve_passages_and_bound_candidate_overlays():
    from bridge.discovery_plans import editorial_track_review
    def scene(asset,key,kind,start,end,basis='observed_interval'):
        return dict(asset_id=asset,revision='r1',evidence_id=key,evidence_modality=kind,start_us=start,end_us=end,interval_basis=basis)
    scenes=[scene('a','speech1','speech',1000000,5000000),
        scene('b','matching','visual',2000000,4000000),
        scene('a','same','visual',6000000,7000000),
        scene('c','speech2','speech',1000000,4000000),
        scene('d','too_long','visual',0,9000000),
        scene('e','point','visual',1000000,2000000,'sampled_frame_review_context')]
    observations={s['evidence_id']:{'value':'CNC cabinet wiring terminal blocks'} for s in scenes}
    plan=dict(relationship_id='group',plan_id='base',profile='personal_story',scenes=scenes)
    result=editorial_track_review(plan,observations)
    assert result==editorial_track_review(plan,observations)
    assert result['duration_us']==7000000
    assert [x['evidence_id'] for x in result['tracks']['dialogue']]==['speech1','speech2']
    assert [(x['start_us'],x['end_us']) for x in result['tracks']['dialogue']]==[(1000000,5000000),(1000000,4000000)]
    overlays=result['tracks']['broll_candidates']
    assert len(overlays)==2 and overlays[0]['evidence_id']=='matching' and overlays[1]['evidence_id']=='same'
    assert overlays[0]['timeline_start_us']==0 and overlays[1]['timeline_start_us']==4000000
    assert all(x['gain_policy']=='mute_overlay_audio' and x['requires_review'] for x in overlays)
    assert not result['execution_authorized'] and not result['narrative_verified']
    assert set(result['unused_visual_evidence_ids'])=={'too_long','point'}
    visual=editorial_track_review(dict(plan,scenes=[scenes[1],scenes[2]]),observations)
    assert not visual['speech_available'] and visual['tracks']['dialogue']==[] and visual['duration_us']==3000000
    assert 'recognized_speech_unavailable' in visual['blockers']
    with pytest.raises(ValueError):editorial_track_review(dict(plan,output_kind='independent_stock_candidates'),observations)


def test_track_draft_overlay_revision_and_integrity(native,monkeypatch):
    from bridge.production import Production,TrackDraft,OverlayEdit
    from bridge.discovery_plans import editorial_track_review
    def scene(asset,key,kind,start,end):
        return dict(asset_id=asset,revision='r1',evidence_id=key,evidence_modality=kind,start_us=start,end_us=end,interval_basis='observed_interval')
    scenes=[scene('a','speech','speech',0,5_000_000),scene('b','visual','visual',0,2_000_000)]
    plan=editorial_track_review(dict(relationship_id='group',plan_id='base',profile='personal_story',scenes=scenes),
        {s['evidence_id']:{'value':'CNC cabinet wiring'} for s in scenes})
    monkeypatch.setattr(Production,'_track_plan',staticmethod(lambda db,key,profile=None,chapter_id=None:plan))
    body=TrackDraft(track_plan_id=plan['track_plan_id'],profile='personal_story',confirmed=True)
    first=native.production.save_track_draft('group',body)
    assert len(first['content']['tracks']['broll'])==1
    updated=body.model_copy(update=dict(draft_id=first['draft_id'],expected_revision=first['revision_id'],
        overlays=[OverlayEdit(evidence_id='visual',timeline_start_us=1_000_000)]))
    second=native.production.save_track_draft('group',updated)
    assert second['revision_id']!=first['revision_id'] and second['parent_revision']==first['revision_id']
    assert second['content']['tracks']['broll'][0]['timeline_start_us']==1_000_000
    assert second['content']['tracks']['dialogue']==first['content']['tracks']['dialogue']
    assert native.production.save_track_draft('group',updated)==second
    assert native.production.get_track_draft(first['draft_id'],first['revision_id'])==first
    assert native.production.get_track_draft(first['draft_id'])==second
    with pytest.raises(ValueError):native.production.save_track_draft('group',updated.model_copy(update={'overlays':[]}))
    current=updated.model_copy(update={'expected_revision':second['revision_id']})
    with pytest.raises(ValueError):native.production.save_track_draft('group',current.model_copy(update={
        'overlays':[OverlayEdit(evidence_id='visual',timeline_start_us=4_000_000)]}))
    with pytest.raises(ValueError):native.production.save_track_draft('group',current.model_copy(update={
        'overlays':[OverlayEdit(evidence_id='visual',timeline_start_us=0)]*2}))
    third=native.production.save_track_draft('group',current.model_copy(update={'overlays':[]}))
    assert third['content']['tracks']['broll']==[] and third['parent_revision']==second['revision_id']
    with native.r.db() as db:
        db.execute("UPDATE editorial_track_revisions SET payload=json_set(payload,'$.content.duration_us',123) WHERE id=?",(third['revision_id'],))
    with pytest.raises(ValueError):native.production.get_track_draft(first['draft_id'])


def test_expanded_project_recovers_distinct_recordings_and_keeps_original(native,monkeypatch):
    from bridge.discovery_plans import contextual_candidates,expand_contextual_candidates
    from bridge import prepared_poster_description,prepared_caption_summary
    owner=native.pair('Mac')['agent_id']
    assets=[]
    for i in range(18):
        body=reference()
        body.assets[0].local_identifier='expanded-'+str(i)
        body.assets[0].cloud_identifier='expanded-'+str(i)
        body.assets[0].creation_date_ms=1_700_000_000_000+i*86400000
        assets.append(native.discover(owner,body)['assets'][0]['asset_id'])
    monkeypatch.setattr(prepared_poster_description,'active_lineage',lambda db,node: node=='poster:prepared-poster-description-v1')
    monkeypatch.setattr(prepared_caption_summary,'active',lambda db,node: node=='summary:prepared-caption-summary-v1')
    hits=[]
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        for i,asset in enumerate(assets[:14]):
            key='expanded-evidence-'+str(i)
            native.retrieval._write(db,key,asset,'r1','','L3','apple_photos',
                {'predicate':'sampled_interval_description','value':'CNC cabinet wiring','start_seconds':1,'end_seconds':3},None)
            hits.append(dict(node_id=key,asset_id=asset,revision='r1'))
        for i in range(60):
            native.retrieval._write(db,'duplicate-'+str(i),assets[0],'r1','','L3','apple_photos',
                {'predicate':'visible_frame_description','value':'CNC cabinet wiring','start_seconds':1,'end_seconds':1},None)
        native.retrieval._write(db,'poster:prepared-poster-description-v1',assets[14],'r1','','L0','apple_photos',
            {'predicate':'visible_poster_description','coverage':'poster_only','value':'CNC cabinet wiring on a workbench'},None)
        native.retrieval._write(db,'summary:prepared-caption-summary-v1',assets[15],'r1','','L0','apple_photos',
            {'predicate':'sampled_frame_caption_summary','coverage':'sampled_frames','value':'CNC cabinet wiring across frames','start_seconds':1,'end_seconds':8},None)
        native.retrieval._write(db,'partial',assets[16],'r1','','L3','apple_photos',
            {'predicate':'sampled_interval_description','value':'Kitchen cabinet','start_seconds':1,'end_seconds':3},None)
        native.retrieval._write(db,'stale',assets[17],'old','','L3','apple_photos',
            {'predicate':'sampled_interval_description','value':'CNC cabinet wiring','start_seconds':1,'end_seconds':3},None)
        seed={'text':{'matches':hits[:2]}}
        narrow=contextual_candidates(db,seed,discovery_type='project',query='CNC cabinet')
        ledger=native.production.relationship_ledger
        original=ledger.save_context(db,narrow,'CNC cabinet')
    preview=native.production.expand_saved_group(original)
    assert len(preview['sources'])==16 and preview['expansion']['timed_sources']==14
    assert preview['expansion']['membership_only_sources']==2
    assert {s['asset_id'] for s in preview['sources']}==set(assets[:16])
    assert not any(s['asset_id'] in assets[14:] for s in preview['scene_intervals'])
    assert preview['relationship_id'] is None and preview==native.production.expand_saved_group(original)
    with pytest.raises(ValueError):native.production.expand_saved_group(original,preview_id='0'*64)
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM intelligence_demand').fetchone()[0]==0
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',
            (IndexingPolicy(enabled=True,semantic_enrichment=True).model_dump_json(),))
        db.execute("INSERT INTO semantic_enrichment(asset_id,revision,state) VALUES(?,?,'stopped')",(assets[15],'r1'))
    expanded=native.production.expand_saved_group(original,preview_id=preview['expansion_id'])
    assert expanded['relationship_id']!=original
    assert expanded['enrichment']['priority_recorded']==1
    assert expanded['enrichment']['missing_timed_sources']==2
    with native.r.db() as db:
        assert [r[0] for r in db.execute('SELECT asset_id FROM intelligence_demand')]==[assets[14]]
        db.execute("DELETE FROM semantic_enrichment WHERE asset_id=?",(assets[15],))
    app=FastAPI()
    from bridge.production import install as install_production
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_production(app,native.production,auth)
    url='/api/media/relationships/collections/'+expanded['relationship_id']+'/interest'
    with TestClient(app) as client:
        assert client.post(url).status_code==401
        assert client.post(url,headers={'x-owner':'yes'}).json()['priority_recorded']==1
        assert client.post(url,headers={'x-owner':'yes'}).json()['priority_recorded']==0
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM intelligence_demand').fetchone()[0]==2
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        db.execute('UPDATE intelligence_demand SET expires=0')
    native.maintenance=True
    assert native.production.replenish_project_demand()==0
    native.maintenance=False
    assert native.production.replenish_project_demand()==2
    assert native.production.replenish_project_demand()==0
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM intelligence_demand').fetchone()[0]==2
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=False).model_dump_json(),))
    assert native.production.project_interest(original)['reason']=='enrichment_disabled'
    groups=ledger.list(discovery_type='project')['relationships']
    assert len([g for g in groups if not g.get('automatic_refinement')])==2
    assert len([g for g in groups if g.get('automatic_refinement')])<=1
    assert native.production.contextual_proposal(original)['source_count']==2
    plan=native.production.contextual_proposal(expanded['relationship_id'],'personal_story')
    assert plan['source_count']==16 and len({s['asset_id'] for s in plan['scenes']})==12
    assert not plan['narrative_verified']
    with native.r.db() as db:
        db.execute("UPDATE media_assets SET revision='r2' WHERE id=?",(assets[2],))
    with pytest.raises(ValueError):native.production.contextual_proposal(expanded['relationship_id'],'personal_story')
