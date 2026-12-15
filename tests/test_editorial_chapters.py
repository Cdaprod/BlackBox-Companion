"""Real registry-backed chapter plans retain exact source and destination evidence."""
import json
import pytest
from test_native_agents import native,reference
from bridge.discovery_plans import (contextual_candidates,contextual_editorial_proposal,
    contextual_destination_proposal,contextual_chapter_proposal,identity,editorial_track_review)
from bridge.production import EDITORIAL_PROFILES
from bridge.transcription import NativeAudio,speech_payload


def seed(native,count=16,*,seconds=6,speech=False,long_first=False):
    owner=native.pair('Synthetic chapter evidence')['agent_id'];NativeAudio(native)
    hits=[];assets=[]
    for index in range(count):
        body=reference();ref=body.assets[0]
        ref.local_identifier='chapter-'+str(index);ref.cloud_identifier='chapter-'+str(index)
        ref.duration=100 if long_first and index==0 else max(10,seconds+2)
        ref.creation_date_ms=1_600_000_000_000+index*86_400_000
        asset=native.discover(owner,body)['assets'][0]['asset_id'];assets.append(asset)
        length=90 if long_first and index==0 else seconds
        node='chapter-visual-'+str(index)
        payload={'predicate':'sampled_video_description','value':'CNC controller wiring cabinet','start_seconds':1,'end_seconds':1+length}
        with native.r.db() as db:
            if speech:
                receipt='chapter-transcript-'+str(index);node=receipt+':speech:0'
                segment=dict(start_us=1_000_000,end_us=(1+length)*1_000_000,text='CNC controller wiring cabinet')
                record=dict(id=receipt,asset_id=asset,revision='r1',state='completed',engine='apple_speech_on_device',cloud_used=False,segments=[segment])
                db.execute('INSERT INTO transcripts VALUES(?,?,?,?,?)',(receipt,asset,'r1','completed',json.dumps(record)))
                payload=speech_payload(segment,receipt)
            native.retrieval._write(db,node,asset,'r1','','L3','apple_photos',payload,None)
        hits.append(dict(node_id=node,asset_id=asset,revision='r1'))
    with native.r.db() as db:
        result=contextual_candidates(db,{'text':{'matches':hits}},limit=min(50,max(2,count)),query='CNC controller',discovery_type='project')
        key=native.production.relationship_ledger.save_context(db,result,'CNC controller')
    return key,assets


def test_more_than_twelve_sources_use_existing_proposal_contract(native):
    key,assets=seed(native)
    with native.r.db() as db:
        legacy=contextual_editorial_proposal(db,key)
        result=contextual_chapter_proposal(db,key)
        assert len(legacy['scenes'])==12 and legacy['eligible_sources']==16
        assert result==contextual_chapter_proposal(db,key)
        assert result['chapter_count']==2 and result['scene_count']==16
        assert result['planned_sources']==16 and result['unplanned_sources']==0
        scenes=[s for c in result['chapters'] for s in c['plan']['scenes']]
        assert [s['asset_id'] for s in scenes]==assets
        assert all((s['start_us'],s['end_us'])==(1_000_000,7_000_000) for s in scenes)
        for chapter in result['chapters']:
            plan=chapter['plan']
            assert len(plan['scenes'])<=12
            assert identity({k:v for k,v in plan.items() if k not in ('plan_id','draft_available')})==plan['plan_id']==chapter['chapter_id']
            assert not plan['render_authorized']
        assert result['chapters'][1]['timeline_start_us']==72_000_000
        assert not result['execution_authorized'] and not result['continuity_verified']
        assert contextual_editorial_proposal(db,key)==legacy


