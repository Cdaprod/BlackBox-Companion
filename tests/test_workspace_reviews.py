"""Purpose-specific workspace review and independent timeline restoration."""
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect
from test_vis09 import photo_playback, photographic_video, multidirectional_fixture
from test_visual_contracts import photo_surface
from test_media_first_browser import surface, media, navigate, REV, preview_production


def test_review_animation_clock():
    from package_visual_review import REVIEW_FPS, REVIEW_SECONDS, review_source_time
    assert REVIEW_SECONDS == 6 and REVIEW_FPS == 20
    assert review_source_time(0, 1.2) == 0
    assert review_source_time(.5, 1.2) == 0
    assert review_source_time(2.75, 1.2) == pytest.approx(.6)
    assert review_source_time(5, 1.2) == pytest.approx(1.2)
    assert review_source_time(6, 1.2) == pytest.approx(1.2)


def test_feature_artwork_has_visible_geometry(photo_playback):
    page, errors = photo_playback
    project_fixture(page, review=True)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    for width, height in ((320, 568), (390, 844), (844, 390), (768, 1024),
                          (1440, 900), (1920, 1080)):
        page.set_viewport_size(dict(width=width, height=height))
        page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        visual = page.locator('.mf-home-feature .media-visual').first
        expect(visual).to_be_visible()
        box = visual.bounding_box()
        assert box['width'] >= 200, (width, height, box)
        assert box['height'] >= 110, (width, height, box)
        expected = 4 / 3 if (width < 600 and height >= 700 or 600 <= width < 900 and height >= 900) and height > width else 16 / 9
        assert abs(box['width'] / box['height'] - expected) < .035, (width, height, box)
        actions = page.locator('.mf-home-actions .mf-action')
        assert actions.count() == 3
        for action in actions.all():
            assert action.bounding_box()['height'] >= 44
            expect(action.locator('.mf-action-icon')).to_be_visible()
        recent = page.locator('.mf-home-hero .mf-tile').first
        expect(recent).to_be_attached()
        assert recent.bounding_box()['width'] >= 135
    assert not errors


@pytest.mark.parametrize('size', [(320, 568), (390, 844), (844, 390),
                                  (768, 1024), (1440, 900), (1920, 1080)])
def test_responsive_workspace_matrix(photo_playback, size):
    page, errors = photo_playback
    multidirectional_fixture(page)
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    for name in ('Home', 'Assets', 'Library', 'Projects', 'Portfolio'):
        primary(page, name)
        shell = page.locator('#view-media-first')
        expect(shell).to_be_visible()
        assert shell.evaluate('(n) => n.scrollWidth <= n.clientWidth + 1')
        assert page.locator('.mf-app-nav').evaluate('(n) => n.getBoundingClientRect().bottom <= innerHeight + 1')
        # Check intrinsic media proportions, not just shell overflow.
        selectors = {
            'Home': '.mf-home-feature .media-visual',
            'Assets': '.mf-asset-rail .mf-tile .media-visual',
            'Library': '.mf-cover-stack:has(.mf-cover-layer)',
            'Projects': '.mf-studio-row .media-visual',
            'Portfolio': '#inventory-results .media-visual',
        }
        visual = page.locator(selectors[name]).first
        # Collection shelves are populated asynchronously after navigation.
        expect(visual).to_be_visible()
        box = visual.bounding_box()
        assert box and box['width'] >= 90 and box['height'] >= 50, (name, size, box)
        ratio = box['width'] / box['height']
        expected = (1.55 if name == 'Library' else 2 if name == 'Portfolio' else
                    4 / 3 if name == 'Home' and (size[0] < 600 and size[1] >= 700 or 600 <= size[0] < 900 and size[1] >= 900) and size[1] > size[0] else 16 / 9)
        assert abs(ratio - expected) < .08, (name, size, ratio)
        if name == 'Home':
            occupied = page.locator('.mf-home-hero').evaluate('''n => {
                const viewport = n.closest('.mf-workspace-scroll').getBoundingClientRect();
                return (n.getBoundingClientRect().bottom - viewport.top) / viewport.height;
            }''')
            if size == (390, 844):
                assert occupied >= .78, (size, occupied)
            assert page.locator('.mf-home-actions strong').first.evaluate(
                "(n) => parseFloat(getComputedStyle(n).fontSize) >= 14")
        if output := os.getenv('VIS_MATRIX_OUTPUT'):
            page.wait_for_timeout(700)
            folder = Path(output) / f'{size[0]}x{size[1]}'
            folder.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(folder / (name.lower()+'.png')), animations='disabled')
    assert not errors


