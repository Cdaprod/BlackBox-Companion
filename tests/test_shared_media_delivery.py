"""Shared media card delivery in the creative feed and library."""
import base64
import io
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from test_media_presentation import MediaPresentationTests

ROOT=Path(__file__).resolve().parents[1]

def assert_preview_request(actual, expected):
    import re
    actual=dict(actual)
    assert actual.pop('profile')=='standard'
    assert actual.pop('cache_only') is False
    assert re.fullmatch(r'[0-9a-f]{32}',actual.pop('qoe_session_id'))
    assert actual==expected

def test_sampled_poster_reused_by_grid_and_atlas():
    fixture=MediaPresentationTests()
    fixture.setUp()
    try:
        aid,agent,auth=fixture.photo()
        b=io.BytesIO()
        Image.new('RGB',(768,432),(80,100,120)).save(b,'JPEG')
        raw=b.getvalue()
        from types import SimpleNamespace
        fixture.n.perception.previews.put(aid,'r1',[SimpleNamespace(actual_seconds=2,jpeg=base64.b64encode(raw).decode())])
        response=fixture.c.get(fixture.poster_url(aid,'r1'),headers=fixture.h)
        assert response.status_code==200
        assert response.content==raw
        response=fixture.c.post('/api/media/library/atlas',headers=fixture.h,json={'size':128,'items':[{'asset_id':aid,'revision':'r1'}]})
        assert response.headers['x-atlas-ready']=='1'
        assert fixture.c.get(fixture.poster_url(aid,'old'),headers=fixture.h).status_code==409
        assert fixture.c.delete('/api/media/agents/'+agent,headers=fixture.h).status_code==200
        assert fixture.c.get(fixture.poster_url(aid,'r1'),headers=fixture.h).status_code==409
    finally:
        fixture.doCleanups()

