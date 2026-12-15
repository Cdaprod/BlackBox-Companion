"""Spatial explorer browser contract: all media is synthetic, no native or cloud access.
Set SPATIAL_TEST_REF to an exact Git commit to run against that snapshot without
changing the shared worktree. Optional COMPANION_BROWSER_CHANNEL selects Chrome.
"""
import base64
import io
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image
from playwright.sync_api import sync_playwright

root=Path.cwd() if os.getenv('SPATIAL_TEST_REF') else Path(__file__).resolve().parents[1]
ref=os.getenv('SPATIAL_TEST_REF')
html=subprocess.check_output(['git','show',ref+':blackbox-portable-dashboard.html'],cwd=root,text=True) if ref else (root/'blackbox-portable-dashboard.html').read_text()
# Optional photographic review uses local public/system posters only; never fetch originals.
photo_dir=os.getenv("SPATIAL_PHOTO_DIR")
def jpeg(color):
    if photo_dir:
        index=[(220,20,20),(20,220,20),(20,20,220)].index(color)
        return base64.b64encode(Path(photo_dir,f"{index}.jpg").read_bytes()).decode()
    buf=io.BytesIO()
    Image.new('RGB',(96,54),color).save(buf,'JPEG',quality=95)
    return base64.b64encode(buf.getvalue()).decode()