def project_fixture(page, review=False):
    names = ('Coffee extraction', 'Cat portrait', 'Astronaut portrait', 'Rocket launch', 'Camera study')
    assets = [dict(asset_id=f'{i:064x}', revision=REV, filename=f'{name}.mov',
                   source='apple_photos', media_type='video', duration=4,
                   context={'description': name}) for i, name in enumerate(names, 1)]
    clips = [dict(clip_id=f'{i+20:064x}', asset_id=a['asset_id'], revision=REV,
                  name=a['filename'], start=0, end=4) for i, a in enumerate(assets)]
    projects = []
    for i, name in enumerate(('Studio studies', 'Launch sequence') if review else ('Workshop cut', 'Landscape cut')):
        indexes = (0, 1, 4) if i == 0 else (2, 3, 4)
        timeline = [dict(selection_id=clips[j]['clip_id'],
                         source=dict(asset_id=assets[j]['asset_id'], revision=REV),
                         source_interval=dict(start=0, end=3000000, rate=1000000),
                         timeline_start=k*3000000, duration=3000000)
                    for k, j in enumerate(indexes)]
        projects.append(dict(name=name, composition_id=f'{i+100:064x}', parent_revision=f'{i+300:064x}' if i else None,
                             revision_id=f'{i+200:064x}', source_stale=False,
                             source_names={a['asset_id']: a['filename'] for a in assets},
                             content=dict(timeline=timeline, duration=9000000, captions=[], audio='preserve',
                                          output=dict(width=1920, height=1080, container='mp4', fit='contain'))))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': projects}))
    by_revision = {c['revision_id']: c for c in projects}
    page.route('**/api/media/compositions/*', lambda r: r.fulfill(json=by_revision[r.request.url.rsplit('/', 1)[-1]]))
    def clip_route(route):
        if route.request.method == 'GET':
            route.fulfill(json={'clips': clips})
        else:
            clip = dict(**route.request.post_data_json, clip_id=f'{99+len(clips):064x}')
            clips.append(clip)
            route.fulfill(json=clip)
    page.route('**/api/media/clips', clip_route)
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': assets}))
    if review:
        from urllib.parse import parse_qs, urlsplit
        import base64
        from test_visual_contracts import PHOTOS
        def collections(route):
            kind = parse_qs(urlsplit(route.request.url).query).get('kind', [''])[0]
            groups = [] if kind != 'contextual_collection_candidate' else [
                dict(relationship_id=f'{400:064x}', title='Space studies',
                     sources=[dict(asset_id=a['asset_id'], revision=REV) for a in assets[2:]]),
                dict(relationship_id=f'{401:064x}', title='Studio details',
                     sources=[dict(asset_id=a['asset_id'], revision=REV) for a in assets[:2]])]
            route.fulfill(json={'relationships': groups})
        page.route('**/api/media/relationships/collections?*', collections)
        photos = ('coffee', 'chelsea', 'astronaut', 'rocket', 'camera')
        titles = ('Coffee extraction', 'Cat portrait', 'Astronaut portrait', 'Rocket launch', 'Camera study')
        def inventory(route):
            q = parse_qs(urlsplit(route.request.url).query)
            term = q.get('query', [''])[0].lower()
            scope = q.get('collection', ['submitted'])[0]
            indexes = (0, 2, 3) if scope == 'submitted' else (0, 1, 4)
            rows = [dict(filename=titles[i], status=('Submitted' if scope == 'submitted' else 'Captured'),
                         observed_at='2026-12-01', description='Offline review fixture · '+titles[i],
                         keywords=[('Food', 'Portrait', 'Space', 'Launch', 'Equipment')[i]],
                         thumbnail_url='data:image/jpeg;base64,'+base64.b64encode(
                             (PHOTOS/(photos[i]+'.jpg')).read_bytes()).decode())
                    for i in indexes if term in titles[i].lower()]
            offset = int(q.get('offset', ['0'])[0])
            route.fulfill(json={'total': len(rows), 'videos': rows[offset:offset+20], 'sync_history': []})
        page.route('**/api/inventory?*', inventory)
        page.route('**/api/media/destination-receipts?*', lambda r: r.fulfill(json={'receipts': [
            dict(state='response_sent', review={'profile': 'personal_story'}, output_validation={'sha256': 'b'*64}),
            dict(state='validated', review={'profile': 'stock_review'}, output_validation={'sha256': 'c'*64})]}))
        page.route('**/api/media/destination-delivery', lambda r: r.fulfill(json={
            'youtube': {'state': 'not_connected', 'upload_authorized': False}}))
    return projects


def primary(page, name):
    nav = page.locator('.mf-app-nav')
    if not nav.is_visible() and page.get_by_role('button', name='Go back').is_visible():
        page.get_by_role('button', name='Go back').click()
    if not nav.is_visible():
        page.get_by_label('Open workspace menu').click()
        page.locator('#mf-nav').get_by_role('button', name='Home' if name == 'Portfolio' else name, exact=True).click()
        if name != 'Portfolio':
            return
    nav.locator(f'[data-primary="{name.lower()}"]').click()


def open_timeline(page, name):
    direct = page.get_by_role('button', name='Edit sequence for '+name, exact=True)
    direct.click()
    expect(page.locator('#composition-builder')).to_be_visible()


def test_workspace_objects_and_contextual_inspection(photo_playback):
    page, errors = photo_playback
    project_fixture(page, review=True)
    writes = []
    page.on('request', lambda r: writes.append(r.url) if r.method != 'GET' and
            '/browser-previews' not in r.url and '/library/atlas' not in r.url else None)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Library')
    page.get_by_role('button', name='Space studies').click()
    expect(page.get_by_role('heading', name='Space studies')).to_be_visible()
    expect(page.locator('.mf-collection-members .mf-tile')).to_have_count(3)
    page.get_by_role('button', name='Collection shelf').click()
    primary(page, 'Projects')
    page.get_by_role('button', name='Edit sequence for Studio studies').click()
    expect(page.locator('#composition-builder .edit-clip')).to_have_count(3)
    primary(page, 'Portfolio')
    inspect = page.get_by_role('button', name='Inspect Coffee extraction')
    inspect.focus()
    inspect.click()
    expect(page.get_by_role('dialog', name='Portfolio record')).to_be_visible()
    page.get_by_role('button', name='Close inspection').click()
    page.get_by_role('button', name='Workspace', exact=True).click()
    page.locator('#inventory-query').fill('Rocket')
    page.locator('#inventory-query').press('Enter')
    expect(page.get_by_text('Rocket launch', exact=True).first).not_to_be_visible()
    assert not writes
    assert not errors


