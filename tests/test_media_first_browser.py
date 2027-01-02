"""Offline browser acceptance for the parallel media workspace.

The media is generated locally; these tests do not authorize Photos access.
"""
import base64
import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
ASSET = 'a' * 64
REV = 'b' * 64
SESSION = 'c' * 48


def navigate(page, stage):
    if stage.lower() in ('home', 'assets', 'library', 'projects', 'portfolio'):
        if not page.locator('.mf-app-nav').is_visible():
            page.get_by_role('button', name='Go back').click()
        page.locator('.mf-app-nav').get_by_role('button', name=stage, exact=True).click()
        return
    menu = page.get_by_label('Open workspace menu')
    if not menu.is_visible():
        if stage == 'Compose' and page.locator('#view-media-first[data-stage=compose]').is_visible():
            return
        page.get_by_role('button', name='Go back').click()
    page.locator('#mf-nav button').filter(has_text=stage).evaluate('(button) => button.click()')


def preview_action(page, name):
    page.locator('.mf-tile[data-preview=true]').get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name=name, exact=True).click()


def preview_production(page, name):
    target = page.get_by_role('button', name='Preview '+name, exact=True)
    target.focus()
    target.click()


def feature_production(page, name):
    navigate(page, 'Projects')
    preview_production(page, name)
    page.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Feature on Home').click()
    navigate(page, 'Home')


def review_asset(page, title):
    page.get_by_role('button', name='Open ' + title, exact=True).click()
    preview_action(page, 'Review interval')


def select_asset(page, title):
    page.get_by_role('button', name='Open ' + title, exact=True).click()
    preview_action(page, 'Select for composition')


@pytest.fixture(scope='module')
def media(tmp_path_factory):
    folder = tmp_path_factory.mktemp('media-first')
    video, poster = folder / 'fixture.mp4', folder / 'poster.jpg'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i',
                    'testsrc2=size=320x180:rate=24', '-t', '4', '-c:v', 'libx264',
                    '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(video)], check=True)
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', str(video), '-frames:v', '1', str(poster)], check=True)
    return video.read_bytes(), base64.b64encode(poster.read_bytes()).decode()


@pytest.fixture
def surface(media, request):
    video, poster = media
    requests = []
    asset = dict(asset_id=ASSET, revision=REV, filename='Workshop.mov',
                 source='apple_photos', media_type='video', duration=4,
                 geometry=dict(width=320, height=180, orientation='landscape'),
                 context=dict(description='Workshop footage'))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        recording = os.getenv('VIS_RECORD_DIR')
        size = getattr(getattr(request.node, 'callspec', None), 'params', {}).get('size', (390, 844))
        page = browser.new_page(viewport={'width': 390, 'height': 844}, reduced_motion='reduce',
                                **({'record_video_dir': recording, 'record_video_size':
                                    {'width': size[0], 'height': size[1]}} if recording else {}))
        errors = []
        page.set_default_timeout(6500)
        page.on('pageerror', lambda e: errors.append(str(e)))

        def route(r):
            path = urlsplit(r.request.url).path
            requests.append((r.request.method, path))
            if path == '/':
                return r.fulfill(body=(ROOT / 'blackbox-portable-dashboard.html').read_text(), content_type='text/html')
            if path.endswith('.js'):
                return r.fulfill(body='', content_type='application/javascript')
            if path == '/api/assets':
                return r.fulfill(json={'assets': [asset], 'sources': []})
            if path == '/api/media/library/index':
                from urllib.parse import parse_qs
                query = parse_qs(urlsplit(r.request.url).query).get('query', [''])[0]
                rows = [asset] if not query or query.lower() in asset['filename'].lower() else []
                return r.fulfill(json={'items': rows, 'total': len(rows)})
            if path == '/api/media/card-context':
                return r.fulfill(json={'assets': [asset]})
            if path == '/api/media/search':
                from urllib.parse import parse_qs
                term = parse_qs(urlsplit(r.request.url).query).get('query', [''])[0]
                matches = [dict(asset_id=i, revision=REV, filename=name, duration=4,
                    provider='apple_photos', score=score, node_id=i, signals={'lexical': {'rank': 1}},
                    observation=dict(predicate='sampled_video_description', coverage='sampled_frames',
                                     value=name)) for i, name, score in
                    [(ASSET, 'Workshop footage', 2), ('d'*64, 'Workshop detail', 1)]] if 'woodworking' in term else []
                return r.fulfill(json={'matches': matches})
            if path.startswith('/api/media/library/thumbnail/'):
                return r.fulfill(body=base64.b64decode(poster), content_type='image/jpeg',
                                 headers={'X-Thumbnail-State':'ready'})
            if path.endswith('/thumbnail'):
                return r.fulfill(json={'state': 'ready', 'jpeg': poster, 'quality': 'full', 'width': 320, 'height': 180})
            if path == '/api/media/browser-previews':
                body = r.request.post_data_json
                return r.fulfill(json=dict(session_id=SESSION, asset_id=ASSET, revision=REV,
                    start=body['start'], end=body['end'], source_duration=4, state='ready',
                    network_allowed=False, policy_managed=True, original_export=False,
                    url='/api/media/browser-previews/' + SESSION + '/video'))
            if path.endswith('/video'):
                return r.fulfill(body=video, content_type='video/mp4', headers={'Accept-Ranges': 'bytes'})
            if path == '/api/media/clips' and r.request.method == 'POST':
                return r.fulfill(json={'clip_id': 'd' * 64})
            if path == '/api/media/compositions':
                return r.fulfill(json={'compositions': []})
            if path == '/auth/status':
                return r.fulfill(json={'state': 'disconnected', 'enabled': False, 'message': 'Fixture'})
            return r.fulfill(json={})

        page.route('**/*', route)
        page.goto('https://companion.test/')
        page.get_by_role('button', name='Open media library').click()
        page.locator('[data-view="media-first"]').click()
        expect(page.get_by_role('heading', name='What are we making?')).to_be_visible()
        yield page, requests, errors
        # Playwright finalizes video only when the context closes gracefully.
        video_recording = page.video if recording else None
        page.context.close()
        if video_recording:
            source = Path(video_recording.path())
            named = source.with_name(f'assets-{size[0]}x{size[1]}-{source.stem}.webm')
            source.rename(named)
        browser.close()


@pytest.mark.parametrize('width', [390, 1440])
def test_stock_review_saves_single_interval_without_composition(surface, width):
    page, requests, errors = surface
    page.set_viewport_size({'width': width, 'height': 844})
    saved = []
    def clips(route):
        if route.request.method != 'POST':
            return route.fulfill(json={'clips': [{**c, 'clip_id': 'e'*64} for c in saved]})
        saved.append(route.request.post_data_json)
        return route.fulfill(json={**saved[-1], 'clip_id': 'e'*64})
    page.route('**/api/media/clips*', clips)
    page.get_by_role('button', name='Monetize footage').click()
    page.get_by_role('button', name='Open Workshop footage', exact=True).click()
    page.get_by_role('button', name='Media actions').click()
    menu = page.locator('.mf-preview-menu:popover-open')
    item = menu.get_by_role('button', name='Save as stock candidate')
    assert item.bounding_box()['height'] <= 70
    item.click()
    expect(page.get_by_role('button', name='Save stock candidate')).to_be_visible()
    if width == 390 and os.getenv('STOCK_REVIEW_SCREENSHOT_DIR'):
        folder = Path(os.environ['STOCK_REVIEW_SCREENSHOT_DIR'])
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(folder/'stock-review-mobile.png'))
    page.get_by_label('Stock batch name (optional)').fill('Landscape batch')
    page.get_by_text('Precise times', exact=True).click()
    page.get_by_label('In (seconds)').fill('1')
    page.get_by_label('Out (seconds)').fill('3')
    page.get_by_role('button', name='Save stock candidate').click()
    expect(page.get_by_role('status').filter(has_text='Stock candidate saved')).to_be_visible()
    assert len(saved)==1 and saved[0]['purpose']=='stock_candidate'
    assert saved[0]['stock_batch']=='Landscape batch'
    assert saved[0]['start']==1 and saved[0]['end']==3
    assert not any(method=='POST' and path=='/api/media/compositions' for method,path in requests)
    expect(page.get_by_role('button', name='Save stock candidate')).to_be_disabled()
    navigate(page, 'Projects')
    expect(page.get_by_role('heading', name='Stock candidates')).to_be_visible()
    expect(page.get_by_role('button', name='Review stock candidate')).to_be_visible()
    page.get_by_role('button', name='Review stock candidate').click()
    expect(page.get_by_label('Stock batch name (optional)')).to_have_value('Landscape batch')
    expect(page.get_by_role('button', name='Save stock candidate')).to_be_disabled()
    navigate(page, 'Library')
    page.get_by_role('button', name='Stock candidates').click()
    expect(page.get_by_role('heading', name='Stock candidates')).to_be_visible()
    assert not errors


def test_stock_batch_reviews_each_source_independently(surface):
    page, requests, errors = surface
    saved = []
    assets = [dict(asset_id=key, revision=REV, filename=name, source='apple_photos',
                   media_type='video', duration=4, context={'description': name})
              for key, name in [(ASSET, 'Workshop footage'), ('d'*64, 'Other angle')]]
    page.route('**/api/media/library/index?*', lambda r: r.fulfill(json={'items': assets, 'total': 2}))
    def clips(route):
        if route.request.method == 'POST':
            saved.append(route.request.post_data_json)
            return route.fulfill(json={'clip_id': f'{len(saved):064x}', **saved[-1]})
        return route.fulfill(json={'clips': saved})
    page.route('**/api/media/clips', clips)
    page.get_by_role('button', name='Monetize footage').click()
    for name in ('Workshop footage', 'Other angle'):
        page.get_by_role('button', name='Open '+name, exact=True).click()
        preview_action(page, 'Select for stock batch')
    page.get_by_role('button', name='Review as stock batch').click()
    page.get_by_label('Stock batch name (optional)').fill('Two views')
    page.get_by_role('button', name='Save stock candidate').click()
    expect(page.get_by_text('Stock candidate saved in Projects and Library.', exact=False)).to_be_visible()
    page.get_by_role('button', name='Next', exact=True).click()
    page.get_by_role('button', name='Save stock candidate').click()
    assert len(saved)==2 and len({x['asset_id'] for x in saved})==2
    assert all(x['purpose']=='stock_candidate' and x['stock_batch']=='Two views' for x in saved)
    assert not any(method=='POST' and path=='/api/media/compositions' for method,path in requests)
    assert not errors


