"""Actual fragmented audiovisual decoding and bounded review lifecycle in Chromium.

Generated controlled media verifies browser mechanics, not Photos commissioning.
"""
import os
import subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def test_cached_related_scene_sequence_stops_without_media_requests(tmp_path):
    import base64
    from urllib.parse import urlsplit
    image=tmp_path/'sample.jpg'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=blue:s=96x54',
                    '-frames:v','1',str(image)],check=True)
    jpeg=base64.b64encode(image.read_bytes()).decode()
    assets=[dict(asset_id=str(i)*64,revision='r1',filename=f'Scene {i}.mov',source='apple_photos',
                 media_type='video',duration=10,context={}) for i in (1,2,3)]
    calls=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page(viewport={'width':390,'height':844},reduced_motion='reduce')
        def route(r):
            path=urlsplit(r.request.url).path;calls.append((r.request.method,path))
            if path=='/':return r.fulfill(body=(ROOT/'blackbox-portable-dashboard.html').read_text(),content_type='text/html')
            if path.endswith('.js'):return r.fulfill(body='',content_type='application/javascript')
            if path=='/api/media/relationships':return r.fulfill(json={'relationships':[dict(
                relationship_id='fixture',shared_concepts=['tools'],assets=assets,
                sources=[dict(selection_id=str(i)) for i in (1,2,3)])]})
            if path.endswith('/thumbnail'):return r.fulfill(json={'state':'pending','retry_after':30})
            if path.endswith('/preview-frames'):return r.fulfill(json={'frames':[dict(seconds=t,jpeg=jpeg) for t in (1,3,5)]})
            return r.fulfill(json={'state':'disconnected','relationships':[],'suggestions':[],
                                  'narratives':[],'discoveries':[],'compositions':[],'opportunities':[]})
        page.route('**/*',route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        strip=page.locator('#assets-related .scene-strip').first
        strip.scroll_into_view_if_needed()
        cards=strip.locator('.immersive-card')
        assert cards.count()==3
        for i in range(3):
            cards.nth(i).scroll_into_view_if_needed()
            page.wait_for_function("i=>document.querySelectorAll('#assets-related .immersive-card .shared-filmstrip').length>i",arg=i)
        review=page.locator('#assets-related').get_by_role('button',name='Review sampled scenes')
        review.scroll_into_view_if_needed()
        before=len(calls);review.click()
        expect(page.locator('#assets-related').get_by_role('button',name='Stop sampled review')).to_be_visible()
        page.locator('#assets-related').get_by_role('button',name='Stop sampled review').click()
        expect(review).to_be_visible()
        review.click()
        expect(page.locator('#assets-related .spatial-sequence-tools small').first).to_contain_text('Sample review complete',timeout=10000)
        assert not any(method=='POST' or '/video' in path or '/streams' in path for method,path in calls[before:])
        browser.close()


def test_inline_source_expand_and_return_preserves_playhead(tmp_path):
    from urllib.parse import urlsplit
    media=tmp_path/'source.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=160x90:r=15:d=5',
                    '-c:v','libx264','-pix_fmt','yuv420p',str(media)],check=True)
    asset,session='a'*64,'b'*48
    calls=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page(viewport={'width':390,'height':844})
        def route(r):
            path=urlsplit(r.request.url).path
            if path=='/':return r.fulfill(body=(ROOT/'blackbox-portable-dashboard.html').read_text(),content_type='text/html')
            if path.endswith('.js'):return r.fulfill(body='',content_type='application/javascript')
            if path=='/api/media/assets/'+asset+'/transcript':
                return r.fulfill(json={'asset_id':asset,'revision':'r1','segments':[
                    {'start_us':1500000,'end_us':2500000,'text':'Timed fixture speech','provenance':'machine_transcript'},
                    {'start_us':3000000,'end_us':4000000,'text':'Other speech','provenance':'machine_transcript'}]})
            if path=='/api/media/assets/'+asset+'/audio-envelope':
                return r.fulfill(json={'asset_id':asset,'revision':'r1','basis':'measured_rms',
                    'bins':[{'start_us':1500000,'end_us':2000000,'rms':.3}]})
            if path.endswith('/video'):
                data=media.read_bytes()
                return r.fulfill(body=data,content_type='video/mp4',headers={'Accept-Ranges':'bytes','Content-Length':str(len(data))})
            if path=='/api/media/browser-previews':
                payload=r.request.post_data_json
                calls.append((r.request.method,payload))
                return r.fulfill(json=dict(session_id=session,asset_id=asset,revision='r1',network_allowed=False,
                    original_export=False,start=payload['start'],end=payload['end'],source_duration=65 if payload['end']>5 else 5,state='ready',
                    url='/api/media/browser-previews/'+session+'/video'))
            return r.fulfill(json={})
        page.route('**/*',route)
        page.goto('https://companion.test/')
        page.evaluate("""asset=>{const c=window.CompanionLibraryHost.mediaAssetCard({asset_id:asset,revision:'r1',
            source:'apple_photos',media_type:'video',filename:'Fixture.mov',duration:5,context:{}});c.id='inline-fixture';
            window.playbackEvents=[];c.addEventListener('companion:playback',e=>window.playbackEvents.push(e.detail));document.body.append(c)}""",asset)
        card=page.locator('#inline-fixture')
        card.get_by_text('Audio and speech evidence').click()
        card.get_by_role('button',name='Show timed speech').click()
        expect(card.get_by_role('button',name='Timed speech loaded')).to_be_visible()
        card.get_by_role('button',name='Show audio envelope').click()
        expect(card.locator('.audio-envelope svg line')).to_have_count(1)
        card.get_by_role('button',name='Play original video: Fixture.mov').click()
        video=card.locator('video')
        page.wait_for_function("()=>document.querySelector('#inline-fixture video').readyState>=2")
        video.evaluate('(v)=>{v.currentTime=2;v.pause()}')
        page.wait_for_function("()=>document.querySelector('#inline-fixture video')?.currentTime>=1.75",timeout=5000)
        expect(card.locator('.timed-speech-label')).to_contain_text('Timed fixture speech')
        card.get_by_role('button',name='Open media inspector for Fixture.mov').click()
        modal=page.get_by_role('dialog',name='Expanded media preview: Fixture.mov')
        page.wait_for_function("()=>document.querySelector('dialog video')?.currentTime>=1.75",timeout=5000)
        assert abs(modal.locator('video').evaluate('(v)=>v.currentTime')-2)<.25
        modal.get_by_role('button',name='Close').click()
        page.wait_for_function("()=>document.querySelector('#inline-fixture video')?.currentTime>=1.75",timeout=5000)
        assert abs(video.evaluate('(v)=>v.currentTime')-2)<.25
        assert len(calls)==1 and calls[0][0]=='POST'
        events=page.evaluate('window.playbackEvents')
        assert all(e['schema_version']==1 and e['asset_id']==asset and e['revision']=='r1' for e in events)
        assert any(e['surface']=='inline' and e['state']=='closed' for e in events)
        assert any(e['surface']=='expanded' and e['state']=='closed' for e in events)
        assert any(e['state']=='time' and e['source_seconds']>=1.75 for e in events)
        page.evaluate("""asset=>{const c=window.CompanionLibraryHost.mediaAssetCard({asset_id:asset,revision:'r1',
            source:'apple_photos',media_type:'video',filename:'Long.mov',duration:65,context:{}});c.id='long-fixture';document.body.append(c)}""",asset)
        long=page.locator('#long-fixture')
        long.get_by_role('button',name='Play original video: Long.mov').click()
        page.wait_for_function("()=>document.querySelector('#long-fixture video')?.readyState>=2")
        long.locator('video').evaluate("(v)=>v.dispatchEvent(new Event('ended'))")
        long.get_by_role('button',name='Play next window').click()
        page.wait_for_function("()=>document.querySelector('#long-fixture video')?.readyState>=2")
        assert [(p['start'],p['end']) for _,p in calls]==[(0,5),(0,20),(20,40)]
        browser.close()