@pytest.mark.parametrize('size', [(390, 844), (1440, 900)])
@pytest.mark.parametrize('action,banner', [('Create a production', 'Create a production'),
                                          ('Monetize footage', 'Prepare stock footage')])
def test_home_intent_uses_shared_assets(photo_playback, size, action, banner):
    page, errors = photo_playback
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    page.get_by_role('button', name=action).click()
    expect(page.locator('.mf-app-nav [data-primary="assets"]')).to_have_attribute('aria-current', 'page')
    expect(page.locator('.mf-intent-banner').get_by_text(banner, exact=True)).to_be_visible()
    tile = page.locator('.mf-catalog-artwork .mf-tile').first
    tile.locator('.media-visual').click()
    page.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Review interval').click()
    expect(page.get_by_role('heading', name='Review footage')).to_be_visible()
    if action == 'Monetize footage':
        expect(page.get_by_text('Stock requires an independent interval', exact=False)).to_be_visible()
    page.get_by_role('button', name='Go back').click()
    page.get_by_role('button', name='Exit workflow').click()
    expect(page.locator('.mf-intent-banner')).to_have_count(0)
    assert not errors


def test_home_resumes_unsaved_session(photo_playback):
    page, errors = photo_playback
    project_fixture(page, review=True)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Projects')
    open_timeline(page, 'Studio studies')
    panel = page.locator('#composition-builder')
    panel.locator('.edit-clip').first.click(position={'x': 60, 'y': 25})
    page.get_by_role('button', name='Split', exact=True).click()
    expect(panel.locator('.edit-clip')).to_have_count(4)
    position = panel.locator('.edit-time').inner_text()
    primary(page, 'Home')
    page.get_by_role('button', name='Resume local session · Studio studies').click()
    expect(panel.locator('.edit-clip')).to_have_count(4)
    assert panel.locator('.edit-time').inner_text() == position
    assert not errors


def test_library_collection_failure_can_retry(photo_playback):
    page, errors = photo_playback
    project_fixture(page, review=True)
    attempts = []
    def fail_once(route):
        attempts.append(route.request.url)
        if len(attempts) == 1:
            route.fulfill(status=503, json={'error': 'Collection service unavailable'})
        else:
            route.fallback()
    page.route('**/api/media/relationships/collections?*', fail_once)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Library')
    page.get_by_role('button', name='Retry collections').click()
    expect(page.get_by_role('button', name='Space studies')).to_be_visible()
    assert len(attempts) == 2
    assert not errors


def test_portfolio_lifecycle_recovers_sections_independently(photo_playback):
    page, errors = photo_playback
    attempts = []
    held = []
    def receipts(route):
        attempts.append(1)
        if len(attempts) == 1:
            route.fulfill(status=503, json={'detail': 'Unavailable'})
        else:
            route.fulfill(json={'receipts': []})
    page.route('**/api/media/destination-receipts?*', receipts)
    page.route('**/api/media/destination-delivery', lambda route: held.append(route))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Portfolio')
    page.get_by_text('Publication & destination activity').click()
    expect(page.get_by_role('button', name='Prepare delivery').first).to_be_visible()
    expect(page.get_by_role('button', name='Retry Local destination receipts')).to_be_visible()
    assert held
    page.get_by_role('button', name='Retry Local destination receipts').click()
    expect(page.get_by_text('No local destination receipts.')).to_be_visible()
    assert len(attempts) == 2
    held[0].fulfill(json={'youtube': {'state': 'not_connected'}})
    expect(page.get_by_text('YouTube: not_connected', exact=False)).to_be_visible()
    assert not errors


def test_portfolio_ignores_late_search_status(photo_playback):
    from urllib.parse import parse_qs, urlsplit
    page, errors = photo_playback
    held = []
    def inventory(route):
        term = parse_qs(urlsplit(route.request.url).query).get('query', [''])[0]
        if term == 'slow':
            held.append(route)
        else:
            route.fulfill(json=dict(total=1, videos=[dict(filename='Current work', status='Submitted')], sync_history=[]))
    page.route('**/api/inventory?*', inventory)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Portfolio')
    expect(page.get_by_text('Current work', exact=True).first).to_be_visible()
    search = page.locator('#inventory-query')
    search.fill('slow')
    search.press('Enter')
    page.wait_for_timeout(350)
    assert held
    search.fill('fast')
    search.press('Enter')
    expect(page.locator('#inventory-status')).to_have_text('1 submitted records')
    held[0].fulfill(json=dict(total=2, videos=[], sync_history=[]))
    page.wait_for_timeout(200)
    expect(page.locator('#inventory-status')).to_have_text('1 submitted records')
    assert not errors


def test_portfolio_progressive_exhibition_restores(photo_playback):
    page, errors = photo_playback
    requests = []
    def inventory(route):
        from urllib.parse import parse_qs, urlparse
        offset = int(parse_qs(urlparse(route.request.url).query)['offset'][0])
        requests.append(offset)
        rows = [dict(filename=f'Exhibit {i}', status='Captured') for i in range(offset, min(offset+20, 65))]
        route.fulfill(json=dict(total=65, videos=rows, sync_history=[]))
    page.route('**/api/inventory?*', inventory)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Portfolio')
    expect(page.get_by_text('Exhibit 0', exact=True).first).to_be_visible()
    expect(page.locator('#inventory-prev')).to_be_hidden()
    expect(page.locator('#inventory-next')).to_be_hidden()
    for offset in (20, 40, 60):
        page.locator('.mf-workspace-sentinel').scroll_into_view_if_needed()
        page.wait_for_function('(n) => document.querySelector("#inventory-results").textContent.includes("Exhibit "+n)', arg=offset)
    assert set(requests) >= {0, 20, 40, 60}
    page.wait_for_timeout(200)
    top = page.evaluate('scrollY')
    primary(page, 'Home')
    primary(page, 'Portfolio')
    page.wait_for_function('(y) => Math.abs(scrollY-y)<20', arg=top)
    assert not errors