def test_media_first_responsive_and_legacy_navigation(surface):
    page, requests, errors = surface
    for width in (320, 390, 430, 768, 1440):
        page.set_viewport_size({'width': width, 'height': 900})
        page.get_by_role('button', name='Create a production').click()
        expect(page.get_by_role('heading', name='Assets', exact=True)).to_be_visible()
        expect(page.get_by_text('Open a recording to review an interval and add it to a project.')).to_be_visible()
        expect(page.get_by_role('button', name='Open Workshop footage', exact=True)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        navigate(page, 'Home')
    page.get_by_label('Open workspace menu').click()
    page.locator('#view-media-first [data-view="library"]').click()
    expect(page.locator('#view-library')).to_be_visible()
    page.locator('[data-view="media-first"]').click()
    expect(page.get_by_role('heading', name='What are we making?')).to_be_visible()
    assert not any('allow-network' in path for _, path in requests)
    assert not errors


def test_assets_spatial_grid_continuity_and_bounded_windows(surface):
    page, requests, errors = surface
    from urllib.parse import parse_qs

    def catalog(route):
        offset = int(parse_qs(urlsplit(route.request.url).query).get('offset', ['0'])[0])
        rows = [dict(asset_id=ASSET if i == 0 else f'{i:064x}', revision=REV,
                     filename='Workshop.mov' if i == 0 else f'Clip {i}.mov',
                     source='apple_photos', media_type='video', duration=4,
                     context={'description': 'Workshop footage' if i == 0 else f'Clip {i}'})
                for i in range(offset, min(offset + 50, 5000))]
        route.fulfill(json={'assets': rows, 'items': rows[:int(parse_qs(urlsplit(route.request.url).query).get('limit', ['50'])[0])], 'total': 5000})

    composition = dict(name='Workshop sequence', revision_id='f' * 64, source_stale=False,
        content=dict(duration=4000000, timeline=[
            dict(source=dict(asset_id=letter * 64, revision=REV)) for letter in 'ac']))
    page.route('**/api/assets?**', catalog)
    page.route('**/api/media/library/index?**', catalog)
    def ranked(route):
        matches = [dict(asset_id=ASSET if i == 0 else f'{i:064x}', revision=REV,
            filename=f'Clip {i}.mov', provider='apple_photos', duration=4, score=50-i,
            node_id=f'{i:064x}', signals={'lexical': {'rank': 1}}, observation=dict(predicate='sampled_video_description',
            coverage='sampled_frames', value='Workshop footage' if i == 0 else f'Workshop {i}'))
            for i in range(50)] if 'woodworking' in route.request.url else []
        route.fulfill(json={'matches': matches})
    page.route('**/api/media/search?**', ranked)
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [composition]}))
    navigate(page, 'Assets')
    rail = page.locator('.mf-rail-scroll[data-rail="rail:workshop"]')
    expect(rail.locator('.mf-tile')).to_have_count(8)
    expect(page.locator('.mf-asset-rail[data-kind="rail:workshop"]')).to_be_visible()
    assert page.locator('#mf-content video').count() == 0
    assert page.locator('#mf-content .mf-tile').count() <= 24
    # Repeated cover sources are deferred behind distinct covers, but the
    # production must remain reachable as the rail pages forward.
    production = rail.get_by_role('button', name='Open Workshop sequence')
    for _ in range(8):
        if production.count():break
        width = rail.evaluate('(n) => n.scrollWidth')
        rail.evaluate('(n) => {n.scrollLeft = n.scrollWidth}')
        page.wait_for_function('''width => {
            const rail = document.querySelector('.mf-rail-scroll[data-rail="rail:workshop"]');
            return rail.scrollWidth > width || !!rail.querySelector('[aria-label="Open Workshop sequence"]');
        }''', arg=width, timeout=6500)
    production.click()
    expect(page.locator('.mf-tile[data-preview=true]')).to_be_visible()
    page.get_by_role('button', name='Close preview').click()
    rail.evaluate('(n) => {n.scrollLeft = n.scrollWidth}')
    # The rail may already have advanced beyond the second page while
    # locating the deferred production; at most three pages remain mounted.
    page.wait_for_function('''() => {
        const n = document.querySelectorAll('.mf-rail-scroll[data-rail="rail:workshop"] .mf-tile').length;
        return n >= 16 && n <= 24;
    }''')
    rail.evaluate('(n) => {n.focus({preventScroll:true}); n.scrollLeft = 0}')
    page.wait_for_function('''() => document.querySelector(
        '.mf-rail-scroll[data-rail="rail:workshop"]')?.dataset.page === '0' ''')
    rail.evaluate('(n) => {n.scrollLeft = 200}')
    offset = rail.evaluate('(n) => n.scrollLeft')
    rail.locator('.mf-tile .media-visual').nth(2).click()
    expect(page.locator('.mf-tile[data-preview=true]')).to_be_visible()
    page.get_by_role('button', name='Close preview').click()
    assert abs(rail.evaluate('(n) => n.scrollLeft') - offset) < 3
    rail.evaluate('(n) => {n.scrollLeft = 0}')
    select_asset(page, 'Workshop footage')
    page.get_by_role('button', name='Open Workshop footage').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.get_by_role('button', name='Pause video').click()
    page.locator('.mf-tile[data-preview=true]').get_by_label('Playback position').fill('1.25')
    page.locator('.mf-tile[data-preview=true] video').evaluate('(v) => {window.assetVideo = v}')
    page.get_by_role('button', name='Close preview').click()
    expect(page.locator('#mf-content video')).to_have_count(0)
    page.get_by_role('button', name='Grid browsing').click()
    expect(page.get_by_text('1 selected')).to_be_visible()
    expect(page.locator('#mf-content video')).to_have_count(0)
    page.get_by_role('button', name='Recordings', exact=True).click()
    page.locator('.mf-assets-grid-pages .mf-workspace-sentinel').scroll_into_view_if_needed()
    expect(page.get_by_role('button', name='Open Clip 12')).to_be_visible()
    select_asset(page, 'Clip 12')
    expect(page.get_by_text('2 selected')).to_be_visible()
    assert page.locator('#mf-content .mf-tile').count() <= 48
    assert any(method == 'POST' and path == '/api/media/browser-previews' for method, path in requests)
    assert not any('allow-network' in path for _, path in requests)
    assert not any(method == 'POST' and 'render' in path for method, path in requests)
    assert not errors


def test_assets_search_and_project_context_use_existing_contracts(surface):
    page, requests, errors = surface
    searches = []
    def search(route):
        searches.append(route.request.url)
        route.fulfill(json={'matches': [dict(asset_id=ASSET, revision=REV, filename='Workshop.mov',
            duration=4, provider='apple_photos', observation=dict(
                coverage='evidence_interval', start_seconds=1, end_seconds=3, value='Machining')),
            dict(asset_id='c'*64, revision=REV, filename='Speech.mov', duration=4, provider='apple_photos',
                 observation=dict(coverage='recognized_words', predicate='spoken_text',
                                  start_seconds=.5, end_seconds=2, value='Spoken explanation'))]})
    page.route('**/api/media/search?**', search)
    page.route('**/api/media/search/visual?**', search)
    navigate(page, 'Assets')
    page.locator('#mf-workspace-toolbar').get_by_label('Search assets').fill('machining')
    page.locator('#mf-workspace-toolbar').get_by_label('Search assets').press('Enter')
    def inspect(tile, evidence):
        tile.locator('.media-visual').click()
        page.get_by_role('button', name='Media actions').click()
        page.get_by_role('button', name='Inspect source evidence').click()
        dialog = page.get_by_role('dialog', name='Source evidence')
        expect(dialog).to_contain_text(evidence)
        dialog.get_by_role('button', name='Close inspection').click()
        page.get_by_role('button', name='Close preview').click()
    tile = page.locator('.mf-catalog-artwork .mf-tile').first
    expect(tile).not_to_contain_text('Indexed interval')
    inspect(tile, 'evidence_interval')
    page.get_by_label('Search evidence').select_option('visual')
    expect(page.locator('.mf-catalog-artwork .mf-tile').first).to_be_visible()
    assert '/search/visual?' in searches[-1]
    page.get_by_role('button', name='Moments', exact=True).click()
    inspect(page.locator('.mf-catalog-artwork .mf-tile').last, 'Spoken explanation')
    navigate(page, 'Projects')
    expect(page.get_by_role('heading', name='Projects', exact=True)).to_be_visible()
    expect(page.locator('#view-media-first [data-primary=projects]')).to_have_attribute('aria-current', 'page')
    navigate(page, 'Assets')
    expect(page.locator('#mf-workspace-toolbar').get_by_label('Search assets')).to_have_value('machining')
    assert not any(method == 'POST' and '/renders' in path for method, path in requests)
    assert not errors


def test_saved_project_explicit_timeline_handoff(surface):
    page, _, errors = surface
    revision, comp = 'f'*64, 'e'*64
    assets = [dict(asset_id=a*64, revision=REV, filename=a+'.mov',
                   source='apple_photos', media_type='video', duration=4) for a in 'ac']
    clips = [dict(clip_id=k*64, asset_id=a['asset_id'], revision=REV,
                  name=a['filename'], start=0, end=4) for k, a in zip('de', assets)]
    timeline = [dict(selection_id=c['clip_id'], source=dict(asset_id=a['asset_id'], revision=REV),
                     source_interval=dict(start=500000, end=1500000, rate=1000000),
                     timeline_start=i*1000000, duration=1000000)
                for i, (a, c) in enumerate(zip(assets, clips))]
    project = dict(name='Saved edit', composition_id=comp, revision_id=revision, source_stale=False,
                   source_names={a['asset_id']: a['filename'] for a in assets},
                   content=dict(timeline=timeline, duration=2000000, audio='preserve', captions=[],
                                output=dict(width=1920, height=1080, container='mp4', fit='contain',
                                            crop_confirmed=False)))
    writes = []
    def compositions(route):
        if route.request.method == 'POST':
            writes.append(route.request.post_data_json)
            route.fulfill(json=project)
        else:
            route.fulfill(json={'compositions': [project]})
    page.route('**/api/media/compositions', compositions)
    page.route('**/api/media/compositions/'+revision, lambda r: r.fulfill(json=project))
    page.route('**/api/media/clips', lambda r: r.fulfill(json={'clips': clips}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': assets}))
    feature_production(page, 'Saved edit')
    preview_production(page, 'Saved edit')
    page.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Open production').click()
    expect(page.locator('#composition-builder .edit-track .edit-clip')).to_have_count(2)
    assert not writes
    page.locator('#composition-builder .edit-save').click()
    page.wait_for_function('true')
    assert len(writes) == 1
    assert writes[0]['expected_revision'] == revision
    assert writes[0]['composition_id'] == comp
    assert writes[0]['selection_ids'] == [c['clip_id'] for c in clips]
    assert writes[0]['source_trims'] == [dict(start=500000, end=1500000)] * 2
    assert not errors


def test_library_curated_references_recall_without_writes(surface):
    page, requests, errors = surface
    page.route('**/api/media/clips', lambda r: r.fulfill(json={'clips': [
        dict(clip_id='e'*64, asset_id=ASSET, revision=REV, name='Kept detail', start=1, end=3),
        dict(clip_id='f'*64, asset_id=ASSET, revision='d'*64, name='Stale detail', start=1, end=2)]}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': [
        dict(asset_id=ASSET, revision=REV, filename='Workshop.mov', media_type='video', duration=4)]}))
    navigate(page, 'Library')
    page.get_by_role('button', name='Kept intervals').click()
    expect(page.locator('.mf-tile')).to_have_count(1)
    expect(page.get_by_text('Stale detail')).to_have_count(0)
    navigate(page, 'Home')
    navigate(page, 'Library')
    expect(page.locator('.mf-tile')).to_have_count(1)
    page.get_by_role('button', name='Collection shelf').click()
    expect(page.get_by_role('heading', name='Collection shelf')).to_be_visible()
    assert not any(method not in ('GET','HEAD') and path != '/api/media/library/atlas' for method, path in requests)
    assert not errors


