"""Actual MP4 browser playback against real isolated preview broker; no personal assets."""
import base64
import io
import json
import sys
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image
from playwright.sync_api import sync_playwright
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_media_presentation import MediaPresentationTests

media=Path(sys.argv[1]).read_bytes()
assert media[4:8]==b'ftyp'
fixture=MediaPresentationTests()
fixture.setUp()
try:
    aid,agent,auth=fixture.photo()
    c,h=fixture.c,fixture.h
    c.post('/api/media/agent/browser-previews/claim',headers=auth).raise_for_status()
    b=io.BytesIO();Image.new('RGB',(96,54),(10,110,170)).save(b,'JPEG')
    poster=base64.b64encode(b.getvalue()).decode()
    html=Path(__file__).resolve().parents[1].joinpath('blackbox-portable-dashboard.html').read_text()
    suggestion=dict(asset_id=aid,clip_id='fixture',revision='r1',filename='fixture.mov',start=2,end=6,duration=12,stale=False,review_topic='tools',context=dict(description='Synthetic scene'),recommendation_basis=['Fixture'])
    payloads={'/auth/operator/check':{},'/auth/status':dict(state='disconnected',enabled=False,message='Synthetic'),'/api/media/interval-suggestions':dict(suggestions=[suggestion]),'/api/media/relationships':dict(relationships=[]),'/api/media/narratives':dict(narratives=[]),'/api/media/production-opportunities':dict(opportunities=[]),'/api/media/compositions':dict(compositions=[]),'/api/media/discoveries':dict(discoveries=[]),'/api/media/index/status':dict(analyzed_assets=1,discovered_assets=1,progressive=dict(policy=dict(enabled=True)))}
    with sync_playwright() as pw:
        browser=pw.chromium.launch(args=['--no-sandbox'])
        for width,dpr in [(390,3),(1440,1)]:
            page=browser.new_page(viewport={'width':width,'height':900},device_scale_factor=dpr)
            requests=[];errors=[];sessions=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            def route(r):
                path=urlparse(r.request.url).path
                requests.append((r.request.method,path))
                if path=='/':return r.fulfill(status=200,content_type='text/html',body=html)
                if path.endswith('.js'):return r.fulfill(status=200,content_type='application/javascript',body='')
                if path.startswith('/api/media/browser-previews'):
                    headers=dict(h)
                    if 'range' in r.request.headers:headers['range']=r.request.headers['range']
                    kwargs={'headers':headers}
                    if r.request.method=='POST':kwargs['json']=r.request.post_data_json
                    reply=c.request(r.request.method,path,**kwargs)
                    if path=='/api/media/browser-previews' and r.request.method=='POST' and reply.status_code==200:
                        key=reply.json()['session_id'];sessions.append(key)
                        if reply.json()['state']=='ready':
                            return r.fulfill(status=reply.status_code,headers=dict(reply.headers),body=reply.content)
                        job=c.post('/api/media/agent/browser-previews/claim',headers=auth).json()['job']
                        assert job['session_id']==key
                        assert not job['network_allowed']
                        if width==390:
                            c.post('/api/media/agent/browser-previews/'+key+'/network-required',headers=auth).raise_for_status()
                            return r.fulfill(status=reply.status_code,headers=dict(reply.headers),body=reply.content)
                    if path.endswith('/allow-network') and reply.status_code==200:
                        key=reply.json()['session_id']
                        job=c.post('/api/media/agent/browser-previews/claim',headers=auth).json()['job']
                        assert job['session_id']==key and job['network_allowed']
                    if r.request.method=='POST' and reply.status_code==200 and (path.endswith('/allow-network') or path=='/api/media/browser-previews'):
                        for offset in range(0,len(media),512*1024):
                            data=media[offset:offset+512*1024]
                            delivery=c.post('/api/media/agent/browser-previews/'+key+'/chunk',headers=auth,json={'offset':offset,'data':base64.b64encode(data).decode(),'final':offset+len(data)==len(media)})
                            delivery.raise_for_status()
                    return r.fulfill(status=reply.status_code,headers=dict(reply.headers),body=reply.content)
                data=dict(state='ready',jpeg=poster,quality='limited') if path.endswith('/thumbnail') else payloads.get(path,dict(state='pending',frames=[]))
                return r.fulfill(status=200,content_type='application/json',body=json.dumps(data))
            page.route('**/*',route)
            page.goto('https://companion.test/')
            page.locator('#open-media-library').click()
            card=page.locator('#assets-suggestions article').first
            card.scroll_into_view_if_needed()
            card.locator('.media-visual img').wait_for(state='visible')
            assert not sessions,'passive browsing must not prepare video'
            card.locator('button[aria-label^="Open media inspector"]').click()
            assert page.locator('dialog[open] .media-body > strong').first.inner_text()=='Synthetic scene'
            assert page.locator('dialog[open] .semantic-source-name').inner_text()=='Source file: fixture.mov'
            assert page.locator('dialog[open] .semantic-source-name').evaluate("el=>!!(el.parentElement.querySelector('.story-timeline').compareDocumentPosition(el)&Node.DOCUMENT_POSITION_FOLLOWING)")
            if width==390:
                prompt=page.get_by_role('group',name='iCloud preview approval')
                prompt.wait_for(state='visible')
                assert not page.locator('dialog[open] video').count()
                assert not any(path.endswith('/allow-network') for method,path in requests)
                prompt.get_by_role('button',name='Allow once').click()
            video=page.locator('dialog[open] video')
            video.wait_for(state='visible',timeout=15000)
            page.wait_for_function("()=>{const v=document.querySelector('dialog[open] video');return v.readyState>=2&&!v.paused&&v.currentTime>0.2}",timeout=15000)
            assert video.evaluate('v=>v.muted&&v.playsInline&&v.loop&&!v.controls')
            assert video.evaluate('v=>v.videoWidth')==180
            assert page.locator('dialog[open] .inspector-footer strong').inner_text()=='Synthetic scene'
            scrub=page.locator('dialog[open] .story-scrubber')
            scrub.wait_for(state='visible')
            assert not scrub.is_disabled()
            assert scrub.evaluate("el=>el.parentElement.classList.contains('story-timeline-track')")
            page.get_by_role('button',name='Unmute',exact=True).click()
            assert not video.evaluate('v=>v.muted')
            page.get_by_role('button',name='Mute',exact=True).click()
            assert video.evaluate('v=>v.muted')
            assert float(scrub.get_attribute('min'))==2
            assert abs(float(scrub.get_attribute('max'))-6)<0.15
            video.evaluate('v=>v.pause()')
            scrub.evaluate("(el)=>{el.value='4.25';el.dispatchEvent(new Event('input',{bubbles:true}))}")
            page.wait_for_function("()=>{const v=document.querySelector('dialog[open] video');return !v.seeking&&Math.abs(v.currentTime-2.25)<0.15}")
            assert video.evaluate("""v=>{const a=v.getBoundingClientRect(),b=v.parentElement.getBoundingClientRect();return Math.abs(a.x+a.width/2-b.x-b.width/2)<1&&Math.abs(a.y+a.height/2-b.y-b.height/2)<1&&getComputedStyle(v).objectPosition==='50% 50%'}""")

            video.evaluate('v=>{v.pause();v.currentTime=2}')
            page.wait_for_function("()=>{const v=document.querySelector('dialog[open] video');return !v.seeking&&Math.abs(v.currentTime-2)<0.15}")
            page.locator('dialog[open]').get_by_role('button',name='Close',exact=True).click()
            page.wait_for_timeout(500)
            assert not fixture.n.browser_previews.sessions
            assert not errors,errors
            print(f'{width}px DPR {dpr}: genuine MP4 autoplay, seek, loop flag, explicit-open transfer, session cleanup, semantic-first details and conditional approval')
            page.close()
        browser.close()
finally:
    fixture.doCleanups()