def test_independent_project_timeline_restoration(photo_playback):
    page, errors = photo_playback
    project_fixture(page, review=True)
    writes = []
    page.on('request', lambda r: writes.append(r.url) if r.method != 'GET' and
            ('/api/media/compositions' in r.url or '/api/media/clips' in r.url) else None)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Projects')
    open_timeline(page, 'Studio studies')
    panel = page.locator('#composition-builder')
    expect(panel.locator('.edit-clip')).to_have_count(3)
    panel.locator('.edit-clip').first.click(position={'x': 60, 'y': 25})
    page.get_by_role('button', name='Split', exact=True).click()
    expect(panel.locator('.edit-clip')).to_have_count(4)
    panel.locator('.edit-clip').first.press('Alt+ArrowRight')
    before = panel.locator('.edit-time').inner_text()
    labels = panel.locator('.edit-clip').evaluate_all('(ns) => ns.map(n => n.getAttribute("aria-label"))')
    selection = panel.locator('.edit-clip[aria-pressed=true]').get_attribute('aria-label')
    for tab in ('Assets', 'Library', 'Projects'):
        primary(page, tab)
        if tab != 'Projects':
            primary(page, 'Projects')
        page.get_by_role('button', name='Resume timeline · Studio studies').click()
    expect(panel.locator('.edit-clip')).to_have_count(4)
    assert panel.locator('.edit-time').inner_text() == before
    assert panel.locator('.edit-clip').evaluate_all('(ns) => ns.map(n => n.getAttribute("aria-label"))') == labels
    assert panel.locator('.edit-clip[aria-pressed=true]').get_attribute('aria-label') == selection
    primary(page, 'Projects')
    open_timeline(page, 'Launch sequence')
    expect(panel.locator('.edit-clip')).to_have_count(3)
    page.get_by_role('button', name='Zoom in').click()
    primary(page, 'Projects')
    page.get_by_role('button', name='Resume timeline · Studio studies').click()
    expect(panel.locator('.edit-clip')).to_have_count(4)
    page.get_by_role('button', name='Undo edit').click()
    assert not writes
    assert not errors


@pytest.mark.parametrize('entry_workspace', ['Home', 'Projects'])
def test_project_reload_recovery_is_explicit_and_revision_bound(photo_playback, entry_workspace):
    page, errors = photo_playback
    project_fixture(page, review=True)
    writes = []
    page.on('request', lambda r: writes.append(r.url) if r.method != 'GET' and
            ('/api/media/compositions' in r.url or '/api/media/clips' in r.url) else None)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Projects')
    open_timeline(page, 'Studio studies')
    panel = page.locator('#composition-builder')
    panel.locator('.edit-clip').first.click(position={'x': 60, 'y': 25})
    page.get_by_role('button', name='Split', exact=True).click()
    page.get_by_role('button', name='Zoom in').click()
    panel.locator('.edit-project-name').fill('Local studio edit')
    labels = panel.locator('.edit-clip').evaluate_all('(ns) => ns.map(n => n.getAttribute("aria-label"))')
    selected = panel.locator('.edit-clip[aria-pressed=true]').get_attribute('aria-label')
    position = panel.locator('.edit-time').inner_text()
    page.reload()
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, entry_workspace)
    expect(panel).to_have_count(0)
    attempts = []
    def fail_first(route):
        attempts.append(1)
        if len(attempts) == 1:
            route.fulfill(status=503, json={'detail': 'Temporary failure'})
        else:
            route.fallback()
    page.route('**/api/media/clips', fail_first)
    page.get_by_role('button', name='Recover · Local studio edit').click()
    expect(page.get_by_text('Recovery unavailable', exact=False)).to_be_visible()
    page.get_by_role('button', name='Recover · Local studio edit').click()
    expect(panel).to_be_visible()
    expect(panel.locator('.edit-project-name')).to_have_value('Local studio edit')
    assert panel.locator('.edit-clip').evaluate_all('(ns) => ns.map(n => n.getAttribute("aria-label"))') == labels
    assert panel.locator('.edit-clip[aria-pressed=true]').get_attribute('aria-label') == selected
    assert panel.locator('.edit-time').inner_text() == position
    assert not writes
    assert not errors


def test_assets_grid_loads_progressively_and_restores(photo_playback):
    from urllib.parse import parse_qs, urlsplit
    page, errors = photo_playback
    assets = [dict(asset_id=f'{i:064x}', revision=REV, filename=f'Study {i}.mov',
                   source='apple_photos', media_type='video', duration=4,
                   context={'description': f'Study {i}'}) for i in range(1, 61)]
    offsets = []
    def catalog(route):
        offset = int(parse_qs(urlsplit(route.request.url).query).get('offset', ['0'])[0])
        offsets.append(offset)
        limit = int(parse_qs(urlsplit(route.request.url).query).get('limit', ['12'])[0])
        route.fulfill(json={'items': assets[offset:offset+limit], 'total': len(assets)})
    page.route('**/api/media/library/index?**', catalog)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Assets')
    page.get_by_role('button', name='Grid browsing').click()
    page.get_by_role('button', name='Recordings', exact=True).click()
    page.locator('.mf-assets-grid-pages .mf-workspace-sentinel').scroll_into_view_if_needed()
    expect(page.get_by_role('button', name='Open Study 25', exact=True)).to_be_visible()
    assert 24 in offsets
    page.get_by_role('button', name='Open Study 25', exact=True).scroll_into_view_if_needed()
    primary(page, 'Home')
    primary(page, 'Assets')
    expect(page.get_by_role('button', name='Open Study 25', exact=True)).to_be_visible()
    assert page.locator('.mf-assets-grid-pages .mf-tile').count() <= 48
    assert not errors


