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
    """The owner can select actual source identities and edit intervals before saving."""
    assets = [dict(asset_id=c * 64, revision='r1', source='apple_photos', media_type='video',
                   filename=f'{c}.mov', duration=20, context={'description': f'Workshop footage {c}'}) for c in 'abc']
    defaults = {'/auth/operator/check': {}, '/auth/status': {'state': 'disconnected', 'enabled': False, 'message': 'Fixture'},
                '/api/media/interval-suggestions': {'suggestions': []}, '/api/media/relationships': {'relationships': []},
                '/api/media/narratives': {'narratives': []}, '/api/media/production-opportunities': {'opportunities': []},
                '/api/media/discoveries': {'discoveries': []}, '/api/media/compositions': {'compositions': []},
                '/api/media/index/status': {'analyzed_assets': 3, 'discovered_assets': 3, 'progressive': {'policy': {'enabled': True}}},
                '/api/assets': {'assets': assets, 'sources': ['apple_photos']}}
    for width in (390, 1440):
        submitted, saved = [], []
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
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
                return r.fulfill(json=defaults.get(path, {'state': 'pending', 'frames': []}))
            page.route('**/*', route)
            page.goto('https://companion.test/')
            page.locator('#open-media-library').click()
            page.locator('#view-assets .asset-nav a[href="#asset-library"]').click()
            cards = page.locator('#assets-results .media-card')
            expect(cards).to_have_count(3)
            for i, asset in enumerate(assets):
                if i:
                    page.locator('#view-assets .asset-nav a[href="#asset-library"]').click()
                card = page.locator('#assets-results').get_by_role('button', name=f"Add {asset['filename']} to composition")
                expect(card).to_be_visible()
                card.click()
                panel = page.locator('#composition-builder')
                expect(panel).to_contain_text(asset['filename'])
                if i == 0:
                    panel.get_by_label('Start seconds').fill('5')
                    panel.get_by_label('End seconds').fill('5')
                    panel.get_by_role('button', name='Save interval to draft').click()
                    expect(panel.get_by_role('status')).to_contain_text('valid interval')
                    assert not submitted
                panel.get_by_label('Start seconds').fill(str(i))
                panel.get_by_label('End seconds').fill(str(i + 5 + i))
                if i == 0:
                    panel.get_by_label('Adjust source in').press('ArrowRight')
                    assert float(panel.get_by_label('Start seconds').input_value()) > 0
                    panel.get_by_label('Start seconds').fill('0')
                panel.get_by_role('button', name='Save interval to draft').click()
                expect(panel.get_by_role('list', name='Selected composition intervals').locator('li')).to_have_count(i + 1)
            widths = panel.locator('.draft-timeline > span').evaluate_all(
                'els => els.map(el => el.getBoundingClientRect().width)')
            assert widths[0] < widths[1] < widths[2], widths
            panel.get_by_role('button', name='Move earlier c.mov').click()
            items = panel.get_by_role('list', name='Selected composition intervals').locator('li')
            expect(items.nth(1)).to_contain_text('c.mov')
            panel.get_by_role('button', name='Save composition draft').click()
            expect(panel.get_by_role('status')).to_contain_text('Draft saved')
            assert [x['asset_id'] for x in submitted] == [x['asset_id'] for x in assets]
            assert [x['start'] for x in submitted] == [0, 1, 2]
            assert saved[0]['selection_ids'] == ['1' * 64, '3' * 64, '2' * 64]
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