def test_cut_cards_show_posters_and_play_controls_without_review_click():
    b=io.BytesIO()
    Image.new('RGB',(768,432),(80,100,120)).save(b,'JPEG')
    poster=base64.b64encode(b.getvalue()).decode()
    aid='a'*64
    asset=dict(asset_id=aid,revision='r1',source='apple_photos',media_type='video',filename='fixture.mov',duration=15,context=dict(description='Fixture recording'))
    beat=dict(asset_id=aid,revision='r1',filename='fixture.mov',start_us=1000000,end_us=8000000)
    cut=dict(cut_id='fixture',manifest=dict(title='Cdaprod YouTube long-form',director_note='A video showing a CNC control cabinet. Review evidence',duration_us=7000000,producer='destination_review',beats=[beat]),source_states=['current_reference'],role_hypotheses=[])
    second=dict(asset,asset_id='b'*64,filename='second.mov',duration=90,context=dict(description='Second fixture scene'))
    second_beat=dict(beat,asset_id=second['asset_id'],filename=second['filename'],start_us=61000000,end_us=68000000)
    cut['manifest']['beats'].append(second_beat)
    cut['manifest']['duration_us']=14000000
    cut['source_states'].append('current_reference')
    payloads={'/auth/operator/check':{},'/auth/status':dict(state='disconnected',enabled=False,message='Fixture'),
       '/api/media/interval-suggestions':dict(suggestions=[]),'/api/media/relationships':dict(relationships=[]),
       '/api/media/narratives':dict(narratives=[]),'/api/media/production-opportunities':dict(opportunities=[]),
       '/api/media/compositions':dict(compositions=[]),'/api/media/discoveries':dict(discoveries=[dict(name='Fixture sequence',evidence_basis='Shared concepts',sequence_basis='Proposed order',opportunity_id='fixture-plan',scene_intervals=[beat,second_beat],assets=[second,asset])]),
       '/api/media/index/status':dict(analyzed_assets=1,discovered_assets=1,progressive=dict(policy=dict(enabled=True))),
       '/api/media/card-context':dict(assets=[asset,second]),'/api/media/cuts/feed':dict(cuts=[cut],next_offset=None)}
    payloads['/api/media/cuts/shelf']=dict(cuts=[dict(cut,destination_match=dict(kind='cross_profile',
        original_profile='blackbox_stock',selected_profile='cdaprod_youtube_shorts',profile_version='1',
        matched_topics=['cnc'],within_preferred_duration=True))],next_offset=None)
    event_plan=dict(chapters=[dict(index=1,beats=[second_beat],duration_us=7000000)],duration_us=7000000,source_count=1)
    payloads['/api/media/discoveries/event-reviews']=dict(events=[dict(event_id='fixture-event',start_ms=1796947200000,
        sources=[dict(asset_id=second['asset_id'],capture_time_ms=1796947200000,duration_seconds=90)],
        described_count=1,highlight_eligible_count=1,located_together_count=0,basis='Fixture event evidence',
        archive=event_plan,highlights=event_plan)])
    calls=[]; previews=[]; errors=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        for width in [390,844,1440]:
            previews.clear();calls.clear()
            page=browser.new_page(viewport={'width':width,'height':900})
            page.on('pageerror',lambda e:errors.append(str(e)))
            def route(r):
                path=urlsplit(r.request.url).path
                calls.append((r.request.method,path))
                if path=='/':return r.fulfill(body=(ROOT/'blackbox-portable-dashboard.html').read_text(),content_type='text/html')
                if path.endswith('.js'):return r.fulfill(body='',content_type='application/javascript')
                if path.endswith('/thumbnail'):return r.fulfill(json=dict(state='ready',jpeg=poster,quality='retina'))
                if path.endswith('/preview-frames'):
                    seconds=3 if aid in path else 63
                    return r.fulfill(json=dict(frames=[dict(seconds=0,jpeg='outside-interval'),dict(seconds=seconds,jpeg=poster),dict(seconds=89,jpeg='outside-interval')]))
                if path=='/api/media/browser-previews' and r.request.method=='POST':
                    body=json.loads(r.request.post_data)
                    previews.append(body)
                    return r.fulfill(json=dict(**body,session_id='f'*48,state='unavailable',network_allowed=False,original_export=False))
                return r.fulfill(json=payloads.get(path,dict(state='pending',frames=[])))
            page.route('**/*',route)
            page.goto('https://companion.test/')
            page.locator('#open-media-library').click()
            page.locator('#view-assets .asset-nav a[href="#asset-discoveries"]').click()
            page.get_by_text('Discovery tools & saved themes',exact=True).click()
            page.get_by_text('Creative channel & saved Keeps',exact=True).click()
            page.locator('#cut-channel').get_by_role('button',name='Discover Cuts').click()
            card=page.locator('.cut-source-card').first
            card.scroll_into_view_if_needed()
            expect(card.locator('.media-visual img')).to_be_visible()
            expect(card.locator('.media-visual img')).to_have_attribute('data-source-seconds','3')
            expect(card.get_by_role('button',name='Play original video: fixture.mov')).to_be_visible()
            expect(page.locator('#cut-channel .cut-proposal>strong')).to_have_text('A CNC control cabinet')
            expect(page.locator('#cut-channel .cut-proposal').get_by_text('Destination: Cdaprod YouTube long-form',exact=True)).to_be_visible()
            strip=page.locator('#cut-channel .cut-proposal .scene-strip').first
            expect(strip.locator('.cut-source-card')).to_have_count(2)
            assert strip.evaluate("el=>getComputedStyle(el).display==='flex'")
            assert strip.evaluate("el=>{const a=el.children[0].getBoundingClientRect(),b=el.children[1].getBoundingClientRect();return b.x>a.x&&Math.abs(a.y-b.y)<2}")
            assert strip.locator('.scene-panel .scene-surface').nth(1).evaluate("el=>getComputedStyle(el).transform.startsWith('matrix3d')")
            assert strip.evaluate("el=>{const a=el.children[0].getBoundingClientRect(),b=el.children[1].getBoundingClientRect();return a.right>b.left&&Math.abs(a.width-b.width)<2}")
            expect(strip.locator('.scene-index').nth(0)).to_have_text('01 / 02')
            expect(strip.locator('.scene-index').nth(1)).to_have_text('02 / 02')
            expect(strip.locator('.scene-copy strong').nth(1)).to_have_text('Second fixture scene')
            expect(card.locator('.media-body')).not_to_be_visible()
            expect(card.locator('[data-scene-play]')).to_have_attribute('aria-label','Play original video: fixture.mov')
            if os.getenv('SCENE_REVIEW_CAPTURE') and width in [390,1440]:
                strip.screenshot(path='/tmp/scene-review-'+str(width)+'.png')
            details=page.locator('.cut-proposal .scene-details')
            expect(details).to_have_count(1)
            details.locator('summary').click()
            expect(details.get_by_text('Second fixture scene').first).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            assert not previews
            assert not [x for x in calls if x[0]=='POST' and '/api/portal/sync' in x[1]]
            second_card=strip.locator('.cut-source-card').nth(1)
            page.locator('#cut-channel .cut-proposal .scene-chooser').first.get_by_role('button',name='Emphasize scene 2').click()
            second_card.scroll_into_view_if_needed()
            expect(second_card.locator('.media-visual img')).to_have_attribute('data-source-seconds','63')
            second_card.get_by_role('button',name='Play original video: second.mov').click()
            expect(second_card.get_by_role('status')).to_contain_text('unavailable')
            assert_preview_request(previews[-1],dict(asset_id=second['asset_id'],revision='r1',start=61,end=68))
            page.locator('#view-assets .asset-nav a[href="#asset-workbench"]').click()
            plan=page.locator('#discovery-plans .scene-strip').first
            expect(plan.locator('.scene-preview')).to_have_count(2)
            expect(plan.locator('.scene-index').nth(1)).to_have_text('02 / 02')
            assert plan.evaluate("el=>{const a=el.children[0].getBoundingClientRect(),b=el.children[1].getBoundingClientRect();return a.right>b.left&&Math.abs(a.width-b.width)<2}")
            expect(plan.locator('.media-body').first).not_to_be_visible()
            expect(plan.locator('[data-scene-play]').first).to_have_attribute('aria-label','Play original video: fixture.mov')
            expect(plan.locator('.scene-copy strong').first).to_have_text('Fixture recording')
            plan_card=plan.locator('.scene-preview').nth(1)
            siblings=plan.evaluate("el=>[...el.parentElement.children].map(x=>x.className)")
            assert 'scene-chooser' in siblings,siblings
            plan.locator('..').get_by_role('button',name='Emphasize scene 2').click(timeout=5000)
            plan_card.scroll_into_view_if_needed()
            expect(plan_card.locator('.media-visual img')).to_have_attribute('data-source-seconds','63')
            plan_card.get_by_role('button',name='Play original video: second.mov').click()
            expect(plan_card.get_by_role('status')).to_contain_text('unavailable')
            assert_preview_request(previews[-1],dict(asset_id=second['asset_id'],revision='r1',start=61,end=68))
            page.locator('#view-assets .asset-nav a[href="#asset-discoveries"]').click()
            page.locator('#event-reviews').get_by_role('button',name='Discover events',exact=True).click()
            event_card=page.locator('#event-reviews .scene-preview').first
            event_card.scroll_into_view_if_needed()
            expect(event_card.locator('.media-visual img')).to_have_attribute('data-source-seconds','63')
            event_card.get_by_role('button',name='Play original video: second.mov').click()
            expect(event_card.get_by_role('status')).to_contain_text('unavailable')
            assert_preview_request(previews[-1],dict(asset_id=second['asset_id'],revision='r1',start=61,end=68))
            channel=page.locator('#cut-channel')
            channel.get_by_label('Creator destination').select_option('cdaprod_youtube_shorts')
            channel.get_by_role('button',name='My Keeps').click()
            expect(channel.get_by_text('Saved for blackbox_stock · adaptation required',exact=False)).to_be_visible()
            assert any(path=='/api/media/cuts/shelf' for _,path in calls)
            page.close()
        browser.close()
    assert not errors,errors