frames=[dict(seconds=t,jpeg=jpeg(color)) for t,color in [(2,(220,20,20)),(4,(20,220,20)),(8,(20,20,220))]]
assets=[dict(asset_id='fixture'+str(i),revision='r1',filename='fixture'+str(i)+'.mov',source='apple_photos',media_type='video',duration=10,context=dict(description='Synthetic scene '+str(i))) for i in range(3 if photo_dir else 2)]
suggestions=[dict(asset_id=a['asset_id'],clip_id='clip'+str(i),revision='r1',filename=a['filename'],start=2,end=9,duration=10,stale=False,review_topic='tools',context=a['context'],recommendation_basis=['Synthetic evidence']) for i,a in enumerate(assets)]
relationship=dict(relationship_id='fixture-group',shared_concepts=['tools'],assets=assets,sources=[dict(selection_id='clip0'),dict(selection_id='clip1')])
payloads={'/auth/operator/check':{},'/auth/status':dict(state='disconnected',enabled=False,message='Synthetic'),'/api/media/interval-suggestions':dict(suggestions=suggestions),'/api/media/relationships':dict(relationships=[relationship]),'/api/media/narratives':dict(narratives=[dict(asset=assets[0],excerpt='Synthetic dialogue',basis='Speech evidence',segments=[dict(start_us=1000000,end_us=3000000,text='First words',provenance='machine_transcript'),dict(start_us=3000000,end_us=6000000,text='Second words',provenance='machine_transcript'),dict(start_us=6000000,end_us=9000000,text='Third words',provenance='machine_transcript'),dict(start_us=-1,end_us=9999999,text='Invalid span',provenance='machine_transcript')])]),'/api/media/production-opportunities':dict(opportunities=[]),'/api/media/compositions':dict(compositions=[]),'/api/media/discoveries':dict(discoveries=[]),'/api/media/index/status':dict(analyzed_assets=2,discovered_assets=2,progressive=dict(policy=dict(enabled=True))),'/api/media/card-context':dict(assets=assets),'/api/inventory':dict(total=0,sync_history=[],videos=[])}
with sync_playwright() as pw:
    browser=pw.chromium.launch(args=['--no-sandbox'],channel=os.getenv('COMPANION_BROWSER_CHANNEL') or None)
    for width,reduced in ([(320,'no-preference'),(390,'no-preference'),(430,'no-preference'),(768,'no-preference'),(1440,'no-preference')] if photo_dir else [(390,'no-preference'),(1440,'no-preference'),(390,'reduce')]):
        page=browser.new_page(viewport={'width':width,'height':900},reduced_motion=reduced,has_touch=width<500)
        errors=[]; requests=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        def route(r):
            p=urlparse(r.request.url).path
            requests.append((r.request.method,p))
            if p=='/':return r.fulfill(status=200,content_type='text/html',body=html)
            if p.endswith('.js'):return r.fulfill(status=200,content_type='application/javascript',body='')
            if p.endswith('/storyboard') or p.endswith('/preview-frames'):
                index=next((i for i in range(len(assets)) if 'fixture'+str(i) in p),0)
                samples=[dict(seconds=f['seconds'],jpeg=frames[(i+index)%3]['jpeg']) for i,f in enumerate(frames)] if photo_dir else frames
                data=dict(frames=samples)
            elif p.endswith('/thumbnail'):data=dict(state='pending',retry_after=30)
            else:data=payloads.get(p,dict(state='pending',frames=[]))
            return r.fulfill(status=200,content_type='application/json',body=json.dumps(data))
        page.route('**/*',route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        first=page.locator('#assets-suggestions article.immersive-card').first
        first.scroll_into_view_if_needed()
        first.locator('.spatial-sample-control').wait_for(state='visible')
        request_start=len(requests)
        first.locator('.spatial-sample-control').focus()
        t0=page.evaluate('performance.now()')
        first.locator('.spatial-sample-control').press('Space')
        page.wait_for_function("document.querySelector('#assets-suggestions .spatial-sprite:not([hidden])')")
        atlas_ready_ms=round(page.evaluate('performance.now()')-t0,1)
        sprite=first.locator('.spatial-sprite')
        sheet=sprite.evaluate("""el=>({width:el.width,height:el.height,colors:[0,1,2].map(i=>[...el.getContext('2d').getImageData(Math.floor((i+.5)*el.width/3),Math.floor(el.height/2),1,1).data])})""")
        assert sheet['width']==720 and sheet['height']<=360,sheet
        if not photo_dir:assert [max(range(3),key=lambda j:p[j]) for p in sheet['colors']]==[0,1,2],sheet
        page.wait_for_function("document.querySelector('#assets-suggestions .spatial-sprite')?.style.getPropertyValue('--sprite-offset').startsWith('-66.666')")
        assert first.locator('.media-visual img').get_attribute('data-source-seconds')=='8'
        assert first.locator('.spatial-filmstrip').count()==1
        assert first.locator('.spatial-sample-marks').evaluate("el=>el.style.getPropertyValue('--filmstrip-playhead').startsWith('83.333')")
        first.locator('.spatial-sample-control').press('Space')
        assert first.locator('.spatial-sprite').count()==0
        assert first.get_attribute('data-preview-motion')=='idle'
        assert not [r for r in requests[request_start:] if r[0]=='POST'],requests[request_start:]
        # Exercise the real atlas with more source samples than its six-frame budget.
        if not photo_dir:
            many=[dict(seconds=2+i*.6,jpeg=frames[i%3]['jpeg']) for i in range(10)]
            first.evaluate('(el,items)=>el.setPreviewFrames(items)',many)
            first.locator('.spatial-sample-control').press('Space')
            page.wait_for_function("document.querySelector('#assets-suggestions .spatial-sprite')?.width===1440")
            page.wait_for_function("document.querySelector('#assets-suggestions .spatial-sprite')?.style.getPropertyValue('--sprite-offset').startsWith('-83.333')")
            assert abs(float(first.locator('.media-visual img').get_attribute('data-source-seconds'))-7.4)<.00001
            first.locator('.spatial-sample-control').press('Space')
            first.evaluate('(el,items)=>el.setPreviewFrames(items)',frames)
        # Actual related renderer; no new inference is requested by the review controls.
        strip=page.locator('#assets-related .scene-strip').first
        strip.scroll_into_view_if_needed()
        cards=strip.locator('.immersive-card')
        assert cards.count()==len(assets)
        page.locator('#assets-related .scene-chooser').first.get_by_role('button',name='Emphasize scene 2').click()
        assert cards.nth(1).get_attribute('aria-current')=='true'
        assert cards.nth(1).get_attribute('data-preview-motion')=='idle'
        for i in range(len(assets)):
            cards.nth(i).scroll_into_view_if_needed()
            cards.nth(i).locator('.spatial-sample-control').wait_for(state='visible')
        # Return the first scene to the shelf viewport before starting.
        cards.first.scroll_into_view_if_needed()
        controls=page.locator('#assets-related .spatial-sequence-tools').first
        review=controls.get_by_role('button',name='Review sampled scenes')
        review.scroll_into_view_if_needed()
        page.evaluate("""()=>{window.spatialPerf=[];let prev=performance.now();const tick=t=>{window.spatialPerf.push(t-prev);prev=t;if(window.spatialPerf.length<300)requestAnimationFrame(tick)};requestAnimationFrame(tick)}""")
        idle=page.evaluate("""()=>new Promise(resolve=>{let times=[],prev=performance.now();function tick(t){times.push(t-prev);prev=t;if(times.length<40)requestAnimationFrame(tick);else resolve(times.slice(1).sort((a,b)=>a-b))}requestAnimationFrame(tick)})""")
        print(json.dumps(dict(viewport=width,idle_raf_p95_ms=idle[int((len(idle)-1)*.95)])),flush=True)
        page.evaluate("window.spatialPerf=[]")
        review.click()
        page.wait_for_function("document.querySelector('#assets-related .scene-panel[data-spatial-state=active]')===document.querySelector('#assets-related .scene-panel')")
        first_x=cards.first.evaluate('el=>el.offsetLeft')
        page.wait_for_function("document.querySelectorAll('#assets-related .scene-panel')[1]?.dataset.spatialState==='active'",timeout=6000)
        assert cards.first.evaluate('el=>el.offsetLeft')==first_x
        assert cards.first.get_attribute('data-spatial-state')=='previous'
        assert cards.nth(1).get_attribute('aria-current')=='true'
        assert cards.nth(1).evaluate("el=>getComputedStyle(el,'::after').pointerEvents")=='none'
        assert strip.evaluate("el=>getComputedStyle(el).overscrollBehaviorX")=='contain'
        if os.getenv('SPATIAL_SCREENSHOT_DIR'):
            folder=Path(os.environ['SPATIAL_SCREENSHOT_DIR']);folder.mkdir(parents=True,exist_ok=True)
            strip.screenshot(path=str(folder/f'spatial-{width}-{reduced}.png'))
            page.screenshot(path=str(folder/f'application-{width}.png'),full_page=True)
        assert page.locator('.spatial-sprite').count()<=1
        if reduced=='reduce':
            assert cards.nth(1).evaluate("el=>getComputedStyle(el.querySelector('.scene-surface')).transitionDuration")=='0s'
        page.wait_for_function("n=>document.querySelector('#assets-related .spatial-sequence-tools small').textContent.includes(n+' scenes reviewed')",arg=len(assets),timeout=9000)
        assert page.locator('.spatial-sprite').count()==0
        raf=sorted(page.evaluate('window.spatialPerf.slice(1)'))
        assert raf
        # Timestamped speech: no fabricated waveform; invalid evidence is rejected.
        story=page.locator('#assets-narratives article.immersive-card').first
        story.scroll_into_view_if_needed()
        story.locator('.spatial-sample-control').wait_for(state='visible')
        assert story.locator('.spatial-evidence-speech').count()==3
        story.locator('.spatial-sample-control').focus()
        story.locator('.spatial-sample-control').press('Space')
        page.wait_for_function("document.querySelector('#assets-narratives .spatial-evidence-label').textContent.includes('First words')")
        page.wait_for_function("document.querySelector('#assets-narratives .spatial-evidence-label').textContent.includes('Second words')")
        if photo_dir and os.getenv('SPATIAL_SCREENSHOT_DIR'):
            page.screenshot(path=str(folder/f'speech-{width}.png'))
        story.locator('.spatial-sample-control').press('Space')
        assert story.locator('.spatial-sprite').count()==0
        if photo_dir and os.getenv('SPATIAL_SCREENSHOT_DIR'):
            first.scroll_into_view_if_needed()
            first.locator('button[aria-label^="Open media inspector"]').click()
            modal=page.locator('.immersive-inspector[open]')
            modal.wait_for(state='visible')
            page.screenshot(path=str(folder/f'inspection-{width}.png'))
            modal.get_by_role('button',name='Close',exact=True).click()
            first.locator('.composition-add').click()
            page.locator('#composition-builder').wait_for(state='visible')
            page.screenshot(path=str(folder/f'composition-{width}.png'))
        assert not errors,errors
        assert not page.evaluate('document.documentElement.scrollWidth>innerWidth')
        print(json.dumps(dict(viewport=width,reduced_motion=reduced,sprite_bytes=sheet['width']*sheet['height']*4,filmstrip_bytes=3*64*36*4,atlas_ready_ms=atlas_ready_ms,raf_samples=len(raf),raf_p95_ms=round(raf[int((len(raf)-1)*.95)],2),frames=3,sequence=str(len(assets))+' scenes reviewed',speech='3 valid spans; 1 invalid rejected',page_errors=errors)),flush=True)
        page.close()
    browser.close()