@pytest.mark.parametrize('device,size', [('mobile', (390, 844)), ('desktop', (1440, 900))])
def test_workspace_review_capture(photo_playback, device, size):
    """Record real browser interactions for each workspace, using offline fixtures."""
    if not (output := os.getenv('WORKSPACE_REVIEW_FRAMES')):
        pytest.skip('Set WORKSPACE_REVIEW_FRAMES to capture review evidence')
    import base64
    import json
    import time

    page, errors = photo_playback
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.emulate_media(reduced_motion='no-preference')
    projects = project_fixture(page, review=True)
    # Account totals are synthetic, explicitly scoped to this offline review.
    page.route('**/auth/status', lambda r: r.fulfill(json={
        'state': 'authenticated', 'enabled': True, 'last_success': '2026-12-01T12:00:00Z',
        'message': 'Offline review fixture'}))
    page.route('**/api/earnings', lambda r: r.fulfill(json={
        'available': True, 'values': {'lifetime_usd': '125.00'}}))
    page.goto('https://companion.test/')
    # The fixture owner explicitly features this revision; Home must not
    # promote the first saved production on its own.
    page.evaluate('(revision) => localStorage.setItem("companion-featured-production", revision)',
                  projects[0]['revision_id'])
    primary(page, 'Portfolio')
    primary(page, 'Home')
    expect(page.get_by_role('heading', name='What are we making?')).to_be_visible()

    def record(tab, scene, action):
        folder = Path(output) / device / tab / scene
        folder.mkdir(parents=True, exist_ok=True)
        frames = []
        def save(data, suffix, stamp):
            file = f'{len(frames):05d}.{suffix}'
            (folder / file).write_bytes(data)
            frames.append(dict(file=file, time=max(0, stamp, frames[-1]['time'] if frames else 0)))
        save(page.screenshot(animations='allow', caret='hide'), 'png', 0)
        start, epoch = time.monotonic(), time.time()
        cdp = page.context.new_cdp_session(page)
        def frame(e):
            save(base64.b64decode(e['data']), 'jpg', e.get('metadata', {}).get('timestamp', time.time())-epoch)
            cdp.send('Page.screencastFrameAck', {'sessionId': e['sessionId']})
        cdp.on('Page.screencastFrame', frame)
        cdp.send('Page.startScreencast', dict(format='jpeg', quality=90, maxWidth=size[0], maxHeight=size[1], everyNthFrame=1))
        action()
        page.wait_for_timeout(500)
        cdp.send('Page.stopScreencast')
        cdp.detach()
        save(page.screenshot(animations='allow', caret='hide'), 'png', time.monotonic()-start)
        (folder / 'frames.json').write_text(json.dumps(dict(duration=time.monotonic()-start, frames=frames)))

    expect(page.get_by_role('button', name='Resume production · Studio studies')).to_be_visible()
    record('home', 'home-overview', lambda: expect(page.get_by_role('heading', name='What are we making?')).to_be_visible())
    record('home', 'creative-intent', lambda: page.get_by_role('button', name='Create a production').click())
    record('home', 'library-entry', lambda: (primary(page, 'Home'), page.get_by_role('button', name='Explore library').click()))
    def home_resume():
        primary(page, 'Home')
        page.get_by_role('button', name='Resume production · Studio studies').click()
        panel = page.locator('#composition-builder')
        panel.locator('.edit-clip').first.wait_for()
        panel.locator('.edit-clip').first.click(position={'x': 60, 'y': 25})
        page.get_by_role('button', name='Split', exact=True).click()
        expect(panel.locator('.edit-clip')).to_have_count(4)
        primary(page, 'Home')
        page.get_by_role('button', name='Resume local session · Studio studies').click()
        expect(panel.locator('.edit-clip')).to_have_count(4)
        page.get_by_role('button', name='Undo edit').click()
    record('home', 'resume-project', home_resume)
    multidirectional_fixture(page)
    def browse_assets():
        primary(page, 'Assets')
        page.locator('[data-rail="rail:workshop"] .mf-tile').first.wait_for()
        page.locator('[data-rail="rail:nature"] .mf-tile').first.wait_for()
    record('assets', 'spatial-browse', browse_assets)
    def move_rails():
        rail = page.locator('[data-rail="rail:workshop"]')
        rail.evaluate("(el) => el.scrollTo({left:el.scrollWidth,behavior:'smooth'})")
        page.wait_for_timeout(350)
        page.locator('[data-rail="rail:nature"]').scroll_into_view_if_needed()
    record('assets', 'rail-navigation', move_rails)
    # Use a playable source from the photographic fixture for the transport demo.
    project_fixture(page, review=True)
    page.locator('[data-rail="rail:workshop"]').evaluate("(el) => el.scrollTo({left:0,behavior:'instant'})")
    page.locator('[data-rail="rail:workshop"]').scroll_into_view_if_needed()
    record('assets', 'preview-and-dock', lambda: (
        page.locator('.mf-catalog-artwork .media-visual[role=button]').first.click(),
        page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState>=2"),
        page.get_by_role('button', name='Expand video').click(),
        page.wait_for_timeout(320), page.get_by_role('button', name='Minimize player').click()))
    record('assets', 'restore', lambda: (page.get_by_role('button', name='Restore player').click(),
        page.wait_for_timeout(320), page.get_by_role('button', name='Close preview').click()))
    # A separate paged offline catalog exercises the actual grid retrieval path.
    from urllib.parse import parse_qs, urlsplit
    from test_visual_contracts import PHOTOS
    photos = ('coffee', 'chelsea', 'astronaut', 'rocket', 'camera')
    grid_assets = [dict(asset_id=f'{i+1:064x}', revision=REV, filename=f'{photos[i%5].title()} study {i//5+1}.mov',
                        source='apple_photos', media_type='video', duration=4,
                        context={'description': f'{photos[i%5].title()} study {i//5+1}'}) for i in range(60)]
    def grid_catalog(route):
        params = parse_qs(urlsplit(route.request.url).query)
        offset = int(params.get('offset', ['0'])[0])
        limit = int(params.get('limit', ['24'])[0])
        route.fulfill(json={'items': grid_assets[offset:offset+limit], 'total': len(grid_assets)})
    def grid_thumb(route):
        index = int(route.request.url.split('/assets/')[1].split('/')[0], 16)-1
        route.fulfill(json={'state': 'ready', 'quality': 'full', 'jpeg': base64.b64encode(
            (PHOTOS / (photos[index%5]+'.jpg')).read_bytes()).decode()})
    page.route('**/api/media/library/index?*', grid_catalog)
    page.route('**/api/assets/*/thumbnail?*', grid_thumb)
    def grid_browse():
        page.get_by_role('button', name='Grid browsing').click()
        page.get_by_role('button', name='Recordings', exact=True).click()
        page.locator('.mf-assets-grid-pages .mf-workspace-sentinel').scroll_into_view_if_needed()
        page.locator('.mf-assets-grid-pages .mf-workspace-page[data-page-index="1"]').wait_for()
    record('assets', 'grid-progressive-browse', grid_browse)
    page.unroute('**/api/media/library/index?*', grid_catalog)
    page.unroute('**/api/assets/*/thumbnail?*', grid_thumb)
    def library_views():
        primary(page, 'Library')
        page.get_by_role('button', name='Kept intervals').click()
        page.get_by_role('button', name='Collection shelf').click()
        page.get_by_role('button', name='Space studies').click()
    primary(page, 'Library')
    page.wait_for_function("document.querySelector('#mf-content .mf-cover-layer img[src]')?.naturalWidth > 0")
    record('library', 'library-overview', lambda: expect(page.get_by_role('button', name='Kept intervals')).to_be_visible())
    record('library', 'curated-references', library_views)
    record('library', 'return-to-media', lambda: (
        page.locator('.mf-collection-members .media-visual[role=button]').first.click(),
        page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState>=2"),
        page.get_by_role('button', name='Close preview').click()))
    record('library', 'return-to-timeline', lambda: (primary(page, 'Projects'),
        page.get_by_role('button', name='Resume timeline · Studio studies').click()))
    primary(page, 'Projects')
    page.get_by_role('button', name='Edit Studio studies').wait_for()
    page.wait_for_function("document.querySelector('#mf-content .media-visual img[src]')?.naturalWidth > 0")
    record('projects', 'projects-overview', lambda: expect(page.get_by_role('button', name='Edit Studio studies')).to_be_visible())
    record('projects', 'open-revision', lambda: page.get_by_role('button', name='Edit sequence for Studio studies').click())
    def edit():
        panel = page.locator('#composition-builder')
        ruler = panel.locator('.edit-ruler').bounding_box()
        assert ruler
        y = ruler['y'] + ruler['height']/2
        page.mouse.move(ruler['x'] + ruler['width']*.15, y)
        page.mouse.down()
        page.mouse.move(ruler['x'] + ruler['width']*.55, y, steps=10)
        page.mouse.up()
        panel.locator('.edit-clip').first.click(position={'x': 60, 'y': 25})
        page.get_by_role('button', name='Split', exact=True).click()
        panel.locator('.edit-clip').first.press('Alt+ArrowRight')
        page.get_by_role('button', name='Zoom in').click()
    record('projects', 'scrub-split-reorder-zoom', edit)
    def trim():
        page.get_by_role('button', name='Trim', exact=True).click()
        handle = page.locator('#composition-builder .edit-trim-overlay .edit-out')
        box = handle.bounding_box()
        assert box
        x, y = box['x']+box['width']/2, box['y']+box['height']/2
        page.mouse.move(x, y); page.mouse.down()
        page.mouse.move(x-12, y, steps=8); page.mouse.up()
        page.get_by_role('button', name='Add source').click()
        page.locator('.edit-media-drawer .media-visual[role=button]').first.click()
        page.locator('#composition-builder .edit-commit').click()
    record('projects', 'trim-and-insert', trim)
    record('projects', 'switch-and-restore', lambda: (primary(page, 'Projects'),
        page.get_by_role('button', name='Edit sequence for Launch sequence').click(), primary(page, 'Projects'),
        page.get_by_role('button', name='Resume timeline · Studio studies').click()))
    def reload_recovery():
        page.reload()
        page.locator('.mf-app-nav:visible, #open-media-library:visible').first.wait_for()
        if not page.locator('.mf-app-nav').is_visible():
            page.get_by_role('button', name='Open media library').click()
            page.locator('[data-view="media-first"]').click()
        primary(page, 'Projects')
        page.get_by_role('button', name='Recover · Studio studies').click()
        expect(page.locator('#composition-builder')).to_be_visible()
        expect(page.locator('#composition-builder .edit-status')).to_contain_text('Local edits recovered')
    record('projects', 'reload-recovery', reload_recovery)
    record('projects', 'prepare-delivery', lambda: (primary(page, 'Projects'),
        page.get_by_role('button', name='Resume timeline · Studio studies').wait_for(),
        open_project_delivery(page, 'Studio studies')))
    def portfolio():
        primary(page, 'Portfolio')
        page.get_by_role('button', name='Workspace', exact=True).click()
        page.locator('#inventory-query').fill('coffee')
        page.locator('#inventory-query').press('Enter')
    primary(page, 'Portfolio')
    page.get_by_text('Coffee extraction', exact=True).first.wait_for()
    record('portfolio', 'portfolio-overview', lambda: expect(page.locator('#view-portfolio')).to_be_visible())
    record('portfolio', 'inventory-search', portfolio)
    record('portfolio', 'local-lifecycle', lambda: page.get_by_text('Publication & destination activity').click())
    record('portfolio', 'delivery-handoff', lambda: page.get_by_role('button', name='Prepare delivery').first.click())
    assert not errors