def test_destination_chapters_preserve_whole_speech_and_track_interoperability(native):
    key,assets=seed(native,seconds=20,speech=True,long_first=True)
    for asset in assets:native.retrieval.set_scope(asset,'commercial_candidate')
    config=EDITORIAL_PROFILES['cdaprod_youtube_shorts']
    with native.r.db() as db:
        result=contextual_chapter_proposal(db,key,'cdaprod_youtube_shorts',config)
        assert result['aspect_preference']==config['aspect_preference']
        assert result['excluded_overlong_scenes']==1 and result['unplanned_sources']==1
        assert result['planned_sources']==15
        for chapter in result['chapters']:
            plan=chapter['plan'];assert plan['duration_us']<=config['preferred_output_seconds'][1]*1_000_000
            for scene in plan['scenes']:
                assert scene['asset_id']!=assets[0]
                assert scene['end_us']-scene['start_us']==20_000_000
            observations={s['evidence_id']:json.loads(db.execute('SELECT payload FROM retrieval_records WHERE id=?',(s['evidence_id'],)).fetchone()[0]) for s in plan['scenes']}
            tracks=editorial_track_review(plan,observations)
            assert len(tracks['tracks']['dialogue'])==len(plan['scenes'])
            assert tracks['duration_us']==plan['duration_us'] and tracks['speech_available']


def test_stock_chapters_remain_independent_and_scope_bound(native):
    key,assets=seed(native,seconds=12)
    for asset in assets[:-1]:native.retrieval.set_scope(asset,'commercial_candidate')
    config=EDITORIAL_PROFILES['blackbox_stock']
    with native.r.db() as db:
        result=contextual_chapter_proposal(db,key,'blackbox_stock',config)
        assert result['planned_sources']==15 and result['excluded_scope_sources']==1
        assert result['chapter_count']==2 and result['output_kind']=='independent_stock_candidates'
        for chapter in result['chapters']:
            assert not chapter['plan']['draft_available']
            with pytest.raises(ValueError,match='Independent stock'):
                editorial_track_review(chapter['plan'],{})


def test_chapter_capacity_and_stale_sources_are_explicit(native):
    key,assets=seed(native)
    with native.r.db() as db:
        report=contextual_chapter_proposal(db,key,max_chapters=1)
        assert report['scene_count']==12 and report['excluded_capacity_scenes']==4
        assert report['unplanned_sources']==4
        for bad in (0,51,True):
            with pytest.raises(ValueError):contextual_chapter_proposal(db,key,max_chapters=bad)
        db.execute('UPDATE media_assets SET revision=? WHERE id=?',('r2',assets[0]))
        with pytest.raises(ValueError,match='evidence changed'):contextual_chapter_proposal(db,key)


def test_authenticated_chapter_tracks_save_and_recall_pin_exact_selection(native):
    from fastapi import FastAPI,HTTPException
    from fastapi.testclient import TestClient
    from bridge.production import install
    key,assets=seed(native)
    app=FastAPI()
    def owner(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native.production,owner)
    base='/api/media/relationships/collections/'+key;headers={'x-owner':'yes'}
    with TestClient(app) as client:
        assert client.get(base+'/chapters').status_code==401
        response=client.get(base+'/chapters',headers=headers)
        assert response.status_code==200,response.text
        report=response.json();assert len(report['chapters'])==2
        chapter=report['chapters'][1];selector={'chapter_id':chapter['chapter_id']}
        chosen=client.get(base+'/proposal',params=selector,headers=headers)
        assert chosen.status_code==200 and chosen.json()==chapter['plan']
        tracks=client.get(base+'/tracks',params=selector,headers=headers)
        assert tracks.status_code==200,tracks.text
        tracks=tracks.json();assert tracks['chapter_id']==chapter['chapter_id']
        assert [p['asset_id'] for p in tracks['tracks']['picture']]==assets[12:]
        assert tracks['duration_us']==24_000_000
        body=dict(track_plan_id=tracks['track_plan_id'],chapter_id=chapter['chapter_id'],confirmed=True,overlays=[])
        assert client.post(base+'/track-drafts',json=body).status_code==401
        saved=client.post(base+'/track-drafts',headers=headers,json=body)
        assert saved.status_code==200,saved.text
        saved=saved.json();assert saved['content']['chapter_id']==chapter['chapter_id']
        assert client.post(base+'/track-drafts',headers=headers,json=body).json()==saved
        recall='/api/media/editorial/track-drafts/'+saved['draft_id']
        assert client.get(recall).status_code==401
        assert client.get(recall,headers=headers,params={'revision':saved['revision_id']}).json()==saved
        assert client.get(base+'/proposal',params={'chapter_id':'0'*64},headers=headers).status_code==409
        assert client.get(base+'/tracks',params={'chapter_id':'0'*64},headers=headers).status_code==409
        assert client.post(base+'/track-drafts',headers=headers,json=dict(body,chapter_id=report['chapters'][0]['chapter_id'])).status_code==409
        with native.r.db() as db:db.execute('UPDATE media_assets SET revision=? WHERE id=?',('r2',assets[0]))
        assert client.get(recall,headers=headers).status_code==409
        assert client.get(base+'/tracks',params=selector,headers=headers).status_code==409


