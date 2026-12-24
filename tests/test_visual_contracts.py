"""Protected browser snapshots. Baselines are never rewritten by a normal test run.

VIS_BASELINE_CAPTURE=1 is reserved for an explicitly authorized baseline change.
Uses the same offline, synthetic media and authenticated route fixtures as browser tests.
"""
import json
import os
import base64
from pathlib import Path
import pytest

from PIL import Image, ImageChops
from io import BytesIO
from playwright.sync_api import expect
from test_media_first_browser import surface, media, navigate, ASSET, REV, preview_production, preview_action

BASE = Path(__file__).resolve().parent / 'visual-baselines' / 'vis-01'
CAPTURE = os.environ.get('VIS_BASELINE_CAPTURE', '')
PHOTO_BASE = BASE.parent / 'vis-03'
PHOTO_CAPTURE = os.environ.get('VIS_POPULATED_CAPTURE', '')
WORKSPACE_CAPTURE = os.environ.get('VIS_WORKSPACE_CAPTURE', '')
WORKSPACE_NAMES = {'home', 'library', 'projects', 'portfolio', 'portfolio-inventory'}
RESPONSIVE_NAMES = WORKSPACE_NAMES | {'assets'}
RESPONSIVE_CAPTURE = os.environ.get('VIS_RESPONSIVE_CAPTURE') == '1'
CONTEXT_NAMES = {'discovery', 'inline-preview', 'review', 'composition', 'delivery'}
CONTEXT_CAPTURE = os.environ.get('VIS_CONTEXT_BASELINE_CAPTURE') == '1'
SIZING_CAPTURE = os.environ.get('VIS_SIZING_BASELINE_CAPTURE') == '1'
SIZING_NAMES = {'home', 'assets'}
PHOTOS = Path(__file__).resolve().parent / 'fixtures' / 'vis-photography'
PORTFOLIO_SIGNATURES = Path(__file__).resolve().parent / 'portfolio-visual-signatures.json'


def portfolio_signature(data, key):
    """Compare low resolution color features without storing binary screenshots."""
    actual = Image.open(BytesIO(data)).convert('RGB').resize((16, 24), Image.Resampling.BOX)
    expected = json.loads(PORTFOLIO_SIGNATURES.read_text())[key]
    differences = [max(abs(a - b) for a, b in zip(pixel, target))
                   for pixel, target in zip(actual.getdata(), expected)]
    assert sum(differences) / len(differences) < 5, f'{key}: visual signature changed'
    assert sum(d > 18 for d in differences) / len(differences) < .05, f'{key}: visual regions changed'