def open_project_delivery(page, name):
    preview_production(page, name)
    page.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Prepare delivery').click()


def test_revision_lineage_and_explicit_branch(photo_playback):
    page, errors = photo_playback
    page.set_viewport_size({'width': 390, 'height': 844})
    projects = project_fixture(page)
    current = projects[0]
    parent = {**current, 'revision_id': f'{900:064x}', 'parent_revision': None}
    current['parent_revision'] = parent['revision_id']
    writes = []

    def revisions(route):
        if route.request.method == 'POST':
            body = route.request.post_data_json
            writes.append(body)
            route.fulfill(json={**current, 'name': body['name'],
                                'composition_id': f'{901:064x}', 'revision_id': f'{902:064x}',
                                'parent_revision': None})
        else:
            route.fulfill(json={'compositions': projects})

    page.route('**/api/media/compositions', revisions)
    page.route('**/api/media/compositions/' + parent['revision_id'], lambda r: r.fulfill(json=parent))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Projects')
    open_timeline(page, current['name'])
    expect(page.get_by_label('Open workspace menu')).to_be_hidden()
    assert page.get_by_label('Production name', exact=True).bounding_box()['width'] >= 190
    page.get_by_text('Revision options', exact=True).click()
    earlier = page.get_by_role('button', name='Earlier revision · ' + parent['revision_id'][:10])
    expect(earlier).to_be_visible()
    assert not writes
    earlier.click()
    expect(page.locator('#composition-builder .edit-status')).to_contain_text('Saved revision opened')
    page.get_by_text('Revision options', exact=True).click()
    expect(page.get_by_role('button', name='Current workspace · ' + parent['revision_id'][:10])).to_be_visible()
    page.get_by_label('New production name').fill('Independent cut')
    page.get_by_role('button', name='Save as new production').click()
    expect(page.locator('#composition-builder .edit-status')).to_contain_text('Draft saved')
    assert len(writes) == 1
    assert writes[0]['name'] == 'Independent cut'
    assert 'composition_id' not in writes[0] and 'expected_revision' not in writes[0]
    assert len(writes[0]['selection_ids']) == 3
    assert not errors