def test_bounded_fragmented_review_decode_cancel_and_retry(tmp_path):
    media = tmp_path / 'review.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=160x90:r=15:d=60',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=60',
                    '-c:v', 'libx264', '-preset', 'veryfast', '-g', '15', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-movflags', '+empty_moov+default_base_moof+frag_keyframe', str(media)], check=True)
    html = (ROOT / 'blackbox-portable-dashboard.html').read_text()
    helper = html.split('// BEGIN bounded composition stream')[1].split('// END bounded composition stream')[0]
    revision, plan = '1' * 64, '2' * 64
    for width in (390, 1440):
        calls, errors = [], []
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 844})
            page.on('pageerror', lambda e: errors.append(str(e)))
            def route(r):
                calls.append(r.request.post_data_json)
                r.fulfill(body=media.read_bytes(), content_type='video/mp4', headers={'X-Composition-Delivery': 'temporary-review-only', 'Access-Control-Allow-Origin': '*', 'Access-Control-Expose-Headers':'X-Composition-Delivery'})
            page.route('https://companion.test/review', route)
            page.set_content('<video muted controls playsinline></video><p role="status"></p><button id="start">Regenerate</button><button id="stop">Cancel</button>')
            page.add_script_tag(content=helper+'''\nconst v=document.querySelector('video'),status=document.querySelector('p');
const stream=compositionStreamPlayer(v,(message,busy)=>{status.textContent=message;status.dataset.busy=String(busy)});
document.querySelector('#start').onclick=()=>stream.start({url:'https://companion.test/review',revision:'%s',planId:'%s'});
document.querySelector('#stop').onclick=()=>stream.stop();''' % (revision, plan))
            page.get_by_role('button', name='Regenerate').click()
            page.wait_for_function("() => {let v=document.querySelector('video');return (v.readyState>=2 && v.currentTime>0)||document.querySelector('p').textContent.includes('interrupted')}", timeout=10000)
            assert not 'interrupted' in page.locator('p').inner_text(), page.locator('p').inner_text()
            expect(page.get_by_role('status')).to_contain_text('first frame')
            # Full network response may be available, but MSE never accumulates the full minute.
            measured = page.locator('video').evaluate('(v)=>({time:v.currentTime,end:v.buffered.end(v.buffered.length-1),width:v.videoWidth})')
            assert measured['width'] == 160
            assert measured['end'] - measured['time'] < 23
            page.get_by_role('button', name='Cancel').click()
            expect(page.get_by_role('status')).to_contain_text('cancelled')
            assert page.locator('video').get_attribute('src') is None
            page.get_by_role('button', name='Regenerate').click()
            try:
                page.wait_for_function("() => {let v=document.querySelector('video');return (v.readyState>=2 && v.currentTime>0)||document.querySelector('p').textContent.includes('interrupted')}", timeout=10000)
            except Exception:
                print('DEBUG',page.locator('p').inner_text(),errors,calls,page.locator('video').evaluate('(v)=>({ready:v.readyState,src:v.src,error:v.error?.message})'))
                raise
            assert not 'interrupted' in page.locator('p').inner_text(), page.locator('p').inner_text()
            page.get_by_role('button', name='Cancel').click()
            assert len(calls) == 2
            assert all(x == dict(plan_id=plan, confirmed=True, maximum_bytes=67108864) for x in calls)
            assert not errors, errors
            browser.close()


