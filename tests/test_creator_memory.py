"""Canonical creator memory persists evidence without inventing publication or usage."""
import json
import copy
import io
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from test_native_agents import native,reference
from bridge.creator_memory import CreatorMemory,Decision,Series,install,collect_youtube_history


def receipt():
    return dict(provider='youtube',account_url='https://www.youtube.com/@Cdaprod',channel_id='UC'+'a'*22,evidence_url='https://www.youtube.com/feeds/videos.xml?channel_id=UC'+'a'*22,observed_at='2026-12-11T12:00:00+00:00',coverage='recent_feed_only',publications=[dict(provider_id='abcdefghijk',url='https://www.youtube.com/watch?v=abcdefghijk',title='Synthetic workshop video',published_at='2025-12-10T12:00:00Z')])


def setup(native):
    owner=native.pair('Synthetic memory test')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    return CreatorMemory(native.r),owner,dict(kind='asset',id=asset,revision='r1')


def test_decision_series_and_source_lineage_survive_restart_and_staleness(native):
    memory,owner,ref=setup(native)
    with pytest.raises(ValueError):memory.decide(Decision(source=ref,choice='accepted',confirmed=False))
    accepted=memory.decide(Decision(source=ref,choice='accepted',note='Use opening explanation',confirmed=True))
    assert memory.decide(Decision(source=ref,choice='accepted',note='Use opening explanation',confirmed=True))==accepted
    with pytest.raises(ValueError):memory.decide(Decision(source=ref,choice='rejected',confirmed=True))
    rejected=memory.decide(Decision(source=ref,choice='rejected',expected_decision_id=accepted['decision_id'],confirmed=True))
    reverted=memory.decide(Decision(source=ref,choice='accepted',note='Use opening explanation',expected_decision_id=rejected['decision_id'],confirmed=True))
    assert reverted['decision_id']!=accepted['decision_id'] and reverted['parent_decision_id']==rejected['decision_id']
    series=memory.save_series(Series(title='Workshop progress',profile='personal_story',episodes=[ref],confirmed=True),{'personal_story'})
    assert not series['publication_verified']
    assert memory.save_series(Series(title='Workshop progress',profile='personal_story',episodes=[ref],confirmed=True),{'personal_story'})['revision_id']==series['revision_id']
    with pytest.raises(ValueError):memory.save_series(Series(title='Workshop progress',profile='personal_story',episodes=[],confirmed=True),{'personal_story'})
    updated=memory.save_series(Series(title='Workshop progress',profile='personal_story',episodes=[],expected_revision=series['revision_id'],confirmed=True),{'personal_story'})
    assert updated['revision_id']!=series['revision_id']
    restored=CreatorMemory(native.r).recall()
    assert restored['decisions'][0]['source_state']=='current'
    assert restored['publication_observations']==[] and not restored['network_accessed']
    with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(owner,))
    stale=memory.recall()['decisions'][0]
    assert stale['source_state']=='stale_or_unavailable' and stale['source'] is None and stale['note'] is None
    with pytest.raises(ValueError):memory.decide(Decision(source=ref,choice='accepted',confirmed=True))


def test_verified_observation_deduplication_and_explicit_source_usage(native):
    memory,_,ref=setup(native);observed=receipt()
    with pytest.raises(ValueError):memory.observe_publications(observed,False)
    first=memory.observe_publications(observed,True)
    assert memory.observe_publications(observed,True)==first
    snapshot=memory.recall();assert len(snapshot['publication_observations'])==1
    publication=snapshot['publication_observations'][0]
    assert publication['verification']=='official_public_feed_observation'
    assert not publication['source_lineage_verified'] and publication['source_lineage']==[]
    with pytest.raises(ValueError):memory.decide(Decision(source=ref,choice='used_in_publication',confirmed=True))
    used=memory.decide(Decision(source=ref,choice='used_in_publication',publication_id=publication['observation_id'],confirmed=True))
    assert used['publication_id']==publication['observation_id']
    assert not used['publication_authorized']
    assert used['usage_link_verification']=='operator_recorded_assertion_not_provider_lineage'
    changed=copy.deepcopy(observed);changed['channel_id']='UC'+'b'*22;changed['evidence_url']='https://www.youtube.com/feeds/videos.xml?channel_id='+changed['channel_id']
    with pytest.raises(ValueError,match='channel identity changed'):memory.observe_publications(changed,True)
    tampered=copy.deepcopy(observed);tampered['publications'][0]['url']='https://example.test/not-youtube'
    with pytest.raises(ValueError):memory.observe_publications(tampered,True)
    future=copy.deepcopy(observed);future['publications'][0]['published_at']='2099-01-01T00:00:00Z'
    with pytest.raises(ValueError):memory.observe_publications(future,True)
    with native.r.db() as db:
        db.execute("UPDATE creator_decisions SET payload=json_set(payload,'$.choice','rejected')")
    assert not memory.recall()['decisions']
    with pytest.raises(ValueError,match='integrity check'):
        memory.decide(Decision(source=ref,choice='rejected',confirmed=True))