def test_library_and_validated_compilation_share_asset_surfaces(surface, media):
    import hashlib
    page, requests, errors = surface
    video, poster = media
    source = dict(asset_id=ASSET, revision=REV, filename='Workshop.mov',
                  source='apple_photos', media_type='video', duration=4,
                  context={'description': 'Workshop footage'})
    photo = dict(asset_id='c'*32, revision=REV, filename='Workshop.jpg',
                 source='local', media_type='image', context={'description': 'Workshop photo'})
    revision, job_id = 'f'*64, '1'*32
    path = '/api/media/renders/' + job_id + '/files/video'
    job = dict(job_id=job_id, revision=revision, state='completed', artifact_present=True,
               playback_url=path, artifact={'sha256': hashlib.sha256(video).hexdigest()})
    composition = dict(name='Workshop sequence', revision_id=revision, content=dict(
        duration=8000000, timeline=[dict(source=dict(asset_id=c*64, revision=REV)) for c in 'ad']))
    page.route('**/api/media/library/index?**', lambda r: r.fulfill(json={'items': [source, photo], 'total': 2}))
    page.route('**/api/media/library/thumbnail/*?*',
               lambda r: r.fulfill(body=base64.b64decode(poster), content_type='image/jpeg'))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': [source, photo]}))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [composition]}))
    page.route('**/api/media/compositions/' + revision + '/renders?*', lambda r: r.fulfill(json={'jobs': [job]}))
    page.route('**/api/media/renders/' + job_id, lambda r: r.fulfill(json=job))
    page.route('**' + path, lambda r: r.fulfill(body=video, content_type='video/mp4'))
    navigate(page, 'Library')
    expect(page.get_by_role('heading', name='Library')).to_be_visible()
    page.get_by_role('button', name='Media index').click()
    expect(page.get_by_text('Photo', exact=True)).to_be_visible()
    page.wait_for_function("document.querySelector('#mf-content [data-asset-key^=\"cccc\"] .media-visual img')?.naturalWidth > 0")
    expect(page.get_by_role('button', name='Collection shelf')).to_be_visible()
    navigate(page, 'Projects')
    preview_production(page, 'Workshop sequence')
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.locator('.mf-tile[data-preview=true] video').evaluate('(v) => {window.sequenceVideo = v}')
    page.get_by_role('button', name='Close preview').click()
    expect(page.locator('#mf-content video')).to_have_count(0)
    assert [(method, path) for method, path in requests
            if method == 'POST' and ('render' in path or 'browser-previews' in path)] == []
    assert not errors


def test_unrendered_compilation_uses_one_video_and_composition_time(surface, media):
    page, requests, errors = surface
    video, _ = media
    ids = [c * 64 for c in 'ad']
    sources = [dict(asset_id=i, revision=REV, filename='Clip '+str(n)+'.mov',
                    source='local', media_type='video', duration=4) for n, i in enumerate(ids)]
    timeline = [dict(source=dict(asset_id=i, revision=REV),
                     source_interval=dict(start=500000, end=1700000),
                     timeline_start=n*1200000, duration=1200000) for n, i in enumerate(ids)]
    composition = dict(name='Two clips', revision_id='f'*64,
                       content=dict(timeline=timeline, duration=2400000, audio='preserve'))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [composition]}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': sources}))
    opened = []
    def preview(route):
        body = route.request.post_data_json
        opened.append(body)
        sid = ('c' if body['asset_id'] == ids[0] else 'e') * 48
        route.fulfill(json=dict(asset_id=body['asset_id'], revision=REV, session_id=sid,
            start=body['start'], end=body['end'], source_duration=4, state='ready',
            network_allowed=False, policy_managed=False, original_export=False,
            url='/api/media/browser-previews/'+sid+'/video'))
    page.route('**/api/media/browser-previews', preview)
    page.route('**/api/media/browser-previews/*/video',
               lambda r: r.fulfill(body=video, content_type='video/mp4'))
    navigate(page, 'Projects')
    preview_production(page, 'Two clips')
    dialog = page.locator('.mf-tile[data-preview=true]')
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    dialog.locator('video').evaluate('(v) => {window.sequenceElement=v}')
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] .mf-spatial-player')?.classList.contains('mf-spatial-player')")
    dialog.get_by_role('button', name='Pause video').click()
    dialog.get_by_label('Playback position').fill('1.4')
    page.wait_for_function("""() => document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2 &&
        Number(document.querySelector('.mf-tile[data-preview=true] [aria-label="Playback position"]')?.value) >= 1""")
    assert dialog.locator('video').evaluate('(v) => v === window.sequenceElement')
    dialog.get_by_label('Playback position').fill('0.8')
    page.wait_for_function("""() => Number(document.querySelector('.mf-tile[data-preview=true] [aria-label="Playback position"]')?.value) < 1""")
    dialog.get_by_role('button', name='Minimize player').click()
    dialog.get_by_role('button', name='Restore player').click()
    assert dialog.locator('video').evaluate('(v) => v === window.sequenceElement')
    page.get_by_role('button', name='Close preview').click()
    expect(page.locator('#mf-content video')).to_have_count(0)
    assert opened and all(body['profile'] == 'standard' for body in opened)
    assert not any(method == 'POST' and ('render' in path or 'allow-network' in path)
                   for method, path in requests)
    assert not errors


def test_compilation_does_not_approve_cloud_retrieval(surface):
    page, requests, errors = surface
    source = dict(asset_id=ASSET, revision=REV, filename='Cloud.mov', source='apple_photos',
                  media_type='video', duration=4)
    timeline = [dict(source=dict(asset_id=ASSET, revision=REV),
                     source_interval=dict(start=0, end=1000000), timeline_start=n*1000000,
                     duration=1000000) for n in range(2)]
    composition = dict(name='Cloud cut', revision_id='f'*64,
                       content=dict(timeline=timeline, duration=2000000, audio='preserve'))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [composition]}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': [source]}))
    def cloud(r):
        body = r.request.post_data_json
        r.fulfill(json=dict(**body, session_id=SESSION, state='network_required',
                            network_allowed=False, original_export=False, policy_managed=True))
    page.route('**/api/media/browser-previews', cloud)
    navigate(page, 'Projects')
    preview_production(page, 'Cloud cut')
    expect(page.get_by_text('Clip 1 unavailable · This video needs preparation before it can play.')).to_be_visible()
    assert not any('/allow-network' in path or '/renders' in path for _, path in requests)
    assert not errors


def test_assets_evidence_rails_and_observed_session_history(surface):
    page, _, errors = surface
    second = 'd' * 64
    sources = [dict(asset_id=i, revision=REV, filename=name, source='apple_photos',
                    media_type='video', duration=4, context={'description': name})
               for i, name in [(ASSET, 'Workshop.mov'), (second, 'Carving.mov'), ('e'*64, 'Tools.mov')]]
    clips = [dict(clip_id=str(n), asset_id=a['asset_id'], revision=REV, name=a['filename'],
                  start=.5, end=2, stale=False, review_topic='Woodwork')
                 for n, a in enumerate(sources[:2])]
    group = dict(relationship_id='e' * 64, title='Workshop evidence', sources=[
        dict(asset_id=a['asset_id'], revision=REV) for a in (sources[0], sources[2])])
    page.route('**/api/media/search?**', lambda r: r.fulfill(json={'matches': []}))
    page.route('**/api/media/clips', lambda r: r.fulfill(json={'clips': clips}))
    page.route('**/api/media/interval-suggestions', lambda r: r.fulfill(json={'suggestions': clips}))
    page.route('**/api/media/relationships/collections?*',
               lambda r: r.fulfill(json={'relationships': [group]}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': sources}))
    navigate(page, 'Assets')
    expect(page.locator('[data-kind="suggested:woodwork"] .mf-tile')).to_have_count(2)
    expect(page.locator('[data-kind="collection:' + 'e' * 64 + '"] .mf-tile')).to_have_count(2)
    expect(page.locator('[data-rail=recent]')).to_have_count(0)
    page.locator('[data-rail="suggested:woodwork"] .media-visual').first.click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.currentTime > 0")
    page.get_by_role('button', name='Close preview').click()
    navigate(page, 'Home')
    navigate(page, 'Assets')
    expect(page.locator('[data-rail="rail:recently_watched"]')).to_have_count(0)
    assert not errors


def test_rail_registry_evidence_ranking_and_authorization(surface):
    page, requests, errors = surface
    second = 'd' * 64
    def search(route):
        rows = [
            dict(asset_id=i, revision=REV, filename=n, duration=4, provider='apple_photos',
                 score=score, node_id=key, signals={'lexical': {'rank': 1}}, observation=dict(predicate='sampled_video_description',
                 coverage='sampled_frames', value=value))
            for i, n, score, key, value in [
                (second, 'Second.mov', 1, 'z', 'CNC machining'),
                (ASSET, 'First.mov', 2, 'a', 'Workshop carving'),
                (ASSET, 'Duplicate.mov', 1, 'b', 'Workshop carving'),
                ('e'*64, 'Unrelated.mov', 5, 'c', 'A beach')]]
        route.fulfill(json={'matches': rows if 'woodworking' in route.request.url else []})
    page.route('**/api/media/search?**', search)
    denied = []
    def forbidden(route):
        denied.append(True)
        route.fulfill(status=403, json={'detail': 'Forbidden'})
    page.route('**/api/media/private-review-queue?**', forbidden)
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [
        dict(name='Current cut', revision_id='f'*64, content=dict(duration=4000000,
            timeline=[dict(source=dict(asset_id=ASSET, revision=REV))])),
        dict(name='Stale cut', revision_id='e'*64, content=dict(duration=4000000,
            timeline=[dict(source=dict(asset_id=ASSET, revision='c'*64))]))]}))
    navigate(page, 'Assets')
    rail = page.locator('[data-rail="rail:workshop"]')
    expect(rail.locator('.mf-tile')).to_have_count(3)
    keys = rail.locator('.mf-tile').evaluate_all('(ns) => ns.map(n => n.dataset.assetKey)')
    # Distinct source covers precede a compilation using the first source.
    assert keys[0].startswith(ASSET) and keys[1].startswith(second) and keys[2].startswith('compilation:')
    assert 'Stale cut' not in rail.inner_text()
    stock = page.locator('[data-kind="rail:stock_candidates"]')
    stock.evaluate("""async n => {
      for(let i=0;i<40&&n.dataset.loading==='true'&&!n.hidden;i++){
        n.scrollIntoView({block:'center',behavior:'instant'});
        await new Promise(requestAnimationFrame);
      }
    }""")
    expect(stock).to_be_hidden()
    assert denied
    assert page.locator('[data-kind="rail:favorites"], [data-kind="rail:recently_added"], '
                        '[data-kind="rail:recently_watched"]').count() == 0
    assert not any(method == 'POST' and ('preview' in path or 'render' in path) for method, path in requests)
    assert not errors