def test_automatic_refinement_preserves_original_and_avoids_recursive_groups(native):
    key,assets=seed(native,count=16)
    production=native.production
    with native.r.db() as db:
        group=json.loads(db.execute('SELECT payload FROM contextual_relationships WHERE id=?',(key,)).fetchone()[0])
        narrow=production.relationship_ledger.save_context(db,{**group,'sources':group['sources'][:2]},'CNC controller')
        policy=json.loads(db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0])
        policy.update(enabled=True,semantic_enrichment=True)
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(json.dumps(policy),))
    assert production.replenish_project_demand()==0  # Timed evidence already exists; no acquisition demand.
    with native.r.db() as db:
        rows=db.execute("SELECT id,payload FROM contextual_relationships WHERE state='current' AND json_extract(payload,'$.automatic_refinement')=1").fetchall()
        assert len(rows)==1
        automatic,raw=rows[0];value=json.loads(raw)
        assert value['refines_group_id']==narrow and value['requires_review']
        assert len(value['sources'])==16
        assert db.execute('SELECT state FROM contextual_relationships WHERE id=?',(narrow,)).fetchone()[0]=='current'
        assert db.execute('SELECT count(*) FROM audio_chunks').fetchone()[0]==0
    with native.r.db() as db:
        before_updated=db.execute('SELECT updated FROM contextual_relationships WHERE id=?',(automatic,)).fetchone()[0]
    production._project_replenish_after=0;production._project_replenish_cursor=0
    production.replenish_project_demand()
    with native.r.db() as db:
        assert db.execute("SELECT count(*) FROM contextual_relationships WHERE json_extract(payload,'$.automatic_refinement')=1").fetchone()[0]==1
        assert db.execute('SELECT updated FROM contextual_relationships WHERE id=?',(automatic,)).fetchone()[0]==before_updated
        assert production.relationship_ledger.valid(db,value,policy)
    assert production.contextual_chapters(automatic)['planned_sources']==16