def test_publication_context_recalls_only_current_explicit_usage(native):
    memory,owner,ref=setup(native)
    memory.observe_publications(receipt(),True)
    key=memory.recall()['publication_observations'][0]['observation_id']
    assert memory.publication_context(key)['operator_usage_links']==[]
    used=memory.decide(Decision(source=ref,choice='used_in_publication',publication_id=key,confirmed=True))
    context=CreatorMemory(native.r).publication_context(key)
    assert context['operator_usage_links']==[dict(decision_id=used['decision_id'],source=ref,
        usage_link_verification='operator_recorded_assertion_not_provider_lineage')]
    assert not context['source_lineage_verified'] and not context['ownership_verified']
    assert not context['operator_usage_links_truncated']
    rejected=memory.decide(Decision(source=ref,choice='reuse_avoid',expected_decision_id=used['decision_id'],confirmed=True))
    assert memory.publication_context(key)['operator_usage_links']==[]
    restored=memory.decide(Decision(source=ref,choice='used_in_publication',publication_id=key,
        expected_decision_id=rejected['decision_id'],confirmed=True))
    assert memory.publication_context(key)['operator_usage_links'][0]['decision_id']==restored['decision_id']
    with native.r.db() as db:
        db.execute("UPDATE creator_decisions SET payload=json_set(payload,'$.note','tampered') WHERE id=?",(restored['decision_id'],))
    assert memory.publication_context(key)['operator_usage_links']==[]
    # On a separate, valid linked decision, source authorization revocation also hides the link.
    with native.r.db() as db:
        db.execute('DELETE FROM creator_decisions WHERE id=?',(restored['decision_id'],))
    latest=memory.decide(Decision(source=ref,choice='used_in_publication',publication_id=key,
        expected_decision_id=rejected['decision_id'],confirmed=True))
    assert memory.publication_context(key)['operator_usage_links'][0]['decision_id']==latest['decision_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(owner,))
    assert memory.publication_context(key)['operator_usage_links']==[]


def test_official_feed_collector_checks_channel_and_does_not_fetch_media():
    # Route installation must not overwrite the provider HTTP Request class.
    install(FastAPI(),lambda req:None,lambda:None,lambda:{})
    record=receipt();channel=record['channel_id'];calls=[]
    metadata={'metadata':{'channelMetadataRenderer':{'externalId':channel,'vanityChannelUrl':'http://www.youtube.com/@Cdaprod'}}}
    xml='<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015"><entry><yt:videoId>abcdefghijk</yt:videoId><yt:channelId>'+channel+'</yt:channelId><title>Workshop progress</title><published>2025-12-10T12:00:00Z</published></entry></feed>'
    def opener(request,timeout):
        calls.append(request.full_url)
        reply=io.BytesIO(('var ytInitialData = '+json.dumps(metadata)+';' if len(calls)==1 else xml).encode());reply.url=request.full_url;return reply
    result=collect_youtube_history('https://www.youtube.com/@Cdaprod',opener)
    assert len(result['publications'])==1 and result['coverage']=='recent_feed_only'
    assert calls==['https://www.youtube.com/@Cdaprod/videos',record['evidence_url']]
    with pytest.raises(ValueError):collect_youtube_history('https://youtube.com/@somebodyelse',opener)
    metadata['metadata']['channelMetadataRenderer']['vanityChannelUrl']='https://www.youtube.com/@different'
    calls.clear()
    with pytest.raises(ValueError):collect_youtube_history('https://www.youtube.com/@Cdaprod',opener)


def test_owner_routes_no_store_and_confirmation(native,monkeypatch):
    import bridge.creator_memory as module
    memory,_,ref=setup(native);app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,auth,lambda:memory,lambda:{'personal_story'})
    monkeypatch.setattr(module,'collect_youtube_history',lambda _:receipt())
    c=TestClient(app);owner={'x-owner':'yes'};root='/api/media/editorial/memory'
    assert c.get(root).status_code==401
    assert c.get(root+'/review-brief?profile=personal_story').status_code==401
    assert c.get(root+'/review-brief?profile=unknown',headers={'x-owner':'yes'}).status_code==409
    brief=c.get(root+'/review-brief?profile=personal_story',headers={'x-owner':'yes'})
    assert brief.status_code==200 and brief.json()['projects']==[]
    assert brief.headers['cache-control']=='private, no-store'
    assert c.post(root+'/decisions',json=dict(source=ref,choice='accepted',confirmed=True)).status_code==401
    assert c.post(root+'/decisions',headers=owner,json=dict(source=ref,choice='accepted',confirmed=False)).status_code==409
    assert c.post(root+'/decisions',headers=owner,json=dict(source=ref,choice='accepted',confirmed=True)).status_code==200
    assert c.post(root+'/publications/youtube/import',headers=owner,json={'confirmed':False}).status_code==409
    assert c.post(root+'/publications/youtube/import',headers=owner,json={'confirmed':True}).status_code==200
    result=c.get(root,headers=owner)
    assert result.headers['cache-control']=='private, no-store'
    assert len(result.json()['publication_observations'])==1
    assert len(result.json()['decisions'])==1