def test_saved_revision_inspector_stream_consent_and_failure_recovery():
    """The real inspector consumes the exact plan; a rejected stream stays a failure."""
    from urllib.parse import urlsplit
    revision, plan = 'a' * 64, 'b' * 64
    composition = dict(name='Streaming review fixture', composition_id='c' * 64, revision_id=revision,
                       source_stale=False, source_names={'d' * 64: 'First.mov', 'e' * 64: 'Second.mov'},
                       content=dict(duration=2000000, audio='preserve', captions=[],
                                    output=dict(container='mp4', width=1920, height=1080, fit='contain', crop_confirmed=False),
                                    timeline=[dict(selection_id=k * 64, source=dict(asset_id=a * 64, revision='r1'),
                                                   source_interval=dict(start=0, end=1000000), timeline_start=i * 1000000,
                                                   duration=1000000) for i, (a, k) in enumerate([('d', 'f'), ('e', '1')])]))
    defaults = {'/auth/operator/check': {}, '/auth/status': {'state': 'disconnected', 'enabled': False},
                '/api/media/interval-suggestions': {'suggestions': []}, '/api/media/relationships': {'relationships': []},
                '/api/media/narratives': {'narratives': []}, '/api/media/production-opportunities': {'opportunities': []},
                '/api/media/discoveries': {'discoveries': []}, '/api/media/compositions': {'compositions': [composition]},
                '/api/media/index/status': {'analyzed_assets': 2, 'discovered_assets': 2, 'progressive': {'policy': {'enabled': True}}}}
    calls = []
    stream_job=dict(job_id='9'*32, revision=revision, state='completed', progress=1, kind='fragmented_stream', transport_state='sent', artifact_present=False, delivery_verified=False)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        def route(r):
            path = urlsplit(r.request.url).path
            if path == '/': return r.fulfill(body=(ROOT / 'blackbox-portable-dashboard.html').read_text(), content_type='text/html')
            if path.endswith('.js'): return r.fulfill(body='', content_type='application/javascript')
            if path.endswith('/renders'): return r.fulfill(json=dict(revision=revision, jobs=[stream_job], executor_available=True, source_transfer_grant_required=False))
            if path == '/api/media/renders/'+'9'*32: return r.fulfill(json=stream_job)
            if path.endswith('/render-plan'): return r.fulfill(json={'plan_id': plan})
            if path.endswith('/stream-review'):
                calls.append((path, r.request.post_data_json))
                return r.fulfill(status=403, json={'detail': 'Execution grant revoked'})
            return r.fulfill(json=defaults.get(path, {'state': 'pending', 'frames': []}))
        page.route('**/*', route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        page.locator('#view-assets .asset-nav a[href="#asset-workbench"]').click()
        panel = page.locator('#assets-compositions > details')
        panel.locator(':scope > summary').click()
        render = panel.locator('details').filter(has=page.get_by_text('Render & deliver', exact=True))
        render.locator('summary').click()
        expect(render.get_by_role('status').last).to_contain_text('Review encoding finished · stream sent')
        expect(render.get_by_label('Saved render history')).to_contain_text('Streaming review · sent')
        assert 'artifact missing' not in render.inner_text()
        stream = render.get_by_role('region', name='Saved revision streaming review')
        stream.get_by_role('button', name='Stream saved revision').click()
        expect(stream.get_by_role('status')).to_contain_text('Confirm this exact saved revision')
        assert not calls
        render.get_by_label('Render this saved revision using its separate execution grant.').check()
        stream.get_by_role('button', name='Stream saved revision').click()
        expect(stream.get_by_role('status')).to_contain_text('Execution grant revoked')
        expect(stream.get_by_role('button', name='Stream saved revision')).to_be_enabled()
        expect(stream.get_by_role('button', name='Cancel streaming review')).to_be_disabled()
        assert calls == [('/api/media/compositions/' + revision + '/stream-review', dict(plan_id=plan, confirmed=True, maximum_bytes=67108864))]
        assert stream.locator('video').get_attribute('src') is None
        assert page.locator('body').evaluate('(x)=>x.scrollWidth<=innerWidth')
        page.screenshot(path='/tmp/companion-stream-review-390.png', full_page=True)
        browser.close()