def test_expanded_broll_keeps_old_draft_and_supports_changed_revision(native):
    from bridge.production import TrackDraft
    key,assets=seed(native,count=13)
    production=native.production
    asset=assets[-1];receipt='cross-chapter-speech';node=receipt+':speech:0'
    segment=dict(start_us=1_000_000,end_us=2_320_000,text='CNC controller wiring cabinet')
    record=dict(id=receipt,asset_id=asset,revision='r1',state='completed',
        engine='apple_speech_on_device',cloud_used=False,segments=[segment])
    with native.r.db() as db:
        db.execute('INSERT INTO transcripts VALUES(?,?,?,?,?)',(receipt,asset,'r1','completed',json.dumps(record)))
        native.retrieval._write(db,node,asset,'r1','','L3','apple_photos',speech_payload(segment,receipt),None)
        hits=[dict(node_id='chapter-visual-'+str(i),asset_id=a,revision='r1') for i,a in enumerate(assets[:-1])]
        hits.append(dict(node_id=node,asset_id=asset,revision='r1'))
        group=contextual_candidates(db,{'text':{'matches':hits}},limit=13,query='CNC controller',discovery_type='project')
        key=production.relationship_ledger.save_context(db,group,'CNC controller')
    report=production.contextual_chapters(key)
    chapter=next(c for c in report['chapters'] if any(s['evidence_modality']=='speech' for s in c['plan']['scenes']))
    selector=dict(chapter_id=chapter['chapter_id'])
    legacy=production.contextual_tracks(key,**selector)
    assert not legacy['tracks']['broll_candidates']
    old=production.save_track_draft(key,TrackDraft(track_plan_id=legacy['track_plan_id'],confirmed=True,**selector))
    expanded=production.contextual_tracks(key,expanded_broll=True,**selector)
    assert expanded['tracks']['dialogue']==legacy['tracks']['dialogue']
    overlay=expanded['tracks']['broll_candidates'][0]
    assert overlay['asset_id']!=asset
    assert overlay['duration_us']==1_320_000
    assert overlay['observed_source_end_us']-overlay['observed_source_start_us']==6_000_000
    assert overlay['interval_basis']=='observed_interval' and len(overlay['shared_terms'])>=2
    assert expanded['track_plan_id']!=legacy['track_plan_id']
    body=dict(track_plan_id=expanded['track_plan_id'],expanded_broll=True,confirmed=True,**selector)
    initial=production.save_track_draft(key,TrackDraft(**body,overlays=[]))
    changed=production.save_track_draft(key,TrackDraft(**body,draft_id=initial['draft_id'],
        expected_revision=initial['revision_id']))
    assert changed['draft_id']==initial['draft_id'] and changed['parent_revision']==initial['revision_id']
    assert changed['content']['tracks']['broll']
    assert production.get_track_draft(initial['draft_id'],initial['revision_id'])==initial
    assert production.get_track_draft(changed['draft_id'],changed['revision_id'])==changed
    assert production.get_track_draft(old['draft_id'],old['revision_id'])==old
    assert production.contextual_tracks(key,**selector)==legacy

    # The existing orchestration must expose the qualified expanded plan,
    # while honoring decisions for visual sources outside the selected chapter.
    from bridge.creator_memory import CreatorMemory,Decision
    memory=CreatorMemory(native.r)
    profiled=production.contextual_chapters(key,'personal_story')
    selected=next(c for c in profiled['chapters'] if any(s['evidence_modality']=='speech' for s in c['plan']['scenes']))
    profiled_tracks=production.contextual_tracks(key,'personal_story',selected['chapter_id'],expanded_broll=True)
    overlay=profiled_tracks['tracks']['broll_candidates'][0]
    def brief_chapter():
        project=next(x for x in memory.review_brief('personal_story')['projects']
                     if x['relationship_id']==key)
        return next(c for c in project['chapters'] if c['chapter_id']==selected['chapter_id'])
    assert brief_chapter()['tracks']['tracks']['broll_candidates']
    memory.decide(Decision(source=dict(kind='asset',id=overlay['asset_id'],
        revision=overlay['revision']),choice='reuse_avoid',confirmed=True))
    gated=brief_chapter()
    assert gated['state']=='requires_reselection'
    assert overlay['evidence_id'] in gated['avoided_evidence_ids']
    assert not gated.get('tracks')

def test_retired_group_saved_track_is_recallable_but_not_executable(native):
    """Automatic group supersession must not erase owner-reviewed history."""
    from bridge.production import TrackDraft
    key,assets=seed(native,count=4)
    production=native.production
    plan=production.contextual_tracks(key)
    saved=production.save_track_draft(key,TrackDraft(track_plan_id=plan['track_plan_id'],confirmed=True,overlays=[]))
    assert production.get_track_draft(saved['draft_id'])==saved
    with native.r.db() as db:
        db.execute("UPDATE contextual_relationships SET state='superseded' WHERE id=?",(key,))
    recalled=production.get_track_draft(saved['draft_id'],saved['revision_id'],review_only=True)
    assert recalled['source_group_superseded'] is True
    assert recalled['content']==saved['content']
    assert not recalled['execution_authorized'] and not recalled['media_written']
    assert production.list_track_drafts(key)['drafts']==[recalled]
    with pytest.raises(ValueError,match='superseded'):
        production.get_track_draft(saved['draft_id'],saved['revision_id'])
    with pytest.raises(ValueError,match='superseded'):
        production.contextual_tracks(key)
    with pytest.raises(ValueError,match='superseded'):
        production.save_track_draft(key,TrackDraft(track_plan_id=plan['track_plan_id'],confirmed=True,overlays=[]))
    with native.r.db() as db:
        db.execute('UPDATE media_assets SET revision=? WHERE id=?',('changed-revision',assets[0]))
    with pytest.raises(ValueError,match='evidence changed'):
        production.get_track_draft(saved['draft_id'],saved['revision_id'],review_only=True)
    assert production.list_track_drafts(key)['drafts']==[]