def test_projects_retrieve_and_recall_typed_multimodal_groups():
    """Project grouping uses saved speech evidence and exact cross-date intervals."""
    from urllib.parse import parse_qs
    image=io.BytesIO()
    Image.new('RGB',(768,432),(90,120,100)).save(image,'JPEG')
    poster=base64.b64encode(image.getvalue()).decode()
    assets=[dict(asset_id=c*64,revision='r1',source='apple_photos',media_type='video',filename=name,duration=90,
                 context=dict(description=description)) for c,name,description in [('a','explanation.mov','Controller explanation'),('b','wiring.mov','Cabinet wiring')]]
    intervals=[dict(asset_id=a['asset_id'],revision='r1',start_us=start,end_us=start+7000000,evidence_id='e'+str(i),evidence_modality='speech' if i==0 else 'visual') for i,(a,start) in enumerate(zip(assets,[61000000,21000000]))]
    intervals[1].update(end_us=24000000,interval_basis='sampled_frame_review_context',excerpt='CNC controller wiring diagram')
    speech='GRBL connects the controller to the stepper drivers. <script>unsafe()</script>'
    sources=[dict(asset_id=a['asset_id'],revision='r1',capture_time_ms=1700000000000+i*86400000*60,
                  evidence=[dict(record_id='e'+str(i),modality='speech' if i==0 else 'visual',channel='text',start_seconds=intervals[i]['start_us']/1000000 if i==0 else 22.5,
                                 end_seconds=intervals[i]['end_us']/1000000 if i==0 else 22.5,excerpt=speech if i==0 else 'Terminal blocks and wiring')],scene_intervals=[intervals[i]]) for i,a in enumerate(assets)]
    group=dict(kind='contextual_collection_candidate',discovery_type='project',title='CNC controller',title_basis='query_label',sources=sources,scene_intervals=intervals+[intervals[0]],
               modality_coverage=dict(speech_sources=1,visual_sources=1,multimodal_sources=0,source_count=2),basis='Current retrieved evidence',requires_review=True)
    extra=dict(asset_id='c'*64,revision='r1',source='apple_photos',media_type='video',filename='poster-only.mov',duration=90)
    extra_source=dict(asset_id=extra['asset_id'],revision='r1',capture_time_ms=1700000000000,
        evidence=[dict(record_id='poster',modality='visual',channel='text',start_seconds=None,end_seconds=None,excerpt='CNC cabinet poster')],scene_intervals=[])
    expanded=dict(group,sources=sources+[extra_source],original_group_id='saved-project',original_source_count=2,
        expansion_id='fixture-expansion',relationship_id=None,expansion=dict(selected_sources=3,timed_sources=2,membership_only_sources=1))
    dialogue=dict(intervals[0],timeline_start_us=0,duration_us=7000000,receipt_text=speech)
    overlay=dict(intervals[1],evidence_id='overlay',start_us=21000000,end_us=24000000,timeline_start_us=0,duration_us=3000000,supports_evidence_id='e0')
    track_plan=dict(track_plan_id='1'*64,profile=None,speech_available=True,tracks=dict(picture=[dialogue],dialogue=[dialogue],broll_candidates=[overlay]))
    saved_track={}
    from bridge.acquisition_policy import Policy
    acquisition=dict(epoch=0,policy=Policy().model_dump(),active=[],states={},daily_accounted_source_bytes=0)
    calls=[];errors=[]
    defaults={'/auth/operator/check':{},'/auth/status':dict(state='disconnected',enabled=False,message='Fixture'),'/api/media/card-context':dict(assets=list(reversed(assets+[extra]))),
              '/api/media/interval-suggestions':dict(suggestions=[]),'/api/media/relationships':dict(relationships=[]),'/api/media/narratives':dict(narratives=[]),
              '/api/media/production-opportunities':dict(opportunities=[]),'/api/media/compositions':dict(compositions=[]),'/api/media/discoveries':dict(discoveries=[]),
              '/api/media/index/status':dict(analyzed_assets=2,discovered_assets=2,progressive=dict(policy=dict(enabled=True)))}
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        for width in [390,1440]:
            saved_track.clear()
            page=browser.new_page(viewport=dict(width=width,height=900))
            page.on('pageerror',lambda error:errors.append(str(error)))
            def route(r):
                path=urlsplit(r.request.url).path;params=parse_qs(urlsplit(r.request.url).query)
                calls.append((r.request.method,path,params))
                if path=='/':return r.fulfill(body=(ROOT/'blackbox-portable-dashboard.html').read_text(),content_type='text/html')
                if path.endswith('.js'):return r.fulfill(body='',content_type='application/javascript')
                if path.endswith('/preview-frames'):return r.fulfill(json=dict(frames=[dict(seconds=0,jpeg='wrong-scene'),dict(seconds=63 if '/'+assets[0]['asset_id']+'/' in path else 23,jpeg=poster)]))
                if path in ['/api/media/discoveries/context','/api/media/relationships/context']:
                    if params.get('query')==['unrecorded project']:
                        return r.fulfill(json=dict(group,sources=[],relationship_id=None))
                    return r.fulfill(json=dict(group,discovery_type=params['discovery_type'][0],relationship_id='saved-project' if r.request.method=='POST' else None))
                if path=='/api/media/relationships/collections':
                    return r.fulfill(json=dict(relationships=[dict(group,discovery_type=params['discovery_type'][0],relationship_id='saved-project')]))
                if path=='/api/media/relationships/collections/saved-project/expand':
                    if r.request.method=='POST':
                        assert params['expansion_id']==['fixture-expansion']
                        return r.fulfill(json=dict(expanded,relationship_id='expanded-project'))
                    return r.fulfill(json=expanded)
                if path=='/api/media/relationships/collections/saved-project/productions':
                    return r.fulfill(json=dict(productions=[dict(title='CNC controller',profile='personal_story',duration_us=10_000_000,scene_count=2,state='saved_draft')]))
                if path=='/api/media/browser-previews' and r.request.method=='POST':
                    assert_preview_request(r.request.post_data_json,dict(asset_id=assets[0]['asset_id'],revision='r1',start=61,end=68))
                    return r.fulfill(status=409,json=dict(detail='Selected source unavailable in fixture'))
                if path=='/api/media/acquisition/policy':
                    if r.request.method=='POST':
                        body=r.request.post_data_json
                        assert body['confirmed'] is True and body['expected_epoch']==acquisition['epoch']
                        acquisition['policy']={k:body[k] for k in Policy.model_fields}
                        acquisition['epoch']+=1
                    return r.fulfill(json=acquisition)
                if path=='/api/media/relationships/collections/saved-project/chapters':
                    return r.fulfill(json=dict(chapter_count=2,scene_count=4,unplanned_sources=0,boundary_basis='Complete source passages',output_kind='private_composition_review',chapters=[dict(chapter_id=str(i)*64,index=i,plan=dict(title='CNC chapter '+str(i),scenes=intervals,sequence_basis='Capture order',draft_available=True)) for i in (4,5)]))
                if path=='/api/media/relationships/collections/saved-project/tracks':
                    return r.fulfill(json=dict(track_plan,**({'chapter_id':params['chapter_id'][0]} if 'chapter_id' in params else {})))
                if path=='/api/media/relationships/collections/saved-project/track-drafts':
                    if r.request.method=='POST':
                        body=r.request.post_data_json
                        assert body['confirmed'] is True and body['track_plan_id']=='1'*64
                        assert body['overlays']==[dict(evidence_id='overlay',timeline_start_us=2000000)]
                        if saved_track:assert body['expected_revision']==saved_track['revision_id']
                        saved_track.update(draft_id='2'*64,revision_id='3'*64,content=dict(profile=None,track_plan_id='1'*64,tracks=dict(broll=[dict(overlay,timeline_start_us=2000000)])))
                        return r.fulfill(json=saved_track)
                    return r.fulfill(json=dict(drafts=[saved_track] if saved_track else []))
                if path=='/api/media/editorial/track-drafts/'+'2'*64:
                    assert params.get('revision')==[saved_track['revision_id']]
                    return r.fulfill(json=saved_track)
                if path=='/api/media/relationships/collections/saved-project/proposal':
                    if params.get('profile')==['blackbox_stock']:
                        return r.fulfill(json=dict(plan_id='stock-fixture',draft_available=False,scenes=[],duration_us=0,speech_sources=0,sequence_basis='Independent stock intervals',output_kind='independent_stock_candidates',excluded_scope_sources=2))
                    return r.fulfill(json=dict(plan_id='fixture-plan',draft_available=True,scenes=intervals,duration_us=10_000_000,speech_sources=1,sequence_basis='Capture order'))
                if path=='/api/media/relationships/collections/saved-project/draft':
                    return r.fulfill(json=dict(revision_id='fixture-revision',media_written=False,render_authorized=False))

                return r.fulfill(json=defaults.get(path,dict(state='pending',frames=[])))
            page.route('**/*',route)
            page.goto('https://companion.test/')
            page.locator('#open-media-library').click()
            page.locator('#view-assets .asset-nav a[href="#asset-workbench"]').click()
            controls=page.locator('#acquisition-policy')
            controls.locator('summary').click()
            expect(controls.get_by_role('status')).to_contain_text('Epoch')
            controls.get_by_label('Authorized',exact=True).check()
            controls.get_by_label('Paused',exact=True).uncheck()
            controls.get_by_role('button',name='Save authorized acquisition policy',exact=True).click()
            expect(controls.get_by_role('status')).to_contain_text('Authorized')
            controls.get_by_role('button',name='Pause acquisition',exact=True).click()
            expect(controls.get_by_role('status')).to_contain_text('Paused')
            controls.get_by_role('button',name='Revoke acquisition',exact=True).click()
            expect(controls.get_by_role('status')).to_contain_text('Revoked')
            controls.locator('summary').click()
            page.get_by_text('Find related sources for a project',exact=True).click()
            panel=page.locator('#contextual-discoveries')
            expect(panel.get_by_label('Discovery type').locator('option')).to_have_count(5)
            expect(panel.get_by_text('CNC controller',exact=True)).to_be_visible()
            panel.get_by_label('Project or topic to discover').fill('CNC controller')
            panel.get_by_role('button',name='Find related recordings',exact=True).click()
            expect(panel.locator(':scope > p[role=status]')).to_contain_text('Reviewable candidate group')
            expect(panel.get_by_text('project candidate · 2 sources · 1 with speech · 1 with visual evidence · 0 with both')).to_be_visible()
            strip=panel.locator('.scene-strip')
            expect(strip.locator('.scene-preview')).to_have_count(2)
            assert panel.locator('.scene-deliverable').evaluate('el=>el.getBoundingClientRect().width>el.parentElement.getBoundingClientRect().width*.95')
            expect(strip.locator('.scene-copy strong').first).to_have_text('Controller explanation')
            expect(strip.locator('.scene-copy strong').nth(1)).to_have_text('CNC controller wiring diagram')
            expect(strip.locator('.scene-copy small').nth(1)).to_contain_text('sampled-frame review window')
            strip.locator('.scene-preview').nth(1).evaluate('(card,asset)=>card.updateContext({...asset,context:{description:"Unrelated whole-asset context refreshed"}})',assets[1])
            expect(strip.locator('.scene-copy strong').nth(1)).to_have_text('CNC controller wiring diagram')
            expect(panel.get_by_text('Sampled visual frames support nearby review windows.',exact=False)).to_be_visible()
            strip.locator('.scene-preview').first.scroll_into_view_if_needed()
            expect(strip.locator('.scene-preview img').first).to_have_attribute('data-source-seconds','63')
            evidence=panel.locator('.scene-details').last
            evidence.locator('summary').click()
            expect(evidence.locator('blockquote')).to_have_text(speech)
            expect(evidence.get_by_text('Recorded speech · 61.00s–68.00s',exact=True)).to_be_visible()
            expect(evidence.get_by_text('Visual sampled frame · 22.50s',exact=True)).to_be_visible()
            assert evidence.locator('script').count()==0
            if os.getenv('SCENE_REVIEW_CAPTURE'):
                panel.screenshot(path='/tmp/scene-review-'+str(width)+'.png')
            panel.get_by_role('button',name='Save discovered group',exact=True).click()
            expect(panel.locator(':scope > p[role=status]')).to_contain_text('Saved current group')
            panel.get_by_role('button',name='Review all chapters',exact=True).click()
            expect(panel.get_by_text('CNC chapter 4',exact=True)).to_be_visible()
            expect(panel.get_by_text('CNC chapter 5',exact=True)).to_be_visible()
            panel.get_by_role('button',name='Edit chapter tracks',exact=True).nth(1).click()
            expect(panel.locator('.editorial-track-editor').get_by_role('status')).to_contain_text('Speech-backed')
            assert any(path.endswith('/tracks') and params.get('chapter_id')==['5'*64] for _,path,params in calls)
            panel.get_by_role('button',name='Edit picture & dialogue tracks',exact=True).click()
            editor=panel.locator('.editorial-track-editor')
            expect(editor.get_by_text('Dialogue — original recorded passages',exact=True)).to_be_visible()
            expect(editor.get_by_text(speech,exact=False)).to_be_visible()
            save_tracks=editor.get_by_role('button',name='Save multitrack revision',exact=True)
            expect(save_tracks).to_be_disabled()
            editor.get_by_role('button',name='Review dialogue source',exact=True).click()
            expect(page.locator('dialog').get_by_role('status')).to_contain_text('Selected source unavailable in fixture')
            page.locator('dialog').get_by_role('button',name='Close',exact=True).click()
            start=editor.get_by_label('B-roll start seconds overlay')
            start.fill('6')
            editor.get_by_label('I reviewed this multitrack edit').check()
            expect(save_tracks).to_be_disabled()
            start.fill('2')
            expect(editor.get_by_label('I reviewed this multitrack edit')).not_to_be_checked()
            editor.get_by_label('I reviewed this multitrack edit').check()
            save_tracks.click()
            expect(editor.get_by_role('status')).to_contain_text('Saved immutable multitrack revision')
            editor.get_by_role('button',name='Recall multitrack drafts',exact=True).click()
            editor.get_by_role('button',name='Load revision '+'3'*12,exact=True).click()
            expect(editor.get_by_role('status')).to_contain_text('Loaded immutable revision')
            expect(start).to_have_value('2')
            editor.get_by_label('I reviewed this multitrack edit').check()
            save_tracks.click()
            expect(editor.get_by_role('status')).to_contain_text('Saved immutable multitrack revision')
            saved_track['source_group_superseded']=True
            saved_track['content']['tracks'].update(picture=track_plan['tracks']['picture'],dialogue=track_plan['tracks']['dialogue'])
            before=len(calls)
            editor.get_by_role('button',name='Recall multitrack drafts',exact=True).click()
            editor.get_by_role('button',name='Load revision '+'3'*12,exact=True).click()
            expect(editor.get_by_role('status')).to_contain_text('Archived immutable revision')
            expect(editor.get_by_role('heading',name='B-roll — saved overlays')).to_be_visible()
            expect(editor.get_by_role('heading',name='Dialogue — original recorded passages')).to_be_visible()
            expect(editor.get_by_label('I reviewed this multitrack edit')).to_be_disabled()
            expect(save_tracks).to_be_disabled()
            assert not any(path.endswith('/tracks') or 'render-plan' in path or method=='POST' for method,path,params in calls[before:])
            saved_track.pop('source_group_superseded')
            editor.get_by_role('button',name='Reload current tracks',exact=True).click()
            expect(editor.get_by_role('status')).to_contain_text('Speech-backed track plan ready')
            expect(editor.get_by_label('I reviewed this multitrack edit')).to_be_enabled()
            if os.getenv('TRACK_REVIEW_CAPTURE'):editor.screenshot(path='/tmp/editorial-tracks-'+str(width)+'.png')
            editor.evaluate('(el)=>el.remove()')
            panel.get_by_role('button',name='Plan review composition',exact=True).click()
            expect(panel.get_by_text('Proposed composition ·',exact=False)).to_be_visible()
            expect(panel.locator('.scene-strip').last.locator('.scene-preview')).to_have_count(2)
            assert not any(method=='POST' and path.endswith('/draft') for method,path,params in calls if params.get('plan_id')==['fixture-plan']) or width==1440
            panel.get_by_role('button',name='Save composition draft',exact=True).click()
            expect(panel.get_by_text('Composition draft saved in Production.',exact=False)).to_be_visible()
            panel.get_by_role('button',name='Recall saved productions',exact=True).click()
            expect(panel.get_by_text('Saved draft (publication not established)',exact=False)).to_be_visible()
            panel.get_by_label('Editorial destination').select_option('blackbox_stock')
            panel.get_by_role('button',name='Plan review composition',exact=True).click()
            expect(panel.get_by_text('Independent stock candidates · 0',exact=True)).to_be_visible()
            expect(panel.get_by_text('2 sources excluded: commercial-candidate scope required.',exact=False)).to_be_visible()
            expect(panel.get_by_role('button',name='Save composition draft',exact=True)).to_have_count(0)


            panel.get_by_role('button',name='Find more recordings',exact=True).click()
            expect(panel.locator(':scope > p[role=status]')).to_contain_text('Expanded from 2 to 3 candidate recordings')
            expect(panel.get_by_text('3 distinct recordings · 2 with timed evidence · 1 need timeline enrichment.',exact=False)).to_be_visible()
            expect(panel.locator('.scene-preview')).to_have_count(2)
            panel.locator('.scene-details').last.locator('summary').click()
            expect(panel.get_by_text('Membership evidence · no supported timeline interval',exact=True)).to_be_visible()
            panel.get_by_role('button',name='Save expanded project',exact=True).click()
            expect(panel.locator(':scope > p[role=status]')).to_contain_text('Saved expanded project; original group retained.')
            panel.get_by_label('Discovery type').select_option('tutorial')
            expect(panel.locator(':scope > p[role=status]')).to_contain_text('1 saved tutorial groups')
            expect(panel.get_by_text('tutorial candidate · 2 sources · 1 with speech · 1 with visual evidence · 0 with both')).to_be_visible()
            panel.get_by_label('Project or topic to discover').fill('unrecorded project')
            panel.get_by_role('button',name='Find related recordings',exact=True).click()
            expect(panel.locator(':scope > p[role=status]')).to_contain_text('No supported recordings found')
            expect(panel.get_by_text('No supported recordings found for this query in current evidence.',exact=False)).to_be_visible()
            expect(panel.locator('.scene-preview')).to_have_count(0)
            expect(panel.get_by_role('button',name='Save discovered group',exact=True)).to_be_disabled()
            expect(panel.get_by_role('button',name='Review retrieved sequence',exact=True)).to_have_count(0)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            page.close()
        browser.close()
    assert any(method=='POST' and path=='/api/media/relationships/context' and params.get('discovery_type')==['project'] for method,path,params in calls)
    assert not any(method=='POST' and ('preview-frames' in path or 'portal' in path) for method,path,params in calls)
    assert sum(method=='POST' and path=='/api/media/browser-previews' for method,path,params in calls)==2
    assert not errors,errors