def test_initial_rails_do_not_wait_for_secondary_discovery(photo_playback):
    page, errors = photo_playback
    project_fixture(page, review=True)
    pending = []
    page.route('**/api/media/interval-suggestions', lambda route: pending.append(route))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Assets')
    expect(page.locator('[data-rail="rail:saved_productions"] .mf-tile').first).to_be_visible()
    assert pending, 'secondary discovery should be in flight'
    primary(page, 'Projects')
    for route in pending:
        route.fulfill(json={'suggestions': []})
    expect(page.get_by_role('heading', name='Saved productions')).to_be_visible()
    assert not errors


def test_workspace_reads_reused_on_warm_navigation(photo_playback):
    page, errors = photo_playback
    project_fixture(page, review=True)
    reads = []
    page.on('request', lambda r: reads.append(r.url) if r.method == 'GET' and
            '/api/media/compositions' in r.url else None)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Projects')
    expect(page.get_by_role('button', name='Edit sequence for Studio studies')).to_be_visible()
    count = len(reads)
    primary(page, 'Library')
    primary(page, 'Projects')
    expect(page.get_by_role('button', name='Edit sequence for Studio studies')).to_be_visible()
    assert len(reads) == count
    assert not errors


@pytest.mark.parametrize('size', [(320, 568), (390, 844), (844, 390), (768, 1024), (1440, 900), (1920, 1080)])
def test_responsive_workspaces_keep_chrome_and_horizontal_bounds(photo_playback, size):
    page, errors = photo_playback
    project_fixture(page, review=True)
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    for name in ('Home', 'Assets', 'Library', 'Projects', 'Portfolio'):
        primary(page, name)
        shell = page.locator('.mf-workspace-scroll')
        expect(shell).to_be_visible()
        page.wait_for_timeout(100)
        before = page.locator('.mf-app-nav').bounding_box()
        shell.evaluate('(n) => n.scrollTop = n.scrollHeight')
        after = page.locator('.mf-app-nav').bounding_box()
        assert abs(before['y'] - after['y']) < 2
        assert shell.evaluate('(n) => getComputedStyle(n).overflowY === "auto"')
        assert shell.evaluate('(n) => n.scrollWidth <= n.clientWidth + 1')
    assert not errors