def test_private_stock_rail_rechecks_authorization_on_next_page(surface):
    page, _, errors = surface
    offsets = []
    def queue(route):
        from urllib.parse import parse_qs
        offset = int(parse_qs(urlsplit(route.request.url).query)['offset'][0])
        offsets.append(offset)
        if offset:
            return route.fulfill(status=403, json={'detail': 'Access revoked'})
        return route.fulfill(json={'profile': 'blackbox_stock', 'next_offset': 17, 'items': [
            *[dict(profile='blackbox_stock', review_scope='private', review_state='private_review_only',
                 evidence_id='e'*64, asset=dict(asset_id=f'{n+1:064x}', revision=REV, filename=f'Private {n}.mov',
                 source='apple_photos', media_type='video', duration=4)) for n in range(8)],
            dict(profile='blackbox_stock', review_scope='public', review_state='private_review_only',
                 evidence_id='f'*64, asset=dict(asset_id='d'*64, revision=REV, filename='Excluded.mov'))]})
    page.route('**/api/media/private-review-queue?**', queue)
    navigate(page, 'Assets')
    stock = page.locator('[data-kind="rail:stock_candidates"]')
    stock.evaluate("""async n => {
      for(let i=0;i<50&&n.dataset.loading==='true'&&!n.hidden;i++){
        n.scrollIntoView({block:'center',behavior:'instant'});await new Promise(requestAnimationFrame);
      }
    }""")
    expect(stock.locator('.mf-tile')).to_have_count(8)
    expect(stock.locator('.mf-tile').first).not_to_contain_text('Private review')
    stock.locator('.mf-tile .media-visual').first.click()
    page.get_by_role('button', name='Media actions').click()
    page.get_by_role('button', name='Inspect source evidence').click()
    dialog = page.get_by_role('dialog', name='Source evidence')
    expect(dialog).to_contain_text('Private review · rights unknown')
    dialog.get_by_role('button', name='Close inspection').click()
    page.get_by_role('button', name='Close preview').click()
    stock.locator('.mf-rail-scroll').evaluate('(n) => {n.scrollLeft=n.scrollWidth}')
    expect(stock).to_be_hidden()
    expect(stock.locator('.mf-tile')).to_have_count(0)
    assert offsets == [0, 17]
    assert not errors


def test_semantic_retrieval_diversity_and_ranked_browse(surface):
    page, _, errors = surface
    from urllib.parse import parse_qs

    def search(route):
        query = parse_qs(urlsplit(route.request.url).query)['query'][0]
        if 'woodworking' in query or 'landscapes' in query:
            ids = [ASSET, 'd'*64]
        elif 'electronic' in query:
            ids = ['e'*64, 'f'*64]
        else:
            ids = []
        route.fulfill(json={'matches': [dict(asset_id=i, revision=REV, filename=f'{i[0]}.mov',
            provider='apple_photos', duration=4, score=2-n/10, node_id=i,
            signals={'semantic': .65}, observation=dict(predicate='sampled_video_description',
                coverage='sampled_frames', value=('An electronic circuit board' if i in ('e'*64,'f'*64)
                else 'A woodworking cutting tool removes material from a hardwood blank')))
            for n, i in enumerate(ids)]})

    page.route('**/api/media/search?**', search)
    page.evaluate('window.endMediaFirstSession()')
    navigate(page, 'Assets')
    workshop = page.locator('[data-kind="rail:workshop"]')
    expect(workshop.locator('.mf-tile')).to_have_count(2)
    expect(workshop.locator('.mf-tile').first).not_to_contain_text('Semantic match')
    workshop.locator('.mf-tile .media-visual').first.click()
    page.get_by_role('button', name='Media actions').click()
    page.get_by_role('button', name='Inspect source evidence').click()
    dialog = page.get_by_role('dialog', name='Source evidence')
    expect(dialog).to_contain_text('Semantic match')
    dialog.get_by_role('button', name='Close inspection').click()
    page.get_by_role('button', name='Close preview').click()
    expect(page.locator('[data-kind="rail:nature"]')).to_be_hidden()
    page.locator('[data-kind="rail:engineering"]').evaluate('(n) => {n.scrollIntoView();return n.loadRail()}')
    expect(page.locator('[data-kind="rail:engineering"] .mf-tile')).to_have_count(2)
    workshop.get_by_role('button', name='Browse ranked matches ›').click()
    expect(page.get_by_text('2 ranked matches on this page · search limited to 50 hits')).to_be_visible()
    assert not errors


def test_rail_automatically_windows_and_restores(surface):
    page, _, errors = surface
    def search(route):
        if 'woodworking' not in route.request.url:
            return route.fulfill(json={'matches': []})
        route.fulfill(json={'matches': [dict(asset_id=f'{n+1:064x}', revision=REV,
            filename=f'Clip {n}.mov', provider='apple_photos', duration=4, score=50-n,
            node_id=f'{n:064x}', signals={'semantic': .5}, observation=dict(
                predicate='sampled_video_description', coverage='sampled_frames', value='A woodworking cutting tool'))
            for n in range(50)]})
    page.route('**/api/media/search?**', search)
    navigate(page, 'Assets')
    rail = page.locator('[data-rail="rail:workshop"]')
    expect(rail.locator('.mf-tile')).to_have_count(8)
    for _ in range(3):
        rail.evaluate('(n) => {n.scrollLeft=n.scrollWidth}')
        page.wait_for_timeout(200)
    assert rail.locator('.mf-tile').count() <= 24
    assert int(rail.get_attribute('data-page')) > 0
    left = rail.evaluate('(n) => n.scrollLeft')
    navigate(page, 'Home')
    navigate(page, 'Assets')
    expect(rail.locator('.mf-tile').first).to_be_attached()
    page.wait_for_function("x => Math.abs(document.querySelector('[data-rail=\"rail:workshop\"]').scrollLeft-x)<3", arg=left)
    assert rail.evaluate("n => {const r=n.getBoundingClientRect();return [...n.querySelectorAll('.mf-tile')].some(t=>{const b=t.getBoundingClientRect();return b.right>r.left&&b.left<r.right})}")
    rail.evaluate('(n) => {n.scrollLeft=0}')
    page.wait_for_function("document.querySelector('[data-rail=\"rail:workshop\"]').dataset.page === '0'")
    assert rail.locator('.mf-tile').count() <= 24
    assert not errors


def test_assets_restore_vertical_rail_anchor_after_navigation(surface):
    page, _, errors = surface

    def search(route):
        from urllib.parse import parse_qs
        query = parse_qs(urlsplit(route.request.url).query)['query'][0]
        category = next((i for i, term in enumerate(
            ('woodworking', 'natural landscapes', 'electronic', 'spoken explanation'), 1)
            if query.startswith(term)), 0)
        route.fulfill(json={'matches': [
            dict(asset_id=f'{category * 100 + n:064x}', revision=REV,
                 filename=f'Category {category} clip {n}', provider='apple_photos',
                 duration=4, score=20-n, signals={'semantic': .5},
                 observation=dict(predicate='spoken_text' if category == 4 else
                                  'sampled_video_description', coverage='sampled_frames',
                 value={1:'A woodworking workshop',2:'A mountain landscape',3:'A circuit board with wiring',
                        4:'A spoken explanation of the process'}.get(category,'')))
            for n in range(8)] if category else []})

    page.route('**/api/media/search?**', search)
    page.evaluate('window.endMediaFirstSession()')
    navigate(page, 'Assets')
    rail = page.locator('[data-kind="rail:engineering"]')
    rail.evaluate('(n) => {n.scrollIntoView();return n.loadRail()}')
    expect(rail.locator('.mf-tile')).to_have_count(8)
    rail.evaluate('(n) => window.scrollBy(0, n.getBoundingClientRect().top - 120)')
    top = rail.evaluate('(n) => n.getBoundingClientRect().top')
    navigate(page, 'Home')
    navigate(page, 'Assets')
    expect(rail.locator('.mf-tile')).to_have_count(8)
    page.wait_for_function(
        'top => Math.abs(document.querySelector(\'[data-kind="rail:engineering"]\').getBoundingClientRect().top-top)<4',
        arg=top)
    assert not errors


def test_assets_restore_scroll_after_legacy_manager(surface):
    page, _, errors = surface
    def search(route):
        from urllib.parse import parse_qs
        query = parse_qs(urlsplit(route.request.url).query)['query'][0]
        concept = ('A woodworking workshop' if query.startswith('woodworking') else
                   'A mountain landscape' if query.startswith('natural landscapes') else
                   'A circuit board with wiring' if query.startswith('electronic') else '')
        route.fulfill(json={'matches': [
            dict(asset_id=f'{sum(map(ord, query))*100+n:064x}', revision=REV, filename=f'Clip {n}',
                 provider='apple_photos', duration=4, score=20-n, signals={'semantic': .5},
                 observation=dict(predicate='sampled_video_description', coverage='sampled_frames',
                                  value=concept))
            for n in range(8)] if concept else []})
    page.route('**/api/media/search?**', search)
    navigate(page, 'Assets')
    scroll = page.locator('.mf-workspace-scroll')
    expect(page.locator('.mf-asset-rail:not([hidden]) .mf-tile').first).to_be_visible()
    scroll.evaluate('(n) => {n.scrollTop = 400}')
    before = scroll.evaluate('(n) => n.scrollTop')
    assert before > 0
    page.get_by_label('Open workspace menu').click()
    page.get_by_role('button', name='Source library manager').click()
    page.locator('[data-view="media-first"]').evaluate('(b) => b.click()')
    page.wait_for_function('top => Math.abs(document.querySelector(".mf-workspace-scroll").scrollTop-top)<3', arg=before)
    assert not errors


