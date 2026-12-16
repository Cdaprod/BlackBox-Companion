'''Regression: decoded resolution must not determine card or inspector CSS dimensions.'''
import base64
import io
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image
from playwright.sync_api import sync_playwright

HTML=Path(__file__).resolve().parents[1].joinpath('blackbox-portable-dashboard.html').read_text()
def jpeg(width,height):
    b=io.BytesIO()
    Image.new('RGB',(width,height),(80,150,100)).save(b,'JPEG')
    return base64.b64encode(b.getvalue()).decode()

geometry_only='--geometry-only' in sys.argv
with sync_playwright() as pw:
    browser=pw.chromium.launch(args=['--no-sandbox'],channel=os.getenv('COMPANION_BROWSER_CHANNEL') or None)
    sizes=[(320,2),(390,3),(430,3),(768,1),(1440,1)] if geometry_only else [(390,3),(1440,1)]
    for width,dpr in sizes:
        page=browser.new_page(viewport={'width':width,'height':900},device_scale_factor=dpr)
        errors=[]; requests=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        small=jpeg(96,54)
        large=jpeg(768,432)
        suggestions=[dict(asset_id='fixture'+str(i),clip_id='clip'+str(i),revision='r1',filename='fixture'+str(i)+'.mov',start=2,end=10,duration=16,stale=False,review_topic='tools',context=dict(description='Synthetic scene'),recommendation_basis=['Synthetic evidence']) for i in range(2)]
        payloads={'/auth/operator/check':{},'/auth/status':dict(state='disconnected',enabled=False,message='Synthetic'),'/api/media/interval-suggestions':dict(suggestions=suggestions),'/api/media/relationships':dict(relationships=[]),'/api/media/narratives':dict(narratives=[]),'/api/media/production-opportunities':dict(opportunities=[]),'/api/media/compositions':dict(compositions=[]),'/api/media/discoveries':dict(discoveries=[]),'/api/media/index/status':dict(analyzed_assets=2,discovered_assets=2,progressive=dict(policy=dict(enabled=True))),'/api/inventory':dict(total=2,sync_history=[],videos=[dict(filename='Small.mp4',thumbnail_url='data:image/jpeg;base64,'+small,description='Fixture',keywords=['test']),dict(filename='Large.mp4',thumbnail_url='data:image/jpeg;base64,'+large,description='Fixture',keywords=['test'])])}
        def route(r):
            path=urlparse(r.request.url).path; requests.append((r.request.method,path))
            if path=='/':return r.fulfill(status=200,content_type='text/html',body=HTML)
            if path.endswith('.js'):return r.fulfill(status=200,content_type='application/javascript',body='')
            if path.endswith('/storyboard'):
                data=dict(frames=[dict(seconds=2,jpeg=large),dict(seconds=4,jpeg=small)])
            elif path.endswith('/thumbnail'):
                is_small='fixture0' in path
                data=dict(state='ready',jpeg=small if is_small else large,quality='limited' if is_small else 'retina')
            else:data=payloads.get(path,dict(state='pending',frames=[]))
            return r.fulfill(status=200,content_type='application/json',body=json.dumps(data))
        page.route('**/*',route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        if geometry_only:
            cards=page.locator('#assets-suggestions article')
            cards.first.wait_for(state='visible')
            for mode in ('discoveries','asset-library'):
                page.locator('#view-assets').evaluate('(el,mode)=>el.dataset.assetMode=mode',mode)
                for i in range(2):
                    card=cards.nth(i)
                    card.scroll_into_view_if_needed()
                    image=card.locator('.media-visual img').first
                    image.wait_for(state='visible')
                    image.evaluate('el=>el.decode()')
                    # Long title fixture tests overlay bounds independently of source resolution.
                    card.locator('.media-body > strong').evaluate("el=>el.textContent='Long descriptive editorial title '.repeat(7)")
                    geometry=card.evaluate("""el=>{
                        const c=el.getBoundingClientRect(),v=el.querySelector('.media-visual').getBoundingClientRect(),
                              b=el.querySelector('.media-body').getBoundingClientRect();
                        return {cardWidth:c.width,cardHeight:c.height,mediaWidth:v.width,
                                mediaHeight:v.height,overlayHeight:b.height,
                                clearHeight:Math.max(0,b.top-v.top),
                                overflow:document.documentElement.scrollWidth>innerWidth};
                    }""")
                    assert geometry['mediaWidth']>=.90*geometry['cardWidth'],geometry
                    assert abs(geometry['mediaHeight']/geometry['mediaWidth']-9/16)<.02,geometry
                    assert image.evaluate('el=>Math.abs(el.getBoundingClientRect().height-el.parentElement.getBoundingClientRect().height)<2')
                    assert geometry['clearHeight']>=.50*geometry['mediaHeight'],geometry
                    assert not geometry['overflow'],geometry
                    if width==390:assert geometry['mediaWidth']>=280,geometry
                    card.locator('.composition-add').scroll_into_view_if_needed()
                    assert card.locator('.composition-add').is_visible()
                    print(json.dumps(dict(viewport=width,mode=mode,**geometry)),flush=True)
                if width<=620:
                    assert abs(cards.nth(0).bounding_box()['x']-cards.nth(1).bounding_box()['x'])<=1
            assert not errors,errors
            page.close()
            continue
        def verify_card(card,expected_width,sampled=False):
            card.scroll_into_view_if_needed()
            image=card.locator('.media-visual img').first
            image.evaluate('el=>el.decode()')
            assert image.evaluate('el=>el.naturalWidth')==expected_width
            assert image.evaluate('el=>el.getBoundingClientRect().width/el.parentElement.getBoundingClientRect().width')>=0.98
            assert image.evaluate('el=>el.getBoundingClientRect().height/el.parentElement.getBoundingClientRect().height')>=0.98
            assert image.evaluate('el=>getComputedStyle(el).objectFit')=='cover'
            card.locator('button[aria-label^="Open media inspector"]').click()
            modal=page.locator('dialog.immersive-inspector[open]')
            preview=modal.locator('.inspector-stage img')
            preview.evaluate('el=>el.decode()')
            assert preview.evaluate('el=>el.getBoundingClientRect().width/el.parentElement.getBoundingClientRect().width')>=0.98
            assert preview.evaluate('el=>getComputedStyle(el).objectFit')=='contain'
            if sampled:
                status=modal.locator('.inspector-playback-status')
                status.wait_for(state='visible')
                page.wait_for_function("document.querySelector('dialog[open] .inspector-playback-status').textContent.includes('not continuous video')")
                toggle=modal.get_by_role('button',name='Pause preview',exact=True)
                toggle.click()
                paused=preview.get_attribute('src')
                page.wait_for_timeout(800)
                assert preview.get_attribute('src')==paused
                modal.get_by_role('button',name='Play preview',exact=True).click()
                page.wait_for_function("(src)=>document.querySelector('dialog[open] .inspector-stage img').getAttribute('src')!==src",arg=paused)
            modal.get_by_role('button',name='Close',exact=True).click()
            assert page.locator('dialog.immersive-inspector[open]').count()==0
        for i,w in enumerate([96,768]):
            card=page.locator('#assets-suggestions article').nth(i)
            card.scroll_into_view_if_needed()
            card.locator('.media-visual img').first.wait_for(state='visible')
            verify_card(card,w,True)
        assert any(path.endswith('/storyboard') for method,path in requests)
        page.locator('[data-view="portfolio"]').first.click()
        page.locator('#inventory-search').click()
        for i,w in enumerate([96,768]):verify_card(page.locator('#inventory-results article').nth(i),w)
        assert not errors,errors
        print(f'{width}px DPR {dpr}: 96px and 768px source images fill Assets/Portfolio cards and expanded inspectors')
        page.close()
    browser.close()