def test_editorial_memory_mcp_tools_stay_off_shared_surface():
    import asyncio
    import bridge.companion as companion
    async def names(server):return {tool.name for tool in await server.list_tools()}
    expected={'recall_creator_decisions','record_editorial_decision','save_creator_series','import_public_youtube_history','import_public_facebook_observations','get_publication_source_context','plan_creator_review'}
    assert expected<=asyncio.run(names(companion.mcp))
    assert not expected&asyncio.run(names(companion.read_mcp))


def test_project_references_bind_current_plan_revision(native,monkeypatch):
    memory,_,_=setup(native)
    monkeypatch.setattr(native.production,'contextual_proposal',lambda _:dict(plan_id='c'*64))
    ref=dict(kind='project',id='b'*64,revision='c'*64)
    assert memory.decide(Decision(source=ref,choice='accepted',confirmed=True))['source']==ref
    with pytest.raises(ValueError,match='revision changed'):
        memory.decide(Decision(source=dict(ref,revision='d'*64),choice='accepted',confirmed=True))
    monkeypatch.setattr(native.production,'contextual_proposal',lambda _:dict(plan_id='e'*64))
    recalled=memory.recall()['decisions'][0]
    assert recalled['source_state']=='stale_or_unavailable' and recalled['source'] is None


def facebook_receipt():
    return dict(provider='facebook',account_url='https://www.facebook.com/davidacannan',channel_id='davidacannan',evidence_url='https://www.facebook.com/davidacannan',observed_at='2026-12-11T12:00:00+00:00',coverage='partial_public_browser',method='anonymous_public_browser',restriction='login_gate_after_public_observations',publications=[dict(provider_id='reel:1234567890123456',url='https://www.facebook.com/reel/1234567890123456/',kind='native_reel',audience='public',caption='Synthetic controller wiring',published_at=None,published_display=None,timestamp_timezone='unknown',duration_seconds=15,linked_youtube_ids=[])])


