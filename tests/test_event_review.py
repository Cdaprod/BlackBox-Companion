from bridge.discovery_plans import event_review_manifest
from test_native_agents import native, reference


def fixture():
    sources=[dict(asset_id=str(i),revision='r1',capture_time_ms=i*60_000,duration_seconds=40)
             for i in range(51)]
    evidence={(s['asset_id'],'r1'):dict(start=5,end=35,description='Sampled evidence',id='e'+s['asset_id'],fingerprint='f')
              for s in sources if int(s['asset_id'])%2==0}
    return dict(sources=sources),evidence


def test_event_archive_preserves_all_51_recordings_without_render():
    group,evidence=fixture()
    plan=event_review_manifest(group,evidence,mode='archive')
    assert plan['membership_count']==plan['source_count']==51
    assert plan['duration_us']==51*40_000_000
    assert len(plan['chapters'])==5
    assert not plan['render_authorized'] and not plan['publishing_allowed']
    beats=[b for c in plan['chapters'] for b in c['beats']]
    assert [b['asset_id'] for b in beats]==[str(i) for i in range(51)]
    assert all(b['start_us']==0 and b['end_us']==40_000_000 for b in beats)
    assert not plan['audio_continuity_verified']


def test_highlights_sample_only_evidenced_intervals_across_event():
    group,evidence=fixture()
    plan=event_review_manifest(group,evidence)
    beats=[b for c in plan['chapters'] for b in c['beats']]
    assert len(beats)==12 and plan['duration_us']<=300_000_000
    assert beats[0]['asset_id']=='0' and beats[-1]['asset_id']=='50'
    assert all(b['start_us']==5_000_000 and b['end_us']==30_000_000 for b in beats)
    assert all((b['asset_id'],b['revision']) in evidence for b in beats)
    assert event_review_manifest(group,{})['chapters']==[]
    short=event_review_manifest(group,evidence,mode='short')
    assert short['source_count']==4 and short['duration_us']==60_000_000
    tiny={('0','r1'):dict(start=1,end=1.133333,description='Valid narrow sampled evidence')}
    assert event_review_manifest(group,tiny)['chapters']==[]
    assert event_review_manifest(group,tiny,mode='archive')['source_count']==51