def test_mixed_artwork_geometry_is_invariant_during_preview(surface, media):
    page, _, errors = surface
    ids = [f'{i + 1:064x}' for i in range(256)]
    sources = [dict(asset_id=i, revision=REV, filename=f'Source {n}.mov', source='local',
                    media_type='video', duration=4, context={'description': f'Source {n}'})
               for n, i in enumerate(ids)]
    clips = [dict(clip_id=str(n), asset_id=a['asset_id'], revision=REV, name=a['filename'],
                  start=0, end=2, stale=False, review_topic='Workshop')
             for n, a in enumerate(sources[:2])]
    comps = [dict(name=f'{n} sources', revision_id=f'{n:064x}', content=dict(duration=n*1000000,
        timeline=[dict(source=dict(asset_id=i, revision=REV), source_interval=dict(start=0, end=1000000),
                       timeline_start=j*1000000, duration=1000000) for j, i in enumerate(ids[:n])]))
             for n in (2, 4, 9, 256)]
    page.route('**/api/media/clips', lambda r: r.fulfill(json={'clips': clips}))
    page.route('**/api/media/interval-suggestions', lambda r: r.fulfill(json={'suggestions': clips}))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': comps}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': sources}))
    opened = []
    def playback(r):
        body = r.request.post_data_json
        opened.append(body['asset_id'])
        sid = 'c' * 48
        r.fulfill(json=dict(asset_id=body['asset_id'], revision=REV, session_id=sid,
            start=body['start'], end=body['end'], source_duration=4, state='ready',
            network_allowed=False, policy_managed=False, original_export=False,
            url='/api/media/browser-previews/'+sid+'/video'))
    page.route('**/api/media/browser-previews', playback)
    page.route('**/api/media/browser-previews/*/video',
               lambda r: r.fulfill(body=media[0], content_type='video/mp4'))
    navigate(page, 'Assets')
    rail = page.locator('[data-rail="suggested:workshop"]')
    expect(rail.locator('.mf-tile')).to_have_count(6)
    large = rail.locator('.mf-tile').filter(has=page.get_by_role('button', name='Open 256 sources'))
    large.scroll_into_view_if_needed()
    expect(large.locator('.mf-production-mosaic img')).to_have_count(4)
    expect(large.get_by_role('img', name='Compilation, 256 clips')).to_be_attached()
    expect(large.get_by_text('4:16', exact=True)).to_be_attached()
    rail.scroll_into_view_if_needed()
    rail.get_by_role('button', name='Open 4 sources').scroll_into_view_if_needed()
    page.wait_for_function("document.querySelector('[data-rail=\"suggested:workshop\"] [data-count=\"4\"]')")
    for width in (390, 1440):
        page.set_viewport_size({'width': width, 'height': 900})
        page.wait_for_function('(width) => innerWidth === width && matchMedia("(max-width:600px)").matches === (width <= 600)', arg=width)
        target = rail.get_by_role('button', name='Open 4 sources')
        target.scroll_into_view_if_needed()
        page.evaluate('() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
        assert rail.locator('.mf-tile button:visible, .mf-tile input:visible').count() == 0
        def geometry():
            return rail.evaluate("""r => {
              const rect=n=>{const b=n.getBoundingClientRect();return [b.x,b.y,b.width,b.height]};
              const section=r.closest('.mf-asset-rail'), next=section.nextElementSibling;
              return {tiles:[...r.querySelectorAll('.mf-tile')].map(rect),rail:rect(r),
                next:next?rect(next):null,scroll:r.scrollLeft,window:[scrollX,scrollY]};
            }""")
        before = geometry()
        target.click()
        expect(page.locator('.mf-tile[data-preview=true]')).to_have_count(1)
        page.evaluate('() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
        assert geometry() == before
        page.get_by_role('button', name='Expand video').click()
        expect(page.locator('.mf-spatial-player:popover-open')).to_have_count(1)
        assert geometry() == before
        page.get_by_role('button', name='Exit fullscreen').click()
        expect(page.locator('.mf-spatial-player:popover-open')).to_have_count(0)
        assert geometry() == before
        page.get_by_role('button', name='Close preview').click()
        assert geometry() == before
        expect(page.locator('.mf-tile[data-preview=true]')).to_have_count(0)
    large.get_by_role('button', name='Open 256 sources').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    active = page.locator('.mf-tile[data-preview=true]')
    active.locator('video').evaluate('(v) => {window.largeVideo=v}')
    page.get_by_role('button', name='Pause video').click()
    active.get_by_label('Playback position').fill('1.2')
    page.wait_for_function("""() => window.largeVideo?.readyState >= 2 &&
      window.largeVideo.getAttribute('src')?.includes('/browser-previews/')""")
    assert ids[1] in opened
    assert active.locator('video').evaluate('(v) => v === window.largeVideo')
    page.get_by_role('button', name='Close preview').click()
    assert not errors


def test_catalog_touch_preview_preserves_rail_geometry(surface):
    page, _, errors = surface
    navigate(page, 'Assets')
    rail = page.locator('[data-rail="rail:workshop"]')
    target = rail.get_by_role('button', name='Open Workshop footage')
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    def geometry():
        return rail.evaluate("""r => {
          const rect=n=>{const b=n.getBoundingClientRect();return [b.x,b.y,b.width,b.height]};
          return {art:rect(r.querySelector('.media-visual')),rail:rect(r),
            next:rect(r.closest('.mf-asset-rail').nextElementSibling),
            scroll:[scrollX,scrollY,r.scrollLeft]};
        }""")
    before = geometry()
    cdp = page.context.new_cdp_session(page)
    cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart',
        'touchPoints': [{'x': box['x'] + box['width']/2, 'y': box['y'] + box['height']/2}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    assert geometry() == before
    page.get_by_role('button', name='Close preview').click()
    assert geometry() == before
    cdp.detach()
    assert not errors


def test_catalog_keyboard_and_viewport_fallback_preserve_geometry(surface):
    page, _, errors = surface
    navigate(page, 'Assets')
    rail = page.locator('[data-rail="rail:workshop"]')
    target = rail.get_by_role('button', name='Open Workshop footage')
    target.focus()
    page.evaluate("Object.defineProperty(document,'fullscreenEnabled',{value:false,configurable:true})")
    def geometry():
        return page.evaluate("""() => {
          const rect=n=>{const b=n.getBoundingClientRect();return [b.x,b.y,b.width,b.height]};
          const rail=document.querySelector('[data-rail="rail:workshop"]'),section=rail.closest('.mf-asset-rail');
          return {tiles:[...rail.querySelectorAll('.mf-tile')].map(rect),rail:rect(rail),
            next:rect(section.nextElementSibling),scroll:rail.scrollLeft,window:[scrollX,scrollY]};
        }""")
    before = geometry()
    target.press('Enter')
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    assert geometry() == before
    page.get_by_role('button', name='Expand video').click()
    expect(page.locator('.mf-spatial-player:popover-open')).to_have_count(1)
    assert geometry() == before
    page.keyboard.press('Escape')
    expect(page.locator('.mf-spatial-player:popover-open')).to_have_count(0)
    assert geometry() == before
    page.get_by_role('button', name='Close preview').click()
    assert geometry() == before
    expect(target).to_be_focused()
    assert not errors


def test_inline_play_review_keep_and_compose(surface):
    page, requests, errors = surface
    navigate(page, 'Assets')
    card = page.locator('[data-rail="rail:workshop"] .mf-media').first
    expect(card.locator('.media-visual img')).to_be_visible()
    card.locator('.media-visual').click()
    preview = page.locator('.mf-tile[data-preview=true]')
    expect(preview).to_be_visible()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    preview.get_by_label('Playback position').fill('1.25')
    preview.get_by_role('button', name='Pause video').click()
    preview_action(page, 'Review interval')
    expect(page.get_by_role('heading', name='Review footage')).to_be_visible()
    page.get_by_text('Precise times', exact=True).click()
    page.get_by_role('spinbutton', name='In (seconds)').fill('0.5')
    page.get_by_role('spinbutton', name='Out (seconds)').fill('2.5')
    page.get_by_role('button', name='Keep interval').click()
    expect(page.get_by_text('Interval kept in saved selections.')).to_be_visible()
    page.get_by_role('button', name='Go back').click()
    page.locator('[data-rail="rail:workshop"]').get_by_role('button', name='Open Workshop footage').click()
    preview_action(page, 'Add to project')
    page.get_by_role('button', name='Add to project').click()
    expect(page.locator('#view-media-first #composition-builder')).to_be_visible()
    assert any(path == '/api/media/browser-previews' and method == 'POST' for method, path in requests)
    assert not any('allow-network' in path for _, path in requests)
    assert not errors


def test_selected_inline_play_offers_preparation_without_cloud_retrieval(surface, media):
    page, requests, errors = surface
    video, _ = media
    opened, approved, attempts = {}, [], []
    def prepare(route):
        body = route.request.post_data_json
        attempts.append(body)
        opened.update(body)
        route.fulfill(json=dict(**body, session_id=SESSION, state='network_required',
            network_allowed=False, policy_managed=False, original_export=False))
    def approve(route):
        assert opened['asset_id'] == ASSET and opened['profile'] == 'standard'
        approved.append(opened['asset_id'])
        route.fulfill(json=dict(**opened, session_id=SESSION, state='ready', source_duration=4,
            network_allowed=True, policy_managed=True, original_export=False,
            url='/api/media/browser-previews/'+SESSION+'/video'))
    page.route('**/api/media/browser-previews', prepare)
    page.route('**/api/media/browser-previews/'+SESSION+'/allow-network', approve)
    page.route('**/api/media/browser-previews/'+SESSION+'/video',
               lambda route: route.fulfill(body=video, content_type='video/mp4'))
    navigate(page, 'Assets')
    card = page.locator('[data-rail="rail:workshop"] .mf-media').first
    expect(card.locator('.media-visual img')).to_be_visible()
    # Viewport speculation may probe an existing cache. It must never
    # request network access or acquire a source before explicit intent.
    assert all(a.get('cache_only') is True for a in attempts)
    assert not approved
    card.locator('.media-visual').click()
    active = page.locator('.mf-tile[data-preview=true]')
    active.get_by_role('button', name='Media actions').click()
    expect(page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Prepare for playback')).to_be_visible()
    assert not approved
    assert all(a.get('asset_id') == ASSET for a in attempts if not a.get('cache_only'))
    assert not errors


def test_source_availability_is_checked_only_on_request(surface):
    page, requests, errors = surface
    checks = []
    def availability(route):
        checks.append(route.request.post_data_json)
        route.fulfill(json={'state':'local', 'availability':{'preview':'server_cached', 'playback_state':'proxy_ready'}})
    page.route('**/api/media/source-availability', availability)
    navigate(page, 'Assets')
    card = page.locator('[data-rail="rail:workshop"] .mf-media').first
    card.locator('.media-visual').click()
    active = page.locator('.mf-tile[data-preview=true]')
    active.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Inspect source evidence').click()
    inspector = page.get_by_role('dialog', name='Source evidence')
    inspector.get_by_text('Source availability', exact=True).click()
    assert not checks
    inspector.get_by_role('button', name='Check source').click()
    expect(inspector.get_by_text('Proxy ready')).to_be_visible()
    assert checks == [{'asset_id': ASSET, 'revision': REV}]
    assert not errors


def test_selection_survives_paging_and_review(surface):
    page, requests, errors = surface
    assets = [dict(asset_id=f'{i:064x}', revision=REV, filename=f'Clip {i}.mov',
                   source='apple_photos', media_type='video', duration=4,
                   context={'description': f'Clip {i}'}) for i in range(30)]

    def catalog(route):
        from urllib.parse import parse_qs
        offset = int(parse_qs(urlsplit(route.request.url).query).get('offset', ['0'])[0])
        from urllib.parse import parse_qs
        limit = int(parse_qs(urlsplit(route.request.url).query).get('limit', ['24'])[0])
        route.fulfill(json={'assets': assets[offset:offset + limit], 'items': assets[offset:offset + limit], 'total': len(assets), 'sources': []})

    page.route('**/api/assets?**', catalog)
    page.route('**/api/media/library/index?**', catalog)
    page.get_by_role('button', name='Create a production').click()
    select_asset(page, 'Clip 0')
    page.locator('.mf-assets-grid-pages .mf-workspace-sentinel').evaluate('(n) => n.scrollIntoView()')
    page.get_by_role('button', name='Open Clip 12').wait_for()
    select_asset(page, 'Clip 24')
    page.get_by_role('button', name='Review selected footage').click()
    expect(page.get_by_role('heading', name='Clip 0', exact=True)).to_be_visible()
    page.get_by_text('Precise times', exact=True).click()
    page.get_by_role('spinbutton', name='In (seconds)').fill('0.75')
    page.get_by_role('button', name='Next', exact=True).click()
    expect(page.get_by_role('heading', name='Clip 24', exact=True)).to_be_visible()
    page.get_by_role('button', name='Previous', exact=True).click()
    page.get_by_text('Precise times', exact=True).click()
    expect(page.get_by_role('spinbutton', name='In (seconds)')).to_have_value('0.75')
    page.get_by_role('button', name='Go back').click()
    expect(page.get_by_text('2 selected')).to_be_visible()
    assert not any('allow-network' in path for _, path in requests)
    assert not errors


def test_kept_interval_and_saved_delivery_recall(surface):
    page, requests, errors = surface
    clip = dict(clip_id='d' * 64, asset_id=ASSET, revision=REV, start=.5, end=2.5, name='Kept workshop')
    timeline = [dict(selection_id=clip['clip_id'], source=dict(asset_id=ASSET, revision=REV),
                     source_interval=dict(start=500000, end=2500000, rate=1000000),
                     timeline_start=i * 2000000, duration=2000000) for i in range(2)]
    composition = dict(name='Saved workshop', composition_id='e' * 64, revision_id='f' * 64,
        source_stale=False, source_names={ASSET: 'Workshop.mov'},
        content=dict(timeline=timeline, duration=4000000, captions=[], audio='preserve',
                     output=dict(width=1920, height=1080, container='mp4', fit='contain', crop_confirmed=False)))

    page.route('**/api/media/clips', lambda r: r.fulfill(json={'clips': [clip]}))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [composition]}))
    page.route('**/api/media/compositions/*/renders?*',
               lambda r: r.fulfill(json={'revision': composition['revision_id'], 'jobs': [], 'executor_available': False}))
    page.get_by_role('button', name='Kept intervals').click()
    expect(page.get_by_text('Kept workshop')).to_be_visible()
    page.get_by_role('button', name='Add to project').click()
    expect(page.locator('#view-media-first #composition-builder')).to_be_visible()
    expect(page.get_by_text('Kept interval added to sequence')).to_be_visible()
    navigate(page, 'Deliver')
    page.get_by_role('button', name='Saved workshop').click()
    page.get_by_role('button', name='YouTube Shorts').click()
    expect(page.locator('#view-media-first .mf-render')).to_be_visible()
    assert page.get_by_role('button', name='YouTube Shorts').get_attribute('aria-pressed') == 'true'
    assert not any(method == 'POST' and '/renders' in path for method, path in requests)
    assert not errors


def test_compose_two_sources_and_save_exact_revisions(surface):
    page, requests, errors = surface
    assets = [dict(asset_id=letter * 64, revision=REV, filename=f'Source {letter}.mov',
                   source='apple_photos', media_type='video', duration=4,
                   context={'description': f'Source {letter}'}) for letter in ('a', 'c')]
    submitted = []

    def clips(route):
        body = route.request.post_data_json
        submitted.append(body)
        route.fulfill(json={'clip_id': ('d' if body['asset_id'] == assets[0]['asset_id'] else 'e') * 64})

    saved = []

    def compositions(route):
        if route.request.method == 'POST':
            saved.append(route.request.post_data_json)
            route.fulfill(json={'revision_id': 'f' * 64})
        else:
            route.fulfill(json={'compositions': []})

    page.route('**/api/assets?**', lambda r: r.fulfill(json={'assets': assets, 'sources': []}))
    page.route('**/api/media/library/index?**', lambda r: r.fulfill(json={'items': assets, 'total': len(assets)}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': assets}))
    page.route('**/api/media/clips', clips)
    page.route('**/api/media/compositions', compositions)
    page.get_by_role('button', name='Create a production').click()
    for index, letter in enumerate(('a', 'c')):
        if index == 0:
            review_asset(page, f'Source {letter}')
            page.get_by_role('button', name='Add to project').click()
        else:
            page.locator('.edit-media-drawer').get_by_role('button', name=f'Open Source {letter}.mov', exact=True).click()
        page.locator('#composition-builder .edit-commit').click()
        if index == 0:
            page.get_by_role('button', name='Add source').click()
    page.get_by_role('textbox', name='Production name').fill('Workshop story')
    page.get_by_role('button', name='Save composition').click()
    expect(page.get_by_text('Draft saved')).to_be_visible()
    assert [s['asset_id'] for s in submitted] == [a['asset_id'] for a in assets]
    assert all(s['revision'] == REV for s in submitted)
    assert saved[0]['name'] == 'Workshop story'
    assert saved[0]['selection_ids'] == ['d' * 64, 'e' * 64]
    assert not any(method == 'POST' and '/renders' in path for method, path in requests)
    assert not errors


def test_related_discovery_uses_current_evidence_intervals(surface):
    page, requests, errors = surface
    other = dict(asset_id='c' * 64, revision=REV, filename='Other.mov', source='apple_photos',
                 media_type='video', duration=4, context={'description': 'Other angle'})
    page.route('**/api/media/assets/*/seed-discovery?*', lambda r: r.fulfill(json={
        'seed_asset_id': ASSET, 'seed_revision': REV,
        'sources': [{'asset_id': other['asset_id'], 'revision': REV}],
        'scene_intervals': [{'asset_id': other['asset_id'], 'revision': REV, 'start_us': 1000000,
                             'end_us': 3000000, 'excerpt': 'Indexed observation'}]}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': [other]}))
    page.get_by_role('button', name='Create a production').click()
    review_asset(page, 'Workshop footage')
    page.get_by_text('Source details & evidence').click()
    page.get_by_role('button', name='Find related footage').click()
    review_asset(page, 'Other angle')
    page.get_by_text('Precise times', exact=True).click()
    expect(page.get_by_role('spinbutton', name='In (seconds)')).to_have_value('1')
    expect(page.get_by_role('spinbutton', name='Out (seconds)')).to_have_value('3')
    assert not any('allow-network' in path for _, path in requests)
    assert not errors


def test_spatial_review_and_contextual_navigation(surface):
    page, requests, errors = surface
    page.set_viewport_size({'width': 1440, 'height': 900})
    page.get_by_role('button', name='Create a production').click()
    assert not page.locator('#mf-nav').is_visible()
    review_asset(page, 'Workshop footage')
    media = page.locator('.mf-review-media').bounding_box()
    inspector = page.locator('.mf-review-context').bounding_box()
    assert media['x'] + media['width'] < inspector['x']
    page.get_by_role('button', name='Play video').click()
    expect(page.get_by_role('button', name='Pause video')).to_be_visible()
    page.get_by_role('button', name='Pause video').click()
    expect(page.locator('.mf-review video')).to_have_js_property('controls', False)
    page.get_by_role('button', name='Unmute audio').click()
    expect(page.locator('.mf-review video')).to_have_js_property('muted', False)
    page.get_by_role('button', name='Mute audio').click()
    page.get_by_label('Playback position').fill('1.5')
    assert abs(page.locator('.mf-review video').evaluate('(v) => v.currentTime') - 1.5) < .2
    page.locator('.mf-review video').evaluate('(v) => {window.reviewVideo = v}')
    page.get_by_role('button', name='Expand video').click()
    page.wait_for_function('!!document.fullscreenElement')
    page.get_by_role('button', name='Exit fullscreen').click()
    page.wait_for_function('!document.fullscreenElement')
    assert page.locator('.mf-review video').evaluate('(v) => v === window.reviewVideo && v.paused')
    page.get_by_role('button', name='Add to project').click()
    expect(page.get_by_label('Sequence sources')).to_be_visible()
    expect(page.get_by_label('Selected clip')).to_be_visible()
    page.evaluate('window.scrollTo(0, 0)')
    toolbar = page.locator('#view-media-first .edit-toolbar').bounding_box()
    assert toolbar['y'] + toolbar['height'] <= 900
    page.set_viewport_size({'width': 390, 'height': 844})
    assert not page.get_by_label('Sequence sources').is_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not errors


def test_discovery_filter_uses_existing_search_contract(surface):
    page, requests, errors = surface
    searches = []
    def search(route):
        searches.append(route.request.url)
        route.fulfill(json={'matches': []})
    page.route('**/api/media/search?*', search)
    page.get_by_role('button', name='Create a production').click()
    page.locator('#view-media-first .mf-search input').fill('forest')
    page.locator('#view-media-first').get_by_label('Search filters').click()
    page.locator('#view-media-first').get_by_label('Search orientation').select_option('portrait')
    expect(page.get_by_text('No matching current assets in this context.', exact=False)).to_be_visible()
    from urllib.parse import parse_qs
    assert parse_qs(urlsplit(searches[-1]).query)['orientation'] == ['portrait']
    assert not any('allow-network' in path for _, path in requests)
    assert not errors


def test_selected_production_opens_validated_preview_without_reselection(surface, media):
    page, requests, errors = surface
    video, _ = media
    revision, job_id = 'f' * 64, '1' * 32
    timeline = [dict(selection_id='d' * 64, source=dict(asset_id=ASSET, revision=REV),
                     source_interval=dict(start=0, end=4000000, rate=1000000),
                     timeline_start=0, duration=4000000)]
    composition = dict(name='Saved workshop', composition_id='e' * 64, revision_id=revision,
        source_stale=False, source_names={ASSET: 'Workshop.mov'}, content=dict(timeline=timeline, duration=4000000, captions=[],
        audio='preserve', output=dict(width=1920, height=1080, container='mp4', fit='contain')))
    path = '/api/media/renders/' + job_id + '/files/video'
    job = dict(job_id=job_id, revision=revision, state='completed', progress=1,
        artifact_present=True, playback_url=path, download_url=path + '?download=true',
        artifact=dict(sha256='a' * 64, bytes=len(video), width=320, height=180, duration_us=4000000))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [composition]}))
    page.route('**/api/media/compositions/*/renders?*', lambda r: r.fulfill(json={
        'revision': revision, 'jobs': [job], 'executor_available': True}))
    page.route('**/api/media/renders/' + job_id, lambda r: r.fulfill(json=job))
    page.route('**' + path + '*', lambda r: r.fulfill(body=video, content_type='video/mp4'))
    page.get_by_role('button', name='Create a production').click()
    feature_production(page, 'Saved workshop')
    preview_production(page, 'Saved workshop')
    page.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Prepare delivery').click()
    preview = page.locator('.mf-delivery-preview video')
    expect(preview).to_be_visible()
    expect(page.get_by_text('Validated render preview')).to_be_visible()
    expect(preview).to_have_js_property('controls', False)
    expect(page.locator('.mf-deliverable-surface').get_by_label('Playback position')).to_be_visible()
    expect(page.get_by_role('heading', name='Production readiness')).to_be_visible()
    assert not page.get_by_label('Saved render history').is_visible()
    page.get_by_text('Review saved sequence on Mac', exact=True).click()
    expect(page.get_by_role('button', name='Check native sequence preparation')).to_be_visible()
    assert not page.get_by_label('Saved production').count()
    assert not any(method == 'POST' and '/renders' in p for method, p in requests)
    page.get_by_role('button', name='Go back').click()
    assert not preview.count()
    expect(page.get_by_role('heading', name='What are we making?')).to_be_visible()
    preview_production(page, 'Saved workshop')
    expect(page.get_by_role('button', name='Media actions')).to_be_visible()
    assert not any(method == 'POST' and '/renders' in p for method, p in requests)
    assert not errors


def test_poster_selection_and_kept_category(surface):
    page, requests, errors = surface
    page.get_by_role('button', name='Create a production').click()
    poster = page.locator('.mf-grid .media-visual').first
    poster.click(position={'x': 40, 'y': 40})
    preview_action(page, 'Select for composition')
    expect(page.locator('.mf-tile[data-selected=true]')).to_have_count(1)
    expect(page.get_by_role('button', name='Review selected footage')).to_be_visible()
    poster.click(position={'x': 40, 'y': 40})
    preview_action(page, 'Deselect for composition')
    assert not page.get_by_role('button', name='Review selected footage').is_visible()
    page.route('**/api/media/clips', lambda r: r.fulfill(json={'clips': [
        dict(asset_id=ASSET, revision=REV, start=.5, end=2.5, name='Saved moment')]}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': [
        dict(asset_id=ASSET, revision=REV, filename='Workshop.mov', media_type='video',
             source='apple_photos', duration=4, context={'description': 'Workshop footage'})]}))
    page.get_by_role('button', name='Kept', exact=True).click()
    expect(page.get_by_role('button', name='Open Workshop footage', exact=True)).to_be_visible()
    review_asset(page, 'Workshop footage')
    page.get_by_text('Precise times', exact=True).click()
    expect(page.get_by_role('spinbutton', name='In (seconds)')).to_have_value('0.5')
    expect(page.get_by_role('spinbutton', name='Out (seconds)')).to_have_value('2.5')
    assert not any('allow-network' in path for _, path in requests)
    assert not errors