def test_facebook_partial_public_observations_keep_missing_dates_and_provider_identity(native):
    memory,_,_=setup(native)
    memory.observe_publications(receipt(),True)
    fb=facebook_receipt();first=memory.observe_publications(fb,True)
    assert first==memory.observe_publications(fb,True)
    state=memory.recall();assert state['publication_counts']=={'youtube':1,'facebook':1}
    item=next(p for p in state['publication_observations'] if p['provider']=='facebook')
    assert item['published_at'] is None and item['timestamp_timezone']=='unknown'
    assert not item['source_lineage_verified']
    result=memory.publication_context(item['observation_id'])
    assert not result['source_lineage_verified'] and not result['ownership_verified']
    for field,value in [('account_url','https://www.facebook.com/other'),('method','authenticated_private_browser')]:
        bad=copy.deepcopy(fb);bad[field]=value
        with pytest.raises(ValueError):memory.observe_publications(bad,True)
    for field,value in [('url','https://www.facebook.com/reel/9999999999999999/'),('audience','friends'),('published_at','2026-12-01T00:00:00Z')]:
        bad=copy.deepcopy(fb);bad['publications'][0][field]=value
        with pytest.raises(ValueError):memory.observe_publications(bad,True)
    # A shared link can correlate official publication IDs, never original source footage.
    share=copy.deepcopy(fb);share['publications']=[dict(provider_id='post:pfbidabcdefghijk',url='https://www.facebook.com/davidacannan/posts/pfbidabcdefghijk',kind='link_share',audience='public',linked_youtube_ids=['abcdefghijk'])]
    memory.observe_publications(share,True)
    item=next(p for p in memory.recall()['publication_observations'] if p.get('kind')=='link_share')
    context=memory.publication_context(item['observation_id'])
    assert len(context['related_publication_ids'])==1 and context['source_candidates']==[]


def test_bounded_review_orchestration_reuses_current_tracks_and_honors_decisions(native):
    from test_editorial_chapters import seed
    key,assets=seed(native,count=16)
    memory=CreatorMemory(native.r)
    brief=memory.review_brief('personal_story')
    assert brief==memory.review_brief('personal_story')
    assert brief['projects'][0]['relationship_id']==key
    assert len(brief['projects'][0]['chapters'])==2
    assert all(c['state']=='awaiting_speech_for_dialogue_edit' for c in brief['projects'][0]['chapters'])
    assert not brief['media_acquired'] and not brief['execution_authorized']
    gated=memory.review_brief('cdaprod_youtube_long_form')['projects'][0]
    assert gated['state']=='awaiting_destination_scope' and gated['excluded_scope_sources']==16
    assert gated['blockers'] and not gated['chapters']
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM creator_decisions').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM audio_chunks').fetchone()[0]==0
    memory.decide(Decision(source=dict(kind='asset',id=assets[0],revision='r1'),choice='reuse_avoid',confirmed=True))
    assert memory.review_brief('personal_story')['projects'][0]['chapters'][0]['state']=='requires_reselection'
    revision=native.production.contextual_proposal(key)['plan_id']
    memory.decide(Decision(source=dict(kind='project',id=key,revision=revision),choice='rejected',confirmed=True))
    assert memory.review_brief('personal_story')['projects']==[]
    for limit in (0,4,True):
        with pytest.raises(ValueError):memory.review_brief('personal_story',limit)
    with pytest.raises(ValueError):memory.review_brief('unknown')


def test_review_brief_retains_old_source_decisions_beyond_recall_window(native):
    from test_editorial_chapters import seed
    key,assets=seed(native,count=16)
    memory=CreatorMemory(native.r)
    avoided=dict(kind='asset',id=assets[0],revision='r1')
    unrelated=dict(kind='asset',id=assets[-1],revision='r1')
    memory.decide(Decision(source=avoided,choice='reuse_avoid',confirmed=True))
    parent=None
    for i in range(101):
        parent=memory.decide(Decision(source=unrelated,choice='accepted',note=str(i),
            expected_decision_id=parent,confirmed=True))['decision_id']
    assert all(d['source']!=avoided for d in memory.recall(100)['decisions'])
    assert memory.review_brief('personal_story')['projects'][0]['chapters'][0]['state']=='requires_reselection'
    revision=native.production.contextual_proposal(key)['plan_id']
    memory.decide(Decision(source=dict(kind='project',id=key,revision=revision),choice='rejected',confirmed=True))
    for i in range(101,202):
        parent=memory.decide(Decision(source=unrelated,choice='accepted',note=str(i),
            expected_decision_id=parent,confirmed=True))['decision_id']
    assert memory.review_brief('personal_story')['projects']==[]