def test_long_sources_partition_to_browser_review_budget_without_loss():
    group=dict(sources=[dict(asset_id='long',revision='r1',capture_time_ms=0,duration_seconds=8000)])
    plan=event_review_manifest(group,{},mode='archive')
    assert plan['duration_us']==8_000_000_000
    assert len(plan['chapters'])==3
    for c in plan['chapters']:
        assert sum((b['end_us']-b['start_us']+29_999_999)//30_000_000 for b in c['beats'])<=120
    beats=[b for c in plan['chapters'] for b in c['beats']]
    assert beats[0]['start_us']==0 and beats[-1]['end_us']==8_000_000_000
    assert all(a['end_us']==b['start_us'] for a,b in zip(beats,beats[1:]))


def test_event_workspace_shows_private_review_modes():
    import os
    from pathlib import Path
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright,expect
    group,evidence=fixture()
    event=dict(start_ms=group['sources'][0]['capture_time_ms'],sources=group['sources'],described_count=len(evidence),
               located_together_count=0,basis='Capture time candidate',short=event_review_manifest(group,evidence,mode='short'),highlights=event_review_manifest(group,evidence),
               archive=event_review_manifest(group,evidence,mode='archive'),
               audio=dict(state='observed',music_passages=[dict(asset_id='0',revision='r1',
                   start_us=5_000_000,end_us=8_000_000,requires_review=True,
                   complete_passage_verified=False,alignment_verified=False,
                   source_original_preserved=True,render_authorized=False)]))
    assets=[dict(asset_id=s['asset_id'],revision=s['revision'],source='apple_photos',media_type='video',filename='scene-'+s['asset_id']+'.mov',duration=40,context=dict(description='Fixture scene '+s['asset_id'])) for s in group['sources']]
    root=Path(__file__).resolve().parents[1]
    calls=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page(viewport={'width':390,'height':844})
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        def route(r):
            path=urlsplit(r.request.url).path
            calls.append((r.request.method,path))
            if path=='/':return r.fulfill(body=(root/'blackbox-portable-dashboard.html').read_text(),content_type='text/html')
            if path.endswith('.js'):return r.fulfill(body='',content_type='application/javascript')
            if path.endswith('/seed-discovery'):
                if r.request.method=='POST':
                    assert r.request.post_data_json['candidate_id']=='c'*64
                    return r.fulfill(json=dict(saved=True))
                interval=dict(asset_id='a'*64,revision='r1',start_us=0,end_us=1000000)
                return r.fulfill(json=dict(seed_asset_id='a'*64,seed_revision='r1',candidate_id='c'*64,
                    sources=[dict(asset_id='a'*64,scene_intervals=[interval]),dict(asset_id='b'*64,scene_intervals=[])],
                    scene_intervals=[interval],state='reviewable'))
            payload={'/auth/operator/check':{},'/auth/status':dict(state='disconnected',enabled=False,message='Fixture'),
                '/api/media/discoveries/capture-sessions':dict(sessions=[dict(start_ms=0,end_ms=3_000_000)]),
                '/api/media/discoveries/event-reviews':dict(events=[event]),'/api/media/card-context':dict(assets=assets),
                '/api/media/interval-suggestions':dict(suggestions=[]),'/api/media/relationships':dict(relationships=[]),
                '/api/media/narratives':dict(narratives=[]),'/api/media/discoveries':dict(discoveries=[]),
                '/api/media/compositions':dict(compositions=[]),'/api/media/index/status':dict(progressive=dict(policy=dict(enabled=True)))}
            return r.fulfill(json=payload.get(path,dict(state='pending',frames=[])))
        page.route('**/*',route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        page.get_by_text('Discovery tools & saved themes',exact=True).click()
        page.get_by_role('button',name='Discover events',exact=True).click()
        card=page.locator('#event-reviews .event-deliverable')
        expect(card).to_have_count(1)
        expect(card.get_by_text('51 video references',exact=False)).to_be_visible()
        card.get_by_text('Music review · 1 unverified intervals',exact=True).click()
        expect(card.get_by_text('Listening review required',exact=False)).to_be_visible()
        expect(card.get_by_text('Machine sound labels only.',exact=False)).to_be_visible()
        expect(card.locator('.scene-strip .scene-panel')).to_have_count(5)
        card.get_by_text('Full event review',exact=False).click()
        expect(card.get_by_role('button',name='Play full event')).to_be_visible()
        expect(card.locator('details').filter(has=page.get_by_text('Full event review',exact=False)).get_by_role('button',name='Play chapter')).to_have_count(5)
        card.locator('details').filter(has=page.get_by_text('Full event review',exact=False)).get_by_role('button',name='Explore scenes').first.click()
        expect(card.locator('.event-chapter .scene-strip .scene-panel')).to_have_count(12)
        page.locator('.asset-nav a[href="#asset-related-section"]').click()
        expect(page.locator('#asset-related-section #event-reviews')).to_be_visible()
        page.get_by_role('button',name='Find recent capture groups').click()
        expect(card).to_have_count(1)
        card.get_by_text('Explore event collection',exact=False).click()
        card.get_by_role('checkbox',name='Include recording 1 in review').check()
        expect(card.get_by_role('button',name='Review selected recordings')).to_be_enabled()
        card.get_by_role('button',name='Hide this candidate').click()
        expect(card).to_have_count(0)
        page.get_by_role('button',name='Restore hidden candidate').click()
        expect(card).to_have_count(1)
        page.evaluate("""() => {const c=window.CompanionLibraryHost.mediaAssetCard({asset_id:'a'.repeat(64),revision:'r1',source:'apple_photos',
            media_type:'video',filename:'Seed.mov',duration:10,context:{}});c.id='seed-fixture';document.body.append(c)}""")
        seed=page.locator('#seed-fixture')
        seed.get_by_role('button',name='Find related scenes').click()
        expect(seed.get_by_text('2 related recordings',exact=False)).to_be_visible()
        expect(seed.get_by_role('button',name='Review related sequence')).to_be_visible()
        seed.get_by_role('button',name='Save reviewed related group').click()
        expect(seed.get_by_text('Related group saved for private review.')).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        assert not [x for x in calls if x[0]=='POST' and ('browser-previews' in x[1] or '/api/portal/sync' in x[1])]
        assert not errors,errors
        browser.close()


def test_event_priority_requires_operator_and_is_bounded(native):
    import time
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from bridge.native_agents import Discovery
    from bridge.production import install
    from bridge.progressive import IndexingPolicy
    owner=native.pair('Mac')['agent_id']
    now=int(time.time()*1000)-3600000
    refs=reference().model_dump()['assets']
    rows=[dict(refs[0],local_identifier='event'+str(i),cloud_identifier='event'+str(i),creation_date_ms=now+i*60000) for i in range(20)]
    assets=native.discover(owner,Discovery(assets=rows))['assets']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,semantic_enrichment=True).model_dump_json(),))
        db.execute("INSERT INTO semantic_enrichment(asset_id,revision,state) VALUES(?,?,'stopped')",(assets[0]['asset_id'],'r1'))
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native.production,auth)
    query='?start_ms='+str(now-1000)+'&end_ms='+str(now+3600000)
    url='/api/media/discoveries/event-reviews'
    with TestClient(app) as c:
        h={'x-owner':'yes'}
        result=c.get(url+query,headers=h)
        assert result.status_code==200,result.text
        event=result.json()['events'][0]
        assert len(event['sources'])==20 and event['described_count']==0
        interest=url+'/'+event['event_id']+'/interest'+query
        assert c.post(interest).status_code==401
        first=c.post(interest,headers=h)
        assert first.status_code==200,first.text
        assert first.json()['priority_recorded']==12
        assert c.post(interest,headers=h).json()['priority_recorded']==7
        assert c.post(interest,headers=h).json()['priority_recorded']==0
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM intelligence_demand').fetchone()[0]==19
            assert not db.execute('SELECT 1 FROM intelligence_demand WHERE asset_id=?',(assets[0]['asset_id'],)).fetchone()
            assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
            db.execute("UPDATE media_agents SET revoked=1 WHERE id=?",(owner,))
        assert c.post(interest,headers=h).status_code==409
