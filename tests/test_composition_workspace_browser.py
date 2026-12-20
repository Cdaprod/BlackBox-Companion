"""Browser acceptance of revision-bound composition editing.

Network and media are deliberately mocked: this validates the visible editing
contract, not actual source playback or rendering.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def test_large_saved_source_selection_is_paged_without_media_preload():
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page()
        composition={}
        defaults={
            '/auth/operator/check':{},'/auth/status':{'state':'disconnected','enabled':False,'message':'Fixture'},
            '/api/media/interval-suggestions':{'suggestions':[]},'/api/media/relationships':{'relationships':[]},
            '/api/media/narratives':{'narratives':[]},'/api/media/production-opportunities':{'opportunities':[]},
            '/api/media/discoveries':{'discoveries':[]},
            '/api/media/index/status':{'analyzed_assets':3,'discovered_assets':3,'progressive':{'policy':{'enabled':True}}},
            '/api/media/rendering':{'executor_available':False}}
        def route(r):
            path=urlsplit(r.request.url).path
            if path=='/':return r.fulfill(body=(ROOT/'blackbox-portable-dashboard.html').read_text(),content_type='text/html')
            if path.endswith('.js'):return r.fulfill(body='',content_type='application/javascript')
            if path=='/api/media/compositions':return r.fulfill(json={'compositions':[composition]})
            if path.endswith('/renders'):return r.fulfill(json={'revision':composition['revision_id'],'jobs':[],'executor_available':False})
            return r.fulfill(json=defaults.get(path,{}))
        page.route('**/*',route)
        for count in (8,16,32,64):
            timeline=[dict(selection_id=str(i),source=dict(asset_id='asset'+str(i),revision='r1'),
                source_interval=dict(start=0,end=1000000,rate=1000000),
                timeline_start=i*1000000,duration=1000000) for i in range(count)]
            composition.update(name='Scale review',composition_id='b'*64,revision_id='a'*64,
                source_stale=False,source_names={s['source']['asset_id']:'Source '+str(i) for i,s in enumerate(timeline)},
                content=dict(timeline=timeline,duration=count*1000000,captions=[],audio='preserve',
                    output=dict(container='mp4',width=1920,height=1080,fit='contain',crop_confirmed=False)))
            page.goto('https://companion.test/')
            page.locator('#open-media-library').click()
            page.locator('#view-assets .asset-nav a[href="#asset-workbench"]').click()
            panel=page.locator('#assets-compositions > details').filter(has_text='Scale review')
            panel.locator('summary').first.click()
            review=panel.locator('.composition-review')
            review.locator('summary').first.click()
            expect(review.locator('.composition-track button')).to_have_count(min(12,count))
            if count>12:
                while review.get_by_role('button',name='Next',exact=True).is_enabled():
                    review.get_by_role('button',name='Next',exact=True).click()
                expect(review.locator('.composition-track button').last).to_have_text(str(count))
                review.get_by_role('button',name='Previous',exact=True).click()
            assert review.locator('img[src],video[src]').count()==0
        browser.close()


def test_multiclip_edit_order_trim_and_unavailable_render():
    assets = [c * 64 for c in 'abc']
    selections = [c * 64 for c in 'def']
    revision = '1' * 64
    composition = {
        'name': 'Three chapter review', 'composition_id': '2' * 64,
        'revision_id': revision, 'source_stale': False,
        'source_names': dict(zip(assets, ['First.mov', 'Second.mov', 'Third.mov'])),
        'content': {'duration': 15000000, 'audio': 'preserve', 'captions': [],
                    'output': {'container': 'mp4', 'width': 1920, 'height': 1080, 'fit': 'contain', 'crop_confirmed': False},
                    'timeline': [{'selection_id': selections[i], 'source': {'asset_id': a, 'revision': 'r1'},
                                  'source_interval': {'start': i * 1000000, 'end': i * 1000000 + 5000000},
                                  'timeline_start': i * 5000000, 'duration': 5000000}
                                 for i, a in enumerate(assets)]}}
    defaults = {
        '/auth/operator/check': {}, '/auth/status': {'state': 'disconnected', 'enabled': False, 'message': 'Fixture'},
        '/api/media/interval-suggestions': {'suggestions': []}, '/api/media/relationships': {'relationships': []},
        '/api/media/narratives': {'narratives': []}, '/api/media/production-opportunities': {'opportunities': []},
        '/api/media/discoveries': {'discoveries': []}, '/api/media/compositions': {'compositions': [composition]},
        '/api/media/index/status': {'analyzed_assets': 3, 'discovered_assets': 3, 'progressive': {'policy': {'enabled': True}}},
        '/api/media/rendering': {'executor_available': False},
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        for width in (390, 1440):
            composition['revision_id'] = revision
            submitted = []
            errors = []
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.on('pageerror', lambda e: errors.append(str(e)))
            def route(r):
                path = urlsplit(r.request.url).path
                if path == '/':
                    return r.fulfill(body=(ROOT / 'blackbox-portable-dashboard.html').read_text(), content_type='text/html')
                if path.endswith('.js'):
                    return r.fulfill(body='', content_type='application/javascript')
                if path.endswith('/renders') and r.request.method == 'GET':
                    return r.fulfill(json={'revision': composition['revision_id'], 'jobs': [], 'executor_available': False})
                if path == '/api/media/compositions' and r.request.method == 'POST':
                    submitted.append(r.request.post_data_json)
                    composition['revision_id'] = '3' * 64
                    return r.fulfill(json={'revision_id': '3' * 64})
                return r.fulfill(json=defaults.get(path, {'state': 'pending', 'frames': []}))
            page.route('**/*', route)
            page.goto('https://companion.test/')
            page.locator('#open-media-library').click()
            page.locator('#view-assets .asset-nav a[href="#asset-workbench"]').click()
            panel = page.locator('#assets-compositions > details').filter(has_text='Three chapter review')
            expect(panel).to_have_count(1)
            panel.locator('summary').first.click()
            rows = panel.locator(':scope > div > .media-body').filter(has_text='Saved source bounds')
            expect(rows).to_have_count(3)
            expect(rows.nth(0).locator('strong')).to_have_text('1. First.mov')
            rows.nth(2).get_by_role('button', name='Move earlier').click()
            expect(rows.nth(1).locator('strong')).to_have_text('2. Third.mov')
            rows.nth(1).get_by_label('Source in (s)').fill('3')
            expect(panel.get_by_text('Proposed timeline duration · 14s')).to_be_visible()
            rows.nth(1).get_by_label('Source out (s)').fill('3')
            panel.get_by_role('button', name='Save new composition version').click()
            expect(panel.get_by_role('status').last).to_contain_text('Invalid source trims')
            assert not submitted
            rows.nth(1).get_by_label('Source out (s)').fill('7')
            panel.get_by_role('button', name='Save new composition version').click()
            expect(panel).to_have_attribute('data-revision-id', '3' * 64)
            assert len(submitted) == 1
            assert submitted[0]['selection_ids'] == [selections[0], selections[2], selections[1]]
            assert submitted[0]['source_trims'] == [dict(start=0, end=5000000), dict(start=3000000, end=7000000), dict(start=1000000, end=6000000)]
            assert submitted[0]['expected_revision'] == revision
            panel = page.locator('#assets-compositions > details').filter(has_text='Three chapter review')
            expect(panel).to_have_attribute('open', '')
            render = panel.locator('details').filter(has=page.get_by_text('Render & deliver', exact=True))
            render.locator('summary').click()
            expect(render.get_by_role('status').last).to_contain_text('source-resolution commissioning')
            expect(render.get_by_role('button', name='Render saved composition')).to_be_disabled()
            # A stale source must remain visible for recovery and never be saved or rendered.
            composition['source_stale'] = True
            page.reload()
            page.locator('#open-media-library').click()
            page.locator('#view-assets .asset-nav a[href="#asset-workbench"]').click()
            stale = page.locator('#assets-compositions > details').filter(has_text='Three chapter review')
            expect(stale.locator('summary').first).to_contain_text('source changed')
            stale.locator('summary').first.click()
            expect(stale.get_by_role('button', name='Save new composition version')).to_be_disabled()
            expect(stale.get_by_role('button', name='Review saved interval on Mac').first).to_be_disabled()
            assert len(submitted) == 1
            assert not errors, errors
            composition['source_stale'] = False
            page.close()
        browser.close()


def test_real_video_review_reports_missing_following_source(tmp_path):
    """Decode and advance through a generated MP4, then report a missing source honestly."""
    import subprocess
    clip = tmp_path / 'review.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=160x90:r=15:d=2',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(clip)], check=True)
    video = clip.read_bytes()
    a, b = 'a' * 64, 'b' * 64
    assets = [dict(asset_id=k, revision='r1', source='apple_photos', media_type='video', filename=f'{i}.mov', duration=2,
                   context={'description': f'Fixture recording {i}'}) for i, k in enumerate((a, b))]
    beats = [dict(asset_id=x['asset_id'], revision='r1', filename=x['filename'], start_us=0, end_us=1000000) for x in assets]
    cut = dict(cut_id='fixture', manifest=dict(title='Fixture review', director_note='Evidence review', duration_us=2000000,
               producer='destination_review', beats=beats), source_states=['current_reference', 'current_reference'], role_hypotheses=[])
    defaults = {'/auth/operator/check': {}, '/auth/status': {'state': 'disconnected', 'enabled': False, 'message': 'Fixture'},
                '/api/media/interval-suggestions': {'suggestions': []}, '/api/media/relationships': {'relationships': []},
                '/api/media/narratives': {'narratives': []}, '/api/media/production-opportunities': {'opportunities': []},
                '/api/media/discoveries': {'discoveries': []}, '/api/media/compositions': {'compositions': []},
                '/api/media/index/status': {'analyzed_assets': 2, 'discovered_assets': 2, 'progressive': {'policy': {'enabled': True}}},
                '/api/media/card-context': {'assets': assets}, '/api/media/cuts/feed': {'cuts': [cut], 'next_offset': None}}
    requests, releases = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        def route(r):
            path = urlsplit(r.request.url).path
            if path == '/': return r.fulfill(body=(ROOT / 'blackbox-portable-dashboard.html').read_text(), content_type='text/html')
            if path.endswith('.js'): return r.fulfill(body='', content_type='application/javascript')
            if path == '/api/media/browser-previews' and r.request.method == 'POST':
                body = r.request.post_data_json
                requests.append(body)
                identity = str(len(requests)) * 48
                state = 'ready' if body['asset_id'] == a else 'unavailable'
                return r.fulfill(json={**body, 'session_id': identity, 'state': state, 'network_allowed': False,
                                       'original_export': False, 'url': '/api/media/browser-previews/' + identity + '/video' if state == 'ready' else None,
                                       'source_duration': 2})
            if path.startswith('/api/media/browser-previews/') and r.request.method == 'DELETE':
                releases.append(path)
                return r.fulfill(json={'closed': True})
            if path.endswith('/video'): return r.fulfill(body=video, content_type='video/mp4', headers={'Accept-Ranges': 'bytes'})
            return r.fulfill(json=defaults.get(path, {'state': 'pending', 'frames': []}))
        page.route('**/*', route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        page.get_by_text('Discovery tools & saved themes', exact=True).click()
        page.get_by_text('Creative channel & saved Keeps', exact=True).click()
        page.locator('#cut-channel').get_by_role('button', name='Discover Cuts').click()
        page.locator('#cut-channel').get_by_role('button', name='Play Cut', exact=True).click()
        dialog = page.get_by_role('dialog')
        video_el = dialog.locator('video')
        page.wait_for_function("() => { const v=document.querySelector('dialog video'); return v && v.readyState >= 2 && v.currentTime > 0; }",timeout=6000)
        expect(dialog.get_by_role('status')).to_contain_text('Scene 1 / 2')
        dialog.get_by_role('button', name='Next interval').click()
        expect(dialog.get_by_role('status')).to_contain_text('unavailable')
        assert requests[0]['asset_id'] == a and any(item['asset_id'] == b for item in requests[1:])
        assert all(item['asset_id'] in (a, b) for item in requests)
        page.wait_for_function('() => true')
        assert releases
        dialog.get_by_role('button', name='Close').click()
        browser.close()


def test_source_tray_builds_reordered_three_clip_composition():
    """Direct manipulation updates the revision-bound composition request."""
    import base64
    assets = [dict(asset_id=c * 64, revision='r1', source='apple_photos', media_type='video',
                   filename=f'{c}.mov', duration=20, context={'description': f'Workshop footage {c}'}) for c in 'abc']
    defaults = {'/auth/operator/check': {}, '/auth/status': {'state': 'disconnected', 'enabled': False, 'message': 'Fixture'},
                '/api/media/interval-suggestions': {'suggestions': []}, '/api/media/relationships': {'relationships': []},
                '/api/media/narratives': {'narratives': []}, '/api/media/production-opportunities': {'opportunities': []},
                '/api/media/discoveries': {'discoveries': []}, '/api/media/compositions': {'compositions': []},
                '/api/media/index/status': {'analyzed_assets': 3, 'discovered_assets': 3, 'progressive': {'policy': {'enabled': True}}},
                '/api/assets': {'assets': assets, 'sources': ['apple_photos']}}
    for width in (320, 390, 430, 1440):
        submitted, saved, photos = [], [], []
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900}, has_touch=width == 390)
            def drag_pointer(x1, y1, x2, y2):
                if width == 390:
                    client = page.context.new_cdp_session(page)
                    client.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x1, 'y': y1}]})
                    for step in range(1, 9):
                        client.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [
                            {'x': x1 + (x2-x1)*step/8, 'y': y1 + (y2-y1)*step/8}]})
                    client.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
                    client.detach()
                else:
                    page.mouse.move(x1, y1); page.mouse.down()
                    page.mouse.move(x2, y2, steps=8); page.mouse.up()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            def route(r):
                path = urlsplit(r.request.url).path
                if path == '/': return r.fulfill(body=(ROOT / 'blackbox-portable-dashboard.html').read_text(), content_type='text/html')
                if path.endswith('.js'): return r.fulfill(body='', content_type='application/javascript')
                if path == '/api/media/clips' and r.request.method == 'POST':
                    submitted.append(r.request.post_data_json)
                    return r.fulfill(json={'clip_id': str(len(submitted)) * 64})
                if path == '/api/media/compositions' and r.request.method == 'POST':
                    saved.append(r.request.post_data_json)
                    return r.fulfill(json={'revision_id': 'f' * 64})
                if path.endswith('/preview-frames') and photos:
                    i = next((j for j, a in enumerate(assets) if a['asset_id'] in path), 0)
                    if width == 320 and i == 2: return r.fulfill(json={'frames': []})
                    return r.fulfill(json={'frames': [{'seconds': t, 'jpeg': photos[i]} for t in (0, 5, 10, 15, 19)]})
                return r.fulfill(json=defaults.get(path, {'state': 'pending', 'frames': []}))
            page.route('**/*', route)
            page.goto('https://companion.test/')
            for i in range(3):
                photo_dir = os.getenv('BB_EDITOR_PHOTO_DIR')
                if photo_dir:
                    photos.append(base64.b64encode((Path(photo_dir) / f'{i}.jpg').read_bytes()).decode())
                else:
                    photos.append(page.evaluate('''i => {
                      const c=document.createElement('canvas');c.width=640;c.height=360;
                      const x=c.getContext('2d');x.fillStyle=['#805c39','#396775','#65536f'][i];x.fillRect(0,0,640,360);
                      return c.toDataURL('image/jpeg').split(',')[1]
                    }''', i))
            page.locator('#open-media-library').click()
            page.locator('#view-assets .asset-nav a[href="#asset-library"]').click()
            expect(page.locator('#assets-results .media-card')).to_have_count(3)
            for i, asset in enumerate(assets):
                if i: page.locator('#view-assets .asset-nav a[href="#asset-library"]').click()
                page.locator('#assets-results').get_by_role('button', name=f"Add {asset['filename']} to composition").click()
                panel = page.locator('#composition-builder')
                expect(panel.locator('.edit-inspector')).to_have_count(0)
                expect(panel.locator('.edit-pending')).to_be_visible()
                expect(panel.locator('.edit-trim-overlay')).to_be_hidden()
                expect(panel.locator('.edit-name')).to_have_text(asset['filename'])
                if i == 0:
                    # Keyboard trim and precision controls share the same interval.
                    panel.get_by_role('slider', name='Source in').press('ArrowRight')
                    expect(panel.locator('.edit-start')).to_contain_text('0.10')
                    panel.get_by_text('Precise times').click()
                    panel.get_by_label('Precise source in').fill('1')
                    panel.get_by_label('Precise source out').fill('6')
                    panel.get_by_role('button', name='Apply', exact=True).click()
                    panel.get_by_text('Precise times').click()
                panel.get_by_role('button', name='Add to sequence').click()
                expect(panel.locator('.edit-clip')).to_have_count(i + 1)
                expect(panel.locator('.edit-pending')).to_be_hidden()
                expect(panel.locator('.edit-source-strip')).to_be_hidden()
                expect(panel.locator('.edit-trim-overlay')).to_be_visible()
                expect(panel.locator('.edit-clip').nth(i).locator('.edit-clip-caption')).to_contain_text(asset['filename'])
                assert panel.locator('.edit-viewer').evaluate(
                    'el => el.getBoundingClientRect().width >= el.closest(".composition-editor").clientWidth * .78')
                assert panel.locator('.edit-clip button').count() == 0
            clips = panel.locator('.edit-clip')
            # Drag the actual media object into the preceding slot.
            clips.nth(2).scroll_into_view_if_needed()
            src, dst = clips.nth(2).bounding_box(), clips.nth(1).bounding_box()
            drag_pointer(src['x'] + src['width'] / 2, src['y'] + src['height'] / 2,
                         dst['x'] + dst['width'] / 2, dst['y'] + dst['height'] / 2)
            expect(clips.nth(1)).to_have_attribute('aria-label', 'c.mov · 20.00s')
            # Keyboard reordering remains available.
            clips.nth(1).press('Alt+ArrowRight')
            clips.nth(2).press('Alt+ArrowLeft')
            # Splitting and duplicating operate on the selected timeline object.
            clips.nth(1).click()
            panel.get_by_role('button', name='Split', exact=True).click()
            expect(clips).to_have_count(4)
            panel.get_by_role('button', name='Remove', exact=True).click()
            expect(clips).to_have_count(3)
            clips.nth(1).click()
            panel.get_by_text('Precise times').click()
            panel.get_by_label('Precise source out').fill('20')
            panel.get_by_role('button', name='Apply', exact=True).click()
            panel.get_by_text('Precise times').click()
            panel.get_by_role('button', name='Duplicate', exact=True).click()
            expect(clips).to_have_count(4)
            panel.get_by_role('button', name='Remove', exact=True).click()
            expect(clips).to_have_count(3)
            # The selected clip owns sibling timeline handles; no duplicate source inspector.
            expect(panel.locator('.edit-inspector')).to_have_count(0)
            expect(panel.locator('.edit-trim-overlay')).to_be_visible()
            expect(panel.locator('.edit-precision')).not_to_have_attribute('open', '')
            # A selected clip can be trimmed without creating a new source selection.
            clips.nth(1).click()
            panel.get_by_role('slider', name='Source out').press('ArrowLeft')
            expect(panel.locator('.edit-end')).to_contain_text('19.90')
            # Drag the source out handle, then restore via the precision disclosure.
            handle = panel.get_by_role('slider', name='Source out')
            handle.scroll_into_view_if_needed()
            box = handle.bounding_box()
            drag_pointer(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2,
                         box['x'] + box['width'] / 2 - 12, box['y'] + box['height'] / 2)
            expect(panel.locator('.edit-end')).not_to_contain_text('19.90')
            panel.get_by_text('Precise times').click()
            panel.get_by_label('Precise source out').fill('19.9')
            panel.get_by_role('button', name='Apply', exact=True).click()
            panel.get_by_text('Precise times').click()
            panel.get_by_role('slider', name='Composition playhead').press('End')
            if width == 320:
                expect(clips.nth(1).locator('.edit-no-image')).to_have_text('No poster')
            else:
                assert panel.locator('.edit-clip').evaluate_all("clips => clips.every(c => c.querySelector('img'))")
            if os.getenv('BB_EDITOR_SCREENSHOT_DIR') and width in (390, 1440):
                out = Path(os.environ['BB_EDITOR_SCREENSHOT_DIR']); out.mkdir(parents=True, exist_ok=True)
                panel.scroll_into_view_if_needed()
                page.screenshot(path=str(out / f'editor-{width}.png'))
            panel.get_by_role('button', name='Zoom in').click()
            panel.get_by_role('button', name='Save composition').click()
            expect(panel.get_by_role('status')).to_contain_text('Draft saved')
            assert [x['asset_id'] for x in submitted] == [x['asset_id'] for x in assets]
            assert submitted[0]['start'] == 1 and submitted[0]['end'] == 6
            assert saved[0]['selection_ids'] == ['1' * 64, '3' * 64, '2' * 64]
            assert saved[0]['source_trims'] == [None, {'start': 0, 'end': 19900000}, None]
            assert not errors, errors
            browser.close()


def test_media_shelf_reveals_source_tools_without_covering_poster():
    asset = dict(asset_id='a' * 64, revision='r1', filename='Story.mov',
                 source='apple_photos', media_type='video', duration=10,
                 context={'description': 'A workshop recording'})
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        def route(r):
            path = urlsplit(r.request.url).path
            if path == '/':
                return r.fulfill(body=(ROOT / 'blackbox-portable-dashboard.html').read_text(), content_type='text/html')
            if path.endswith('.js'):
                return r.fulfill(body='', content_type='application/javascript')
            if path == '/api/media/narratives':
                return r.fulfill(json={'narratives': [{'asset': asset, 'excerpt': 'A spoken story',
                    'basis': 'Machine transcript', 'segments': []}]})
            return r.fulfill(json={'state': 'pending', 'frames': [], 'relationships': [],
                                   'suggestions': [], 'discoveries': [], 'opportunities': []})
        page.route('**/*', route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        page.locator('#view-assets .asset-nav a[href="#asset-narrative-section"]').click()
        card = page.locator('#assets-narratives .immersive-card').first
        toggle = card.get_by_role('button', name='Show source details and evidence')
        card.evaluate('''el => {
            const jpeg = document.createElement('canvas').toDataURL('image/jpeg').split(',')[1];
            el.setPreviewFrames(Array.from({length: 10}, (_, i) => ({seconds: i, jpeg})));
        }''')
        expect(card.locator('.shared-filmstrip img')).to_have_count(6)
        assert card.evaluate('el => el.selectPreviewFrame(5)')
        assert card.locator('.media-visual img').get_attribute('data-source-seconds') == '9'
        toggle.click()
        expect(card.get_by_role('button', name='Hide source details and evidence')).to_have_attribute('aria-expanded', 'true')
        if not card.locator('.media-evidence-tools').evaluate('el => el.open'):
            card.get_by_text('Audio and speech evidence').click()
        expect(card.get_by_role('button', name='Show audio envelope')).to_be_visible()
        expect(card.get_by_role('button', name='Add Story.mov to composition')).to_be_visible()
        card.get_by_role('button', name='Hide source details and evidence').click()
        expect(card).to_have_attribute('data-expanded', 'false')
        browser.close()

def test_editor_source_playback_requires_consent_and_scrubs_authorized_stream(tmp_path):
    import subprocess
    media = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc2=s=90x160:r=15:d=3', '-c:v', 'libx264',
                    '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(media)], check=True)
    asset = dict(asset_id='a' * 64, revision='r1', source='apple_photos',
                 media_type='video', filename='Portrait.mov', duration=5)
    session = 'b' * 48
    approvals, releases = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        def route(r):
            path = urlsplit(r.request.url).path
            if path == '/': return r.fulfill(body=(ROOT / 'blackbox-portable-dashboard.html').read_text(), content_type='text/html')
            if path.endswith('.js'): return r.fulfill(body='', content_type='application/javascript')
            if path == '/api/assets': return r.fulfill(json={'assets': [asset], 'sources': ['apple_photos']})
            if path == '/api/media/browser-previews':
                payload = r.request.post_data_json
                return r.fulfill(json=dict(**payload, session_id=session, state='network_required',
                    network_allowed=False, original_export=False, source_duration=5, policy_managed=True))
            if path.endswith('/allow-network'):
                approvals.append(True)
                return r.fulfill(json=dict(session_id=session, asset_id=asset['asset_id'], revision='r1',
                    start=1, end=4, state='ready', network_allowed=True, original_export=False,
                    source_duration=5, policy_managed=True, url='/api/media/browser-previews/' + session + '/video'))
            if path.endswith('/video'):
                data = media.read_bytes()
                requested = r.request.headers.get('range')
                if requested and requested.startswith('bytes='):
                    start = int(requested[6:].split('-')[0] or 0)
                    chunk = data[start:]
                    return r.fulfill(status=206, body=chunk, content_type='video/mp4',
                        headers={'Accept-Ranges': 'bytes', 'Content-Range': f'bytes {start}-{len(data)-1}/{len(data)}',
                                 'Content-Length': str(len(chunk))})
                return r.fulfill(body=data, content_type='video/mp4',
                    headers={'Accept-Ranges': 'bytes', 'Content-Length': str(len(data))})
            if r.request.method == 'DELETE':
                releases.append(path)
            return r.fulfill(json={'state': 'pending', 'frames': [], 'suggestions': [],
                'relationships': [], 'narratives': [], 'discoveries': [], 'opportunities': [], 'compositions': []})
        page.route('**/*', route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        page.locator('#view-assets .asset-nav a[href="#asset-library"]').click()
        page.locator('#assets-results').get_by_role('button', name='Add Portrait.mov to composition').click()
        panel = page.locator('#composition-builder')
        panel.get_by_text('Precise times').click()
        panel.get_by_label('Precise source in').fill('1')
        panel.get_by_label('Precise source out').fill('4')
        panel.get_by_role('button', name='Apply', exact=True).click()
        panel.get_by_text('Precise times').click()
        panel = page.locator('#composition-builder')
        card = panel.locator('.edit-viewer-card')
        play = card.get_by_role('button', name='Play original video: Portrait.mov')
        play.click()
        prompt = card.get_by_role('group', name='iCloud preview approval')
        expect(prompt).to_be_visible()
        prompt.get_by_role('button', name='Not now').click()
        assert not approvals
        play.click()
        prompt.get_by_role('button', name='Allow once').click()
        video = card.locator('video:not([hidden])')
        expect(video).to_be_visible()
        page.wait_for_function('v => v.readyState >= 2', arg=video.element_handle())
        video.evaluate('v => v.pause()')
        strip = panel.locator('.edit-source-strip')
        strip.scroll_into_view_if_needed()
        box = strip.bounding_box()
        strip.click(position={'x': box['width'] * .5, 'y': box['height'] / 2})
        assert not errors, errors
        page.wait_for_function('v => Math.abs(v.currentTime - 1.5) < .2', arg=video.element_handle(), timeout=5000)
        assert video.evaluate("v => getComputedStyle(v).objectFit") == 'contain'
        page.locator('#view-assets .asset-nav a[href="#asset-library"]').click()
        expect(card.locator('video:not([hidden])')).to_have_count(0)
        assert len(approvals) == 1 and releases
        browser.close()