@pytest.mark.parametrize('size', [(390, 844), (1440, 900)])
@pytest.mark.parametrize('kind,title,path', [
    ('kept', 'Kept intervals', '**/api/media/clips'),
    ('library', 'Media index', '**/api/media/library/index?*'),
])
def test_library_shelf_card_recovers_independently(photo_playback, size, kind, title, path):
    page, errors = photo_playback
    project_fixture(page, review=True)
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    attempts = []
    def unavailable_once(route):
        from urllib.parse import parse_qs, urlsplit
        if kind == 'library' and parse_qs(urlsplit(route.request.url).query).get('media_type') != ['all']:
            route.fallback()
            return
        attempts.append(route.request.url)
        if len(attempts) == 1:
            route.fulfill(status=503, json={'error': 'Unavailable'})
        else:
            route.fulfill(json={'clips': []} if kind == 'kept' else {'items': [], 'total': 0})
    page.route(path, unavailable_once)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Library')
    shelf = page.locator('.mf-collection-shelf')
    entry = shelf.locator('.mf-collection-entry').filter(has_text=title)
    expect(entry.get_by_role('button', name='Retry '+title)).to_be_visible()
    other = 'Media index' if kind == 'kept' else 'Kept intervals'
    expect(shelf.get_by_role('button', name=other)).to_be_visible()
    if output := os.getenv('VIS_LIBRARY_RECOVERY_CAPTURE'):
        folder = Path(output) / f'{size[0]}x{size[1]}'
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(folder / (kind+'-failed.png')), animations='disabled')
    entry.get_by_role('button', name='Retry '+title).click()
    expect(entry).to_contain_text('No saved intervals yet' if kind == 'kept' else 'No indexed media yet')
    assert len(attempts) == 2
    if output := os.getenv('VIS_LIBRARY_RECOVERY_CAPTURE'):
        page.screenshot(path=str(Path(output) / f'{size[0]}x{size[1]}' / (kind+'-recovered.png')), animations='disabled')
    entry.locator('.mf-collection-cover').click()
    expect(page.locator('.mf-collection-workspace')).to_be_visible()
    expect(page.get_by_text('No available items in this collection.')).to_be_visible()
    assert not errors



@pytest.mark.parametrize('size', [(390, 844), (1440, 900)])
@pytest.mark.parametrize('motion', ['reduce', 'no-preference'])
def test_workspace_artwork_reveals_after_decode_without_legacy_menu(photo_playback, size, motion):
    page, errors = photo_playback
    project_fixture(page, review=True)
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.emulate_media(reduced_motion=motion)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Assets')
    image = page.locator('#view-media-first img.mf-poster-ready:visible').first
    expect(image).to_be_visible()
    assert image.evaluate('(img) => img.complete && img.naturalWidth > 0')
    animation = image.evaluate('(img) => getComputedStyle(img).animationName')
    assert animation == ('none' if motion == 'reduce' else 'mf-artwork-in')
    page.get_by_label('Open workspace menu').click()
    expect(page.get_by_role('button', name='Source library manager')).to_be_visible()
    assert page.get_by_role('button', name='Legacy asset tools').count() == 0
    assert not errors

@pytest.mark.parametrize('size', [(390, 844), (1440, 900)])
@pytest.mark.parametrize('motion', ['reduce', 'no-preference'])
def test_pending_artwork_reveals_without_layout_shift(photo_playback, tmp_path, size, motion):
    from io import BytesIO
    from PIL import Image
    from test_visual_contracts import PHOTOS

    page, errors = photo_playback
    project_fixture(page, review=True)
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.emulate_media(reduced_motion=motion)
    tile = Image.open(PHOTOS / 'coffee.jpg').convert('RGB').resize((128, 128))
    atlas = Image.new('RGB', (1024, 512))
    for i in range(32):
        atlas.paste(tile, ((i % 8) * 128, (i // 8) * 128))
    buffer = BytesIO()
    atlas.save(buffer, format='JPEG')
    held, holding = [], [True]

    def respond(route):
        count = len(route.request.post_data_json['items'])
        route.fulfill(body=buffer.getvalue(), content_type='image/jpeg',
                      headers={'X-Atlas-Ready': '1' * count})

    def intercept(route):
        if holding[0]:
            held.append(route)
        else:
            respond(route)

    page.route('**/api/media/library/atlas', intercept)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    primary(page, 'Assets')
    pending = page.locator('#view-media-first [data-artwork-state=pending]:visible').first
    expect(pending).to_be_visible()
    assert pending.get_attribute('aria-busy') == 'true'
    animation = pending.locator('.media-visual').evaluate(
        "(n) => getComputedStyle(n, '::before').animationName")
    assert animation == ('none' if motion == 'reduce' else 'mf-artwork-wait')
    before = pending.locator('.media-visual').bounding_box()
    page.screenshot(path=str(tmp_path / 'artwork-pending.png'), animations='disabled')
    holding[0] = False
    for route in held:
        respond(route)
    ready = page.locator('#view-media-first img.mf-poster-ready:visible').first
    expect(ready).to_be_visible()
    assert ready.evaluate('(n) => n.complete && n.naturalWidth > 0')
    assert ready.locator('xpath=ancestor::*[@data-artwork-state][1]').get_attribute('aria-busy') == 'false'
    after = ready.locator('xpath=ancestor::*[contains(@class,"media-visual")][1]').bounding_box()
    assert abs(before['width'] - after['width']) < 1
    assert abs(before['height'] - after['height']) < 1
    page.screenshot(path=str(tmp_path / 'artwork-ready.png'), animations='disabled')
    assert not errors