def build_editable_sequence(page):
    assets = [dict(asset_id=c * 64, revision=REV, filename=f'{name}.mov',
                   source='apple_photos', media_type='video', duration=4,
                   context={'description': name})
              for c, name in [('a', 'Forest'), ('c', 'Horizon')]]
    page.route('**/api/assets?**', lambda r: r.fulfill(json={'assets': assets, 'sources': []}))
    page.route('**/api/media/library/index?**', lambda r: r.fulfill(json={'items': assets, 'total': len(assets)}))
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': assets}))
    page.route('**/api/media/clips', lambda r: r.fulfill(json={
        'clip_id': ('d' if r.request.post_data_json['asset_id'] == ASSET else 'e') * 64}))
    page.get_by_role('button', name='Create a production').click()
    review_asset(page, 'Forest')
    page.get_by_role('button', name='Add to project').click()
    page.get_by_role('button', name='Add to sequence').click()
    page.get_by_role('button', name='Add source').click()
    page.locator('.edit-media-drawer').get_by_role('button', name='Open Horizon.mov', exact=True).click()
    page.get_by_role('button', name='Add to sequence').click()
    return page.locator('#composition-builder')


def test_direct_timeline_gestures_and_undo(surface):
    page, requests, errors = surface
    page.set_viewport_size({'width': 1440, 'height': 900})
    panel = build_editable_sequence(page)
    page.wait_for_function("document.querySelector('#composition-builder .edit-viewer-card .media-visual').getBoundingClientRect().height >= 200")
    viewer = panel.locator('.edit-viewer-card .media-visual').bounding_box()
    assert viewer['height'] >= 200
    expect(panel.locator('.edit-view-image')).to_have_js_property('complete', True)
    clips = panel.locator('.edit-clip')
    expect(clips).to_have_count(2)
    clips.nth(0).click(position={'x': 80, 'y': 25})
    page.evaluate('() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    handle = panel.locator('.edit-trim-overlay .edit-out')
    before = float(handle.get_attribute('aria-valuenow'))
    box = handle.bounding_box()
    page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
    page.mouse.down()
    page.mouse.move(box['x'] - 100, box['y'] + box['height'] / 2, steps=8)
    # A cancelled gesture must leave the committed interval and undo history alone.
    handle.dispatch_event('pointercancel', {'pointerId': 1})
    page.mouse.up()
    page.evaluate('() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    assert float(handle.get_attribute('aria-valuenow')) == before
    box = handle.bounding_box()
    page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
    page.mouse.down()
    page.mouse.move(box['x'] - 100, box['y'] + box['height'] / 2, steps=8)
    page.mouse.up()
    assert float(handle.get_attribute('aria-valuenow')) < before
    page.get_by_role('button', name='Undo edit').click()
    assert float(handle.get_attribute('aria-valuenow')) == before
    # Scrub by dragging the instrument, then split at the resulting playhead.
    grip = panel.get_by_label('Drag composition playhead')
    grip.scroll_into_view_if_needed()
    g = grip.bounding_box()
    page.mouse.move(g['x'] + g['width'] / 2, g['y'] + 10)
    page.mouse.down()
    page.mouse.move(g['x'] + g['width'] / 2 + 80, g['y'] + 10, steps=6)
    page.mouse.up()
    page.get_by_role('button', name='Split', exact=True).click()
    expect(clips).to_have_count(3)
    page.get_by_role('button', name='Remove', exact=True).click()
    expect(clips).to_have_count(2)
    page.get_by_role('button', name='Undo edit').click()
    expect(clips).to_have_count(3)
    first, last = clips.nth(0).bounding_box(), clips.nth(2).bounding_box()
    label = clips.nth(0).get_attribute('aria-label')
    page.mouse.move(first['x'] + first['width'] / 2, first['y'] + 20)
    page.mouse.down()
    page.mouse.move(last['x'] + last['width'] * .8, last['y'] + 20, steps=10)
    page.mouse.up()
    assert clips.nth(2).get_attribute('aria-label') == label
    page.get_by_role('button', name='Zoom in').click()
    assert panel.locator('.edit-track-inner').get_attribute('data-zoomed') == 'true'
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight + 1')
    assert not any(method == 'POST' and '/compositions' in path for method, path in requests)
    page.get_by_role('button', name='Zoom out').click()
    clips.nth(0).click(position={'x': 60, 'y': 20})
    page.evaluate('() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    handle = panel.locator('.edit-trim-overlay .edit-out')
    box = handle.bounding_box()
    page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
    page.mouse.down()
    page.mouse.move(box['x'] - 80, box['y'] + box['height'] / 2, steps=8)
    page.mouse.up()
    end = float(handle.get_attribute('aria-valuenow'))
    assert end < 4
    saved = []
    def save(route):
        if route.request.method == 'POST':
            saved.append(route.request.post_data_json)
            route.fulfill(json={'revision_id': 'f' * 64})
        else:
            route.fulfill(json={'compositions': []})
    page.route('**/api/media/compositions', save)
    page.get_by_role('textbox', name='Production name').fill('Gesture study')
    page.get_by_role('button', name='Save composition').click()
    expect(page.get_by_text('Draft saved')).to_be_visible()
    assert len(saved) == 1
    assert saved[0]['source_trims'][0]['end'] == round(end * 1e6)
    assert not errors


def test_touch_trim_and_keyboard_are_contained(surface):
    page, _, errors = surface
    panel = build_editable_sequence(page)
    page.wait_for_function("document.querySelector('#composition-builder .edit-viewer-card .media-visual').getBoundingClientRect().height >= 120")
    viewer = panel.locator('.edit-viewer-card .media-visual').bounding_box()
    assert viewer['height'] >= 120
    panel.locator('.edit-clip').nth(0).click()
    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    handle = panel.locator('.edit-trim-overlay .edit-out')
    before = float(handle.get_attribute('aria-valuenow'))
    box = handle.bounding_box()
    cdp = page.context.new_cdp_session(page)
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    for i in range(1, 6):
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x - i * 8, 'y': y}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    assert float(handle.get_attribute('aria-valuenow')) < before
    handle.focus()
    handle.press('ArrowLeft')
    page.get_by_role('button', name='Undo edit').click()
    assert float(handle.get_attribute('aria-valuenow')) < before
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight + 1')
    save = panel.locator('.edit-save').bounding_box()
    assert save['y'] + save['height'] <= 844
    cdp.detach()
    assert not errors


def test_editor_playback_survives_scrubbing_without_new_acquisition(surface):
    page, requests, errors = surface
    panel = build_editable_sequence(page)
    panel.locator('.edit-clip').nth(0).click(position={'x': 35, 'y': 20})
    panel.get_by_role('button', name='Play video').click()
    video = panel.locator('.edit-viewer-card video:not([hidden])')
    expect(video).to_be_visible()
    page.wait_for_function("document.querySelector('#composition-builder video:not([hidden])')?.readyState >= 2")
    panel.get_by_role('button', name='Pause video').click()
    video.evaluate('(v) => { window.editorVideo = v }')
    count = sum(path == '/api/media/browser-previews' for _, path in requests)
    ruler = panel.locator('.edit-ruler')
    ruler.click(position={'x': ruler.bounding_box()['width'] * .3, 'y': 8})
    assert video.evaluate('(v) => v === window.editorVideo')
    assert sum(path == '/api/media/browser-previews' for _, path in requests) == count
    assert page.evaluate("document.querySelectorAll('#composition-builder video:not([hidden])').length") == 1
    assert not errors


def test_audio_lane_uses_only_current_measured_evidence(surface):
    page, _, errors = surface
    panel = build_editable_sequence(page)
    panel.locator('.edit-clip').nth(0).click(position={'x': 55, 'y': 20})
    def audio(route):
        route.fulfill(json={'asset_id': ASSET, 'revision': REV, 'basis': 'measured_rms',
                            'bins': [{'start_us': 0, 'end_us': 500000, 'rms': .5},
                                     {'start_us': 1000000, 'end_us': 1500000, 'rms': .2}]})
    page.route('**/audio-envelope?*', audio)
    panel.get_by_role('button', name='Audio evidence').click()
    lane = panel.locator('.edit-audio-lane')
    expect(lane).to_be_visible()
    expect(lane.locator('rect')).to_have_count(2)
    panel.locator('.edit-clip').nth(1).click(position={'x': 55, 'y': 20})
    expect(lane).to_be_hidden()
    panel.get_by_role('button', name='Audio evidence').click()
    expect(page.get_by_text('Audio evidence unavailable:', exact=False)).to_be_visible()
    expect(lane).to_be_hidden()
    assert not errors

def test_library_context_batches_and_inventory_contract(surface):
    page, requests, errors = surface
    from urllib.parse import parse_qs
    rows = [dict(asset_id=f'{i+1:064x}', revision=REV, filename=f'Clip {i}',
                 source='apple_photos', media_type='video', duration=4) for i in range(24)]
    batches = []
    page.route('**/api/media/library/index?**',
               lambda r: r.fulfill(json={'items': rows, 'total': len(rows)}))

    def context(route):
        ids = parse_qs(urlsplit(route.request.url).query)['asset_ids'][0].split(',')
        batches.append(len(ids))
        if len(ids) > 16:
            return route.fulfill(status=422, json={'detail': 'Invalid bounded asset list'})
        route.fulfill(json={'assets': [a for a in rows if a['asset_id'] in ids]})

    page.route('**/api/media/card-context?*', context)
    navigate(page, 'Assets')
    page.get_by_role('button', name='Grid browsing').click()
    batches.clear()
    page.get_by_role('button', name='Recordings', exact=True).click()
    expect(page.locator('.mf-grid .mf-tile')).to_have_count(24)
    assert sorted(batches[-2:]) == [8, 16] and max(batches) <= 16
    collections = []
    def inventory(route):
        collections.append(parse_qs(urlsplit(route.request.url).query, keep_blank_values=True).get('collection'))
        route.fulfill(json={'total': 0, 'videos': [], 'sync_history': []})
    page.route('**/api/inventory?*', inventory)
    navigate(page, 'Portfolio')
    expect(page.locator('#inventory-status')).to_have_text('No matching records')
    assert collections and all(c in (None, ['submitted'], ['workspace']) for c in collections)
    assert not errors


@pytest.mark.parametrize('size', [(320, 568), (390, 844), (844, 390), (1440, 900)])
def test_home_fits_viewport_with_horizontal_hero(surface, size):
    page, _, errors = surface
    page.set_viewport_size({'width': size[0], 'height': size[1]})
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [
        dict(name=f'Production {i}', revision_id=f'{i+1:064x}',
             content=dict(duration=4000000, timeline=[])) for i in range(8)]}))
    navigate(page, 'Home')
    hero = page.locator('.mf-home-hero')
    expect(hero.locator('.mf-tile').first).to_be_visible()
    assert hero.locator('.mf-tile').count() >= 8
    scroll = page.locator('.mf-workspace-scroll')
    if size in ((390, 844), (1440, 900)):
        assert scroll.evaluate('(n) => n.scrollHeight <= n.clientHeight + 1'), scroll.evaluate('(n) => ({scroll:n.scrollHeight, client:n.clientHeight, content:n.firstElementChild.getBoundingClientRect().toJSON()})')
    assert hero.evaluate('(n) => n.scrollHeight <= n.clientHeight + 1'), hero.evaluate('n => ({h:n.clientHeight,sh:n.scrollHeight,children:[...n.children].map(c=>[c.className,c.getBoundingClientRect().toJSON()])})')
    assert hero.evaluate("n => getComputedStyle(n).overflowX === 'auto'")
    if hero.evaluate('(n) => n.scrollWidth > n.clientWidth'):
        hero.evaluate('(n) => {n.scrollLeft = n.scrollWidth}')
        assert hero.evaluate('(n) => n.scrollLeft') > 0
    else:
        assert size[0] >= 800  # All items can fit in a wide viewport.
    links = page.locator('.mf-home-links')
    kept = links.get_by_role('button', name='Kept intervals')
    expect(kept).to_be_visible()
    assert links.evaluate("n => getComputedStyle(n).overflowX === 'auto'")
    assert kept.bounding_box()['height'] < page.get_by_role('button', name='Create a production', exact=False).bounding_box()['height']
    for label in ('Create a production', 'Monetize footage', 'Explore library'):
        expect(page.get_by_role('button', name=label, exact=False)).to_be_visible()
    assert not errors