@pytest.fixture
def photo_surface(surface, media):
    page, _, errors = surface
    # The protected Home capture depicts an explicitly featured production.
    page.add_init_script("localStorage.setItem('companion-featured-production', '" + 'f' * 64 + "')")
    names = ['coffee', 'chelsea', 'astronaut', 'rocket', 'camera']
    assets = [dict(asset_id=f'{i + 1:064x}', revision=REV, filename=name + '.mov',
                   source='apple_photos', media_type='video', duration=4,
                   context={'description': name.title() + ' study'})
              for i, name in enumerate(names)]
    posters = {a['asset_id']: (PHOTOS / (name + '.jpg')).read_bytes()
               for a, name in zip(assets, names)}
    timeline = [dict(source=dict(asset_id=a['asset_id'], revision=REV),
                     source_interval=dict(start=0, end=1000000),
                     timeline_start=i * 1000000, duration=1000000)
                for i, a in enumerate(assets[:4])]
    productions = [dict(name='Studio study', revision_id='f' * 64,
                        composition_id='e' * 64, source_stale=False,
                        source_names={a['asset_id']: a['filename'] for a in assets},
                        content=dict(duration=4000000, timeline=timeline, audio='preserve',
                                     captions=[], output=dict(width=1920, height=1080,
                                     container='mp4', fit='contain', crop_confirmed=False)))]
    def catalog(r):
        r.fulfill(json={'assets': assets, 'sources': []})
    def thumb(r):
        aid = r.request.url.split('/assets/')[1].split('/')[0]
        data = posters.get(aid)
        r.fulfill(json={'state': 'ready', 'jpeg': base64.b64encode(data).decode(),
                        'quality': 'full'} if data else {'state': 'unavailable'})
    def search(r):
        r.fulfill(json={'matches': [dict(**a, provider='apple_photos', score=1-i/10,
            node_id=a['asset_id'], signals={'semantic': .7},
            observation=dict(predicate='sampled_video_description', coverage='sampled_frames',
                             value=a['context']['description'])) for i, a in enumerate(assets)]})
    page.route('**/api/assets', catalog)
    page.route('**/api/assets?*', catalog)
    page.route('**/api/assets/*/thumbnail?*', thumb)
    def atlas(route):
        body = route.request.post_data_json
        size = body['size']
        sheet = Image.new('RGB', (size * 8, size * 8), (32, 37, 44))
        ready = []
        for i, ref in enumerate(body['items']):
            data = posters.get(ref['asset_id'])
            ready.append('1' if data else '0')
            if data:
                image = Image.open(BytesIO(data)).convert('RGB')
                image.thumbnail((size, size), Image.Resampling.LANCZOS)
                sheet.paste(image, ((i % 8) * size + (size-image.width)//2,
                                    (i // 8) * size + (size-image.height)//2))
        stream = BytesIO()
        sheet.save(stream, format='JPEG', quality=90)
        route.fulfill(body=stream.getvalue(), content_type='image/jpeg',
                      headers={'X-Atlas-Ready': ''.join(ready)})
    page.route('**/api/media/library/atlas', atlas)
    page.route('**/api/media/search?*', search)
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': assets}))
    page.route('**/api/media/library/index?*', lambda r: r.fulfill(json={'items': assets, 'total': len(assets)}))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': productions}))
    page.route('**/api/media/browser-previews', lambda r: r.fulfill(json=dict(
        **r.request.post_data_json, session_id='c'*48, source_duration=4, state='ready',
        network_allowed=False, policy_managed=True, original_export=False,
        url='/api/media/browser-previews/' + 'c'*48 + '/video')))
    page.route('**/api/media/browser-previews/*/video', lambda r: r.fulfill(body=media[0], content_type='video/mp4'))
    page.route('**/api/inventory?*', lambda r: r.fulfill(json={
        'total': len(assets), 'sync_history': [{'observed_at': '2026-12-01'}],
        'videos': [dict(filename=name.title()+' study', description='Studio fixture',
                        observed_at='2026-12-01',
                        thumbnail_url='data:image/jpeg;base64,' + base64.b64encode(
                            posters[a['asset_id']]).decode()) for a, name in zip(assets, names)]}))
    page.route('**/api/earnings', lambda r: r.fulfill(json={'available': False}))
    return page, errors


def wait_for_asset_presentation(page):
    """Wait for the visible rail order and artwork to settle before comparison."""
    page.evaluate("""async () => {
      let last='', stable=0;
      for(let i=0;i<40;i++){
        const viewport=document.querySelector('.mf-workspace-scroll')?.getBoundingClientRect();
        const visible=n=>{const r=n.getBoundingClientRect();return viewport && r.width>0 &&
          r.bottom>viewport.top && r.top<viewport.bottom && r.right>viewport.left && r.left<viewport.right};
        const rails=[...document.querySelectorAll('.mf-asset-rail')].filter(visible);
        const signature=JSON.stringify(rails.map(r=>[r.dataset.kind,
          [...r.querySelectorAll('.mf-tile')].filter(visible).map(t=>[
            t.dataset.assetKey,[...t.querySelectorAll('img[src]')].map(im=>[im.src,im.complete,im.naturalWidth])])]));
        if(rails.length && signature===last)stable++;else stable=0;
        if(stable>=5)return;
        last=signature;await new Promise(resolve=>setTimeout(resolve,150));
      }
      throw Error('Visible asset artwork did not settle');
    }""")

def photo_snapshot(page, device, name):
    if name == 'assets':
        wait_for_asset_presentation(page)
    page.evaluate('document.fonts.ready')
    page.wait_for_timeout(400)
    data = page.screenshot(animations='disabled', caret='hide')
    if output := os.environ.get('VIS_CAPTURE_OUTPUT'):
        dest = Path(output) / 'populated' / device / (name + '.png')
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    if name in ('portfolio', 'portfolio-inventory') and name not in WORKSPACE_NAMES:
        portfolio_signature(data, f'{device}/{name}')
        return
    base = (PHOTO_BASE.parent / 'vis-13-photo' if name == 'home' else
            PHOTO_BASE.parent / 'vis-12-photo' if name in WORKSPACE_NAMES else
            PHOTO_BASE if PHOTO_CAPTURE == '1' or name != 'assets' else PHOTO_BASE.parent / 'vis-04')
    path = base / device / (('assets-photo' if name == 'assets' and base.name == 'vis-04' else name) + '.png')
    if name in CONTEXT_NAMES:
        path = PHOTO_BASE.parent / 'vis-15-context-photo' / device / (name + '.png')
        if CONTEXT_CAPTURE:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return
    if name in RESPONSIVE_NAMES:
        path = PHOTO_BASE.parent / ('vis-15-photo' if name in SIZING_NAMES else 'vis-14-photo') / device / (name + '.png')
        if RESPONSIVE_CAPTURE or (SIZING_CAPTURE and name in SIZING_NAMES):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return
    if (name == 'home' and os.environ.get('VIS_HOME_BASELINE_CAPTURE') == '1') or (WORKSPACE_CAPTURE == '1' and name in WORKSPACE_NAMES and name != 'home') or PHOTO_CAPTURE == '1' or PHOTO_CAPTURE == name:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return
    expected = Image.open(path).convert('RGB')
    actual = Image.open(BytesIO(data)).convert('RGB')
    assert actual.size == expected.size
    diff = ImageChops.difference(actual, expected)
    changed = sum(1 for pixel in diff.getdata() if max(pixel) > 24)
    assert changed / (actual.width * actual.height) < .005, f'{device}/{name}: {changed} changed pixels'


def test_populated_surfaces(photo_surface):
    page, errors = photo_surface
    # Each viewport is an independent visual baseline, not a resumed editing session.
    page.add_init_script("sessionStorage.removeItem('companion.editor-recovery.v1')")
    for device, size in [('mobile', (390, 844)), ('desktop', (1440, 900))]:
        page.set_viewport_size(dict(width=size[0], height=size[1]))
        page.goto('https://companion.test/')
        page.get_by_role('button', name='Open media library').click()
        page.locator('[data-view="media-first"]').click()
        navigate(page, 'Home')
        expect(page.get_by_text('Studio study', exact=True).first).to_be_visible()
        page.wait_for_function("document.querySelector('.mf-home-feature img[src]')?.naturalWidth > 0")
        photo_snapshot(page, device, 'home')
        navigate(page, 'Assets')
        expect(page.locator('.mf-catalog-artwork .mf-tile').first).to_be_visible()
        page.wait_for_function("document.querySelector('.mf-catalog-artwork img[src]')?.naturalWidth > 0")
        photo_snapshot(page, device, 'assets')
        page.route('**/api/media/clips', lambda r: r.fallback() if r.request.method != 'GET' else r.fulfill(json={'clips': [
            dict(clip_id=f'{i+20:064x}', asset_id=f'{i+1:064x}', revision=REV,
                 name=name+' interval', start=0, end=3)
            for i, name in enumerate(('Coffee', 'Chelsea', 'Astronaut'))]}))
        navigate(page, 'Library')
        expect(page.get_by_role('button', name='Kept intervals')).to_be_visible()
        page.wait_for_function("document.querySelector('#mf-content .mf-cover-layer img[src]')?.naturalWidth > 0")
        photo_snapshot(page, device, 'library')
        navigate(page, 'Projects')
        expect(page.get_by_role('button', name='Open Studio study')).to_be_visible()
        photo_snapshot(page, device, 'projects')
        page.locator('.mf-app-nav [data-primary=portfolio]').click()
        page.locator('#inventory-query').press('Enter')
        expect(page.get_by_text('Coffee study', exact=True).first).to_be_visible()
        photo_snapshot(page, device, 'portfolio')
        page.get_by_text('Coffee study', exact=True).first.scroll_into_view_if_needed()
        photo_snapshot(page, device, 'portfolio-inventory')
        navigate(page, 'Home')
        page.get_by_role('button', name='Create a production').click()
        expect(page.get_by_role('heading', name='Discover footage')).to_be_visible()
        photo_snapshot(page, device, 'discovery')
        page.get_by_role('button', name='Open Coffee study').click()
        page.get_by_role('button', name='Media actions').click()
        page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Review interval').click()
        # This protected capture represents the resting review, not a playing handoff.
        page.locator('.mf-review-media article').evaluate('(card) => card.stopImmersive?.()')
        assert page.locator('#mf-workspace-toolbar').is_hidden()
        photo_snapshot(page, device, 'review')
        page.get_by_role('button', name='Add to project').click()
        page.locator('#composition-builder .edit-commit').click()
        page.get_by_role('button', name='Add source').click()
        page.locator('.edit-media-drawer .media-visual[role=button]').nth(1).click()
        page.locator('#composition-builder .edit-commit').click()
        photo_snapshot(page, device, 'composition')
        navigate(page, 'Deliver')
        page.locator('.mf-production-picker,.mf-delivery-main').first.wait_for()
        if not page.get_by_role('heading', name='Studio study').is_visible():
            page.locator('.mf-production-picker button').filter(has_text='Studio study').first.click()
        expect(page.get_by_role('heading', name='Studio study')).to_be_visible()
        expect(page.locator('.mf-delivery-main')).not_to_contain_text('Cannot read properties')
        photo_snapshot(page, device, 'delivery')
    assert not errors


def test_home_library_and_exact_project_resume(photo_surface):
    page, errors = photo_surface
    revision = 'f' * 64
    timeline = [dict(selection_id=str(i + 1) * 64,
                     source=dict(asset_id=asset * 64, revision=REV),
                     source_interval=dict(start=0, end=1000000, rate=1000000),
                     timeline_start=i * 1000000, duration=1000000,
                     clip_start=0, clip_end=1)
                for i, asset in enumerate('ac')]
    production = dict(name='Studio study', revision_id=revision, composition_id='e'*64,
        source_stale=False, source_names={a * 64: a + '.mov' for a in 'ac'},
        content=dict(duration=2000000, timeline=timeline, audio='preserve', captions=[],
                     output=dict(width=1920, height=1080, container='mp4', fit='contain',
                                 crop_confirmed=False)))
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': [production]}))
    writes = []
    page.on('request', lambda r: writes.append(r.url)
            if r.method == 'POST' and not r.url.endswith('/api/media/library/atlas') else None)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    page.get_by_role('button', name='Explore library').click()
    expect(page.get_by_role('heading', name='Library')).to_be_visible()
    navigate(page, 'Home')
    preview_production(page, 'Studio study')
    page.get_by_role('button', name='Media actions').click()
    expect(page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Open production')).to_be_visible()
    expect(page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Prepare delivery')).to_be_visible()
    assert not writes
    assert not errors


def snapshot(page, device, name):
    if name == 'assets':
        wait_for_asset_presentation(page)
    path = (BASE.parent / 'vis-04' if name == 'assets' else BASE) / device / (name + '.png')
    if name in WORKSPACE_NAMES:
        path = BASE.parent / ('vis-13' if name == 'home' else 'vis-12') / device / (name + '.png')
    if name in RESPONSIVE_NAMES:
        path = BASE.parent / ('vis-15' if name in SIZING_NAMES else 'vis-14') / device / (name + '.png')
    page.evaluate('document.fonts.ready')
    page.evaluate("""async () => {
      for (const v of document.querySelectorAll('video')) {
        v.pause();
        if (v.readyState >= 2 && v.currentTime > 0) {
          await new Promise(resolve => {
            v.addEventListener('seeked', resolve, {once:true});
            v.currentTime = 0; setTimeout(resolve, 500);
          });
        }
      }
    }""")
    page.wait_for_timeout(150)
    data = page.screenshot(animations='disabled', caret='hide')
    if name in CONTEXT_NAMES:
        path = BASE.parent / 'vis-15-context' / device / (name + '.png')
        if CONTEXT_CAPTURE:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return
    if (RESPONSIVE_CAPTURE and name in RESPONSIVE_NAMES) or (SIZING_CAPTURE and name in SIZING_NAMES):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return
    if output := os.environ.get('VIS_CAPTURE_OUTPUT'):
        capture = Path(output) / device / (name + '.png')
        capture.parent.mkdir(parents=True, exist_ok=True)
        capture.write_bytes(data)
    if name == 'portfolio' and name not in WORKSPACE_NAMES:
        portfolio_signature(data, f'protected/{device}/{name}')
        return
    if (name == 'home' and os.environ.get('VIS_HOME_BASELINE_CAPTURE') == '1') or (WORKSPACE_CAPTURE == '1' and name in WORKSPACE_NAMES and name != 'home') or CAPTURE == '1' or CAPTURE == name:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return
    assert path.exists(), f'Missing protected baseline: {path}'
    expected = Image.open(path).convert('RGB')
    actual = Image.open(BytesIO(data)).convert('RGB')
    assert actual.size == expected.size
    diff = ImageChops.difference(actual, expected)
    changed = sum(1 for pixel in diff.getdata() if max(pixel) > 24)
    assert changed / (actual.width * actual.height) < .005, (
        f'{device}/{name}: {changed} pixels changed; review the visual delta')


def test_home_visual_baseline(surface):
    page, _, errors = surface
    for device, size in [('mobile', (390, 844)), ('desktop', (1440, 900))]:
        page.set_viewport_size(dict(width=size[0], height=size[1]))
        navigate(page, 'Home')
        snapshot(page, device, 'home')
    assert not errors


def test_home_photo_visual_baseline(photo_surface):
    page, errors = photo_surface
    for device, size in [('mobile', (390, 844)), ('desktop', (1440, 900))]:
        page.set_viewport_size(dict(width=size[0], height=size[1]))
        page.goto('https://companion.test/')
        page.get_by_role('button', name='Open media library').click()
        page.locator('[data-view="media-first"]').click()
        navigate(page, 'Home')
        page.wait_for_function("document.querySelector('.mf-home-feature img[src]')?.naturalWidth > 0")
        photo_snapshot(page, device, 'home')
    assert not errors


@pytest.mark.parametrize('size', [(320, 568), (390, 844), (844, 390), (1440, 900)])
def test_featured_home_fits_with_recent_footage(photo_surface, size):
    page, errors = photo_surface
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    navigate(page, 'Home')
    expect(page.locator('.mf-home-feature')).to_be_visible()
    expect(page.locator('.mf-home-hero .mf-tile').first).to_be_visible()
    if size == (390, 844):
        assert page.locator('.mf-workspace-scroll').evaluate('(n) => n.scrollHeight <= n.clientHeight + 1')
    assert page.locator('.mf-home-hero').evaluate('(n) => n.scrollHeight <= n.clientHeight + 1')
    assert not errors


def test_protected_surfaces(surface):
    page, _, errors = surface
    for device, size in [('mobile', (390, 844)), ('desktop', (1440, 900))]:
        page.set_viewport_size(dict(width=size[0], height=size[1]))
        navigate(page, 'Home')
        snapshot(page, device, 'home')
        for name in ('Assets', 'Library', 'Projects'):
            navigate(page, name)
            expect(page.get_by_role('heading', name=name, exact=True)).to_be_visible()
            snapshot(page, device, name.lower())
        page.locator('.mf-app-nav [data-primary=portfolio]').click()
        expect(page.locator('#view-portfolio')).to_be_visible()
        snapshot(page, device, 'portfolio')
        navigate(page, 'Home')
        page.get_by_role('button', name='Create a production').click()
        expect(page.get_by_role('heading', name='Discover footage')).to_be_visible()
        snapshot(page, device, 'discovery')
        page.get_by_role('button', name='Open Workshop footage').click()
        page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
        snapshot(page, device, 'inline-preview')
        page.get_by_role('button', name='Media actions').click()
        page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Review interval').click()
        # Protected baseline depicts the resting review state.
        page.locator('.mf-review-media article').evaluate('(card) => card.stopImmersive?.()')
        assert page.locator('#mf-workspace-toolbar').is_hidden()
        snapshot(page, device, 'review')
        page.get_by_role('button', name='Add to project').click()
        expect(page.locator('#view-media-first #composition-builder')).to_be_visible()
        snapshot(page, device, 'composition')
        navigate(page, 'Deliver')
        snapshot(page, device, 'delivery')
        navigate(page, 'Home')
    assert not errors


def test_workspace_diagnostics_reports_aggregate_metrics(surface):
    page, _, errors = surface
    navigate(page, 'Home')
    page.locator('.mf-menu summary').click()
    page.locator('#mf-diagnostics-open').click()
    output = page.get_by_role('dialog', name='Workspace diagnostics').locator('pre')
    expect(output).to_contain_text('Workspace first content:')
    expect(output).to_contain_text('Bridge requests:')
    expect(output).to_contain_text('Loaded artwork:')
    expect(output).to_contain_text('Mounted media:')
    assert not errors


@pytest.mark.parametrize('size', [(390, 844), (1440, 900)])
def test_spatial_player_geometry_and_ownership(surface, size):
    page, _, errors = surface
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.emulate_media(reduced_motion='no-preference')
    def review_pause():
        if os.environ.get('VIS_RECORD_DIR'):
            page.wait_for_timeout(700)
    navigate(page, 'Assets')
    rail = page.locator('[data-rail="rail:workshop"]')
    tile = rail.locator('.mf-tile').first
    tile.scroll_into_view_if_needed()

    def geometry():
        return rail.evaluate("""r => {
          const rect=n=>{const b=n.getBoundingClientRect();return [b.x,b.y,b.width,b.height]};
          const section=r.closest('.mf-asset-rail');
          return {tiles:[...r.querySelectorAll('.mf-tile')].map(rect),rail:rect(r),
            next:section.nextElementSibling?rect(section.nextElementSibling):null,
            scroll:[scrollX,scrollY,r.scrollLeft,document.querySelector('.mf-workspace-scroll').scrollTop]};
        }""")

    original = geometry()
    tile.get_by_role('button', name='Open Workshop footage').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    tile.locator('video').evaluate('(v) => {window.visVideo=v;v.pause();v.currentTime=.5}')
    assert geometry() == original
    review_pause()
    # Locator.click scrolls its target into view even when already on screen.
    # Use the visible control's coordinates to measure the actual gesture.
    expand = page.get_by_role('button', name='Expand video').bounding_box()
    assert expand
    page.mouse.click(expand['x'] + expand['width']/2, expand['y'] + expand['height']/2)
    expect(page.locator('.mf-spatial-player:popover-open')).to_have_count(1)
    # Sample while the shared element is moving, then after each state change.
    samples = page.evaluate("""async () => {
      const r=document.querySelector('[data-rail="rail:workshop"]'), out=[];
      for(let i=0;i<5;i++){await new Promise(requestAnimationFrame);
        const b=r.getBoundingClientRect();out.push([b.x,b.y,b.width,b.height,scrollX,scrollY,r.scrollLeft,
          document.querySelector('.mf-workspace-scroll').scrollTop])}
      return out
    }""")
    assert all(s == [*original['rail'], *original['scroll']] for s in samples), (original, samples)
    assert geometry() == original
    review_pause()
    page.get_by_role('button', name='Minimize player').click()
    expect(page.locator('.mf-spatial-player.mf-docked:popover-open')).to_have_count(1)
    page.locator('.mf-spatial-player.mf-docked').evaluate('(n) => Promise.all(n.getAnimations().map(a => a.finished.catch(() => {})))')
    dock = page.locator('.mf-spatial-player.mf-docked').bounding_box()
    assert dock['width'] <= 224
    nav = page.locator('.mf-app-nav')
    if nav.evaluate("(n) => getComputedStyle(n).position === 'fixed'"):
        assert dock['y'] + dock['height'] <= nav.bounding_box()['y']
    assert geometry() == original
    assert page.locator('.mf-spatial-player video').evaluate('(v) => v === window.visVideo && v.paused')
    review_pause()
    page.get_by_role('button', name='Restore player').click()
    expect(page.locator('.mf-spatial-player:not(.mf-docked):popover-open')).to_have_count(1)
    assert geometry() == original
    review_pause()
    page.locator('.mf-spatial-player video').evaluate('(v) => {void v.play()}')
    page.wait_for_function('window.visVideo.currentTime > .65 && !window.visVideo.paused')
    page.keyboard.press('Escape')
    expect(page.locator('.mf-spatial-player:popover-open')).to_have_count(0)
    assert geometry() == original
    assert tile.locator('video').evaluate('(v) => v === window.visVideo && !v.paused')
    page.get_by_role('button', name='Close preview').click()
    assert geometry() == original
    assert not errors


def test_spatial_dock_orientation(surface):
    page, _, errors = surface
    navigate(page, 'Assets')
    tile = page.locator('[data-rail="rail:workshop"] .mf-tile').first
    tile.get_by_role('button', name='Open Workshop footage').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    tile.locator('video').evaluate('(v) => {window.visVideo=v;v.pause()}')
    page.get_by_role('button', name='Expand video').click()
    page.get_by_role('button', name='Minimize player').click()
    for width, height in [(844, 390), (390, 844)]:
        page.set_viewport_size({'width': width, 'height': height})
        player = page.locator('.mf-spatial-player.mf-docked')
        # Resize events update the dock's navigation inset on the next frame.
        page.wait_for_function("""() => {
          const p=document.querySelector('.mf-spatial-player.mf-docked').getBoundingClientRect();
          const nav=document.querySelector('.mf-app-nav');
          const bottom=getComputedStyle(nav).position==='fixed'?nav.getBoundingClientRect().top:innerHeight;
          return p.top>=0 && p.bottom<=bottom;
        }""")
        player.evaluate('(n) => Promise.all(n.getAnimations().map(a => a.finished.catch(() => {})))')
        bounds = player.bounding_box()
        assert 0 <= bounds['x'] and bounds['x'] + bounds['width'] <= width
        assert 0 <= bounds['y'] and bounds['y'] + bounds['height'] <= height
        assert player.locator('video').evaluate('(v) => v === window.visVideo && v.paused')
        nav = page.locator('.mf-app-nav')
        if nav.evaluate("(n) => getComputedStyle(n).position === 'fixed'"):
            assert bounds['y'] + bounds['height'] <= nav.bounding_box()['y']
    page.get_by_role('button', name='Restore player').click()
    assert page.locator('.mf-spatial-player video').evaluate('(v) => v === window.visVideo')
    page.get_by_role('button', name='Close preview').click()
    assert not errors
