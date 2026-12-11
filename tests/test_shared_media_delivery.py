"""Shared media card delivery in the creative feed and library."""
import base64
import io
import os
from pathlib import Path
from urllib.parse import urlsplit
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from test_media_presentation import MediaPresentationTests

ROOT=Path(__file__).resolve().parents[1]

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
    cut=dict(cut_id='fixture',manifest=dict(title='Fixture cut',director_note='Review evidence',duration_us=7000000,producer='destination_review',beats=[beat]),source_states=['current_reference'],role_hypotheses=[])
    payloads={'/auth/operator/check':{},'/auth/status':dict(state='disconnected',enabled=False,message='Fixture'),
       '/api/media/interval-suggestions':dict(suggestions=[]),'/api/media/relationships':dict(relationships=[]),
       '/api/media/narratives':dict(narratives=[]),'/api/media/production-opportunities':dict(opportunities=[]),
       '/api/media/compositions':dict(compositions=[]),'/api/media/discoveries':dict(discoveries=[]),
       '/api/media/index/status':dict(analyzed_assets=1,discovered_assets=1,progressive=dict(policy=dict(enabled=True))),
       '/api/media/card-context':dict(assets=[asset]),'/api/media/cuts/feed':dict(cuts=[cut],next_offset=None)}
    calls=[]; errors=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        for width in [390,1440]:
            page=browser.new_page(viewport={'width':width,'height':900})
            page.on('pageerror',lambda e:errors.append(str(e)))
            def route(r):
                path=urlsplit(r.request.url).path
                calls.append((r.request.method,path))
                if path=='/':return r.fulfill(body=(ROOT/'blackbox-portable-dashboard.html').read_text(),content_type='text/html')
                if path.endswith('.js'):return r.fulfill(body='',content_type='application/javascript')
                if path.endswith('/thumbnail'):return r.fulfill(json=dict(state='ready',jpeg=poster,quality='retina'))
                return r.fulfill(json=payloads.get(path,dict(state='pending',frames=[])))
            page.route('**/*',route)
            page.goto('https://companion.test/')
            page.locator('#open-media-library').click()
            page.locator('#cut-channel').get_by_role('button',name='Discover Cuts').click()
            card=page.locator('.cut-source-card').first
            card.scroll_into_view_if_needed()
            expect(card.locator('.media-visual img')).to_be_visible()
            expect(card.get_by_role('button',name='Play original video: fixture.mov')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            assert not [x for x in calls if x[0]=='POST' and ('browser-previews' in x[1] or '/api/portal/sync' in x[1])]
            page.close()
        browser.close()
    assert not errors,errors