def test_shared_workspace_scroll_and_opaque_revision_artwork(surface, media):
    page, requests, errors = surface
    _, poster = media
    rows = [dict(asset_id=f'{i+1:064x}', revision=f'opaque:revision:{i}',
                 filename=f'Footage {i}', source='apple_photos', media_type='video', duration=4)
            for i in range(50)]

    def catalog(route):
        route.fulfill(json={'assets': rows, 'items': rows[:24], 'total': len(rows) + 1})

    def atlas(route):
        count = len(route.request.post_data_json['items'])
        route.fulfill(body=base64.b64decode(poster), content_type='image/jpeg',
                      headers={'X-Atlas-Ready': '0' * count})

    def thumbnail(route):
        route.fulfill(json={'state': 'ready', 'jpeg': poster, 'quality': 'full'})

    page.route('**/api/assets?**', catalog)
    page.route('**/api/media/library/index?**', catalog)
    page.route('**/api/media/library/atlas', atlas)
    page.route('**/api/assets/*/thumbnail?**', thumbnail)
    page.locator('[data-primary=assets]').click()
    page.get_by_role('button', name='Grid browsing').click()
    scroll = page.locator('.mf-workspace-scroll')
    expect(scroll.locator('.mf-tile').first).to_be_visible()
    expect(scroll.locator('.mf-tile img[src^="data:image/jpeg"]').first).to_be_visible()
    header = page.locator('#view-media-first > .mf-header')
    nav = page.locator('#view-media-first > .mf-app-nav')
    toolbar = page.locator('#mf-workspace-toolbar')
    before = [n.bounding_box() for n in (header, nav, toolbar)]
    scroll.evaluate('(n) => n.scrollTop = 450')
    assert scroll.evaluate('(n) => n.scrollTop') > 0
    assert page.evaluate('window.scrollY') == 0
    for node, box in zip((header, nav, toolbar), before):
        assert abs(node.bounding_box()['y'] - box['y']) < 2
    assert not errors

def test_home_renders_while_semantic_context_is_pending(surface):
    page, _, errors = surface
    held = []
    asset = dict(asset_id=ASSET, revision=REV, filename='Workshop.mov',
                 source='apple_photos', media_type='video', duration=4)
    page.route('**/api/media/library/index?**',
               lambda r: r.fulfill(json={'items': [asset], 'total': 1}))
    page.route('**/api/media/card-context?**', lambda r: held.append(r))
    page.reload()
    page.get_by_role('button', name='Open media library').click()
    with page.expect_request('**/api/media/card-context?**'):
        page.locator('[data-view="media-first"]').click()
    expect(page.get_by_text('Featured footage', exact=True)).to_be_visible()
    assert held
    for route in held:
        route.fulfill(json={'assets': [{**asset, 'context': {'description': 'Workshop footage'}}]})
    expect(page.get_by_text('Workshop footage', exact=True).first).to_be_visible()
    assert not errors

def test_assets_search_and_multiselect_across_source_types(surface):
    page, requests, errors = surface
    from urllib.parse import parse_qs
    phone_id='b'*64
    phone=dict(asset_id=phone_id, revision=REV, filename='Workshop phone.mov',
               source='apple_photos', media_type='video', duration=4,
               context={'description':'Workshop phone'})
    desktop=dict(asset_id='d'*64, revision=REV, filename='Workshop desktop.mov',
                 source='desktop_files', media_type='video', duration=4,
                 context={'description':'Workshop desktop'})
    page.route('**/api/media/search?**', lambda r:r.fulfill(json={'matches':[
        dict(asset_id=phone_id,revision=REV,filename=phone['filename'],provider='apple_photos',
             duration=4,observation={'value':'Workshop phone'})]}))
    def catalog(route):
        params=parse_qs(urlsplit(route.request.url).query)
        if params.get('query'):
            assert params.get('exclude')==[phone_id]
            return route.fulfill(json={'items':[desktop],'total':1})
        return route.fulfill(json={'items':[phone,desktop],'total':2})
    page.route('**/api/media/library/index?**',catalog)
    page.route('**/api/media/card-context?**',lambda r:r.fulfill(json={'assets':[phone,desktop]}))
    navigate(page,'Assets')
    search=page.locator('#mf-workspace-toolbar').get_by_label('Search assets')
    search.fill('Workshop');search.press('Enter')
    for title in ('Workshop phone','Workshop desktop'):
        select_asset(page,title)
    expect(page.get_by_text('2 selected')).to_be_visible()
    assert not any('allow-network' in path for _,path in requests)
    assert not errors
