"""VIS-09: navigation is presentation only; editorial transfer is explicit."""
import os
from pathlib import Path
import subprocess

import pytest
from playwright.sync_api import expect
from test_media_first_browser import surface, media, navigate
from test_visual_contracts import photo_surface, PHOTOS


@pytest.fixture(scope='module')
def photographic_video(tmp_path_factory):
    folder = tmp_path_factory.mktemp('vis09-photo-video')
    videos = {}
    for i, name in enumerate(('coffee', 'chelsea', 'astronaut', 'rocket', 'camera'), 1):
        path = folder / (name + '.mp4')
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-loop', '1', '-i',
                        str(PHOTOS / (name + '.jpg')), '-t', '4', '-vf',
                        "scale=960:540:force_original_aspect_ratio=increase,crop=960:540,"
                        "zoompan=z='min(zoom+0.0008,1.10)':d=1:s=640x360:fps=24",
                        '-c:v', 'libx264', '-threads', '2', '-pix_fmt', 'yuv420p',
                        '-movflags', '+faststart', str(path)], check=True)
        videos[f'{i:064x}'] = path.read_bytes()
    return videos


@pytest.fixture
def photo_playback(photo_surface, photographic_video):
    page, errors = photo_surface
    def preview(route):
        body = route.request.post_data_json
        sid = body['asset_id'][-48:]
        route.fulfill(json=dict(**body, session_id=sid, source_duration=4, state='ready',
            network_allowed=False, policy_managed=True, original_export=False,
            url='/api/media/browser-previews/' + sid + '/video'))
    def video(route):
        sid = route.request.url.split('/')[-2]
        data = next((v for k, v in photographic_video.items() if k.endswith(sid)), None)
        if data is None:
            route.abort()
        else:
            route.fulfill(body=data, content_type='video/mp4', headers={'Accept-Ranges': 'bytes'})
    page.route('**/api/media/browser-previews', preview)
    page.route('**/api/media/browser-previews/*/video', video)
    return page, errors


def test_dock_navigation_and_editorial_handoff(photo_playback):
    page, errors = photo_playback
    writes = []
    page.on('request', lambda r: writes.append(r.url) if r.method != 'GET' and '/api/media/library/atlas' not in r.url else None)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    navigate(page, 'Assets')
    tile = page.locator('.mf-catalog-artwork .mf-tile').first
    tile.locator('.media-visual').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.evaluate("""() => {
      window.originalVideo=document.querySelector('.mf-tile[data-preview=true] video');
      window.originalSrc=window.originalVideo.currentSrc;
    }""")
    page.wait_for_function("!window.originalVideo.paused && window.originalVideo.currentTime > 0")
    page.get_by_role('button', name='Expand video').click()
    page.get_by_role('button', name='Minimize player').click()
    for destination in ('Home', 'Library', 'Projects', 'Assets'):
        navigate(page, destination)
        expect(page.locator('.mf-spatial-player.mf-docked:popover-open')).to_have_count(1)
        assert page.locator('#mf-session-layer .mf-tile-title:visible').count() == 0
        assert page.evaluate("""() => {
          const v=document.querySelector('.mf-spatial-player video');
          return v===window.originalVideo && v.currentSrc===window.originalSrc;
        }""")
    assert page.locator('#view-media-first #composition-builder').count() == 0
    navigate(page, 'Portfolio')
    expect(page.locator('#view-portfolio')).to_be_visible()
    expect(page.locator('.mf-spatial-player.mf-docked:popover-open')).to_have_count(1)
    assert page.evaluate("document.querySelector('.mf-spatial-player video') === window.originalVideo")
    navigate(page, 'Home')
    page.get_by_role('button', name='Restore player').click()
    page.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Review interval').click()
    expect(page.get_by_role('heading', name='Review footage')).to_be_visible()
    assert page.evaluate("document.querySelector('.mf-review-media video') === window.originalVideo")
    page.get_by_role('button', name='Add to project').click()
    expect(page.locator('#composition-builder .edit-viewer-card')).to_be_visible()
    assert page.evaluate("document.querySelector('#composition-builder .edit-viewer-card video') === window.originalVideo")
    # Navigation does not save or commit an editorial selection.
    assert not any('/api/media/compositions' in url for url in writes)
    assert not errors


def test_explicit_new_preview_replaces_docked_session(photo_playback):
    page, errors = photo_playback
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    navigate(page, 'Assets')
    visuals = page.locator('.mf-catalog-artwork .mf-tile .media-visual')
    visuals.first.click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.evaluate("window.previousVideo=document.querySelector('.mf-tile[data-preview=true] video')")
    page.get_by_role('button', name='Expand video').click()
    page.get_by_role('button', name='Minimize player').click()
    key = page.locator('.mf-tile[data-preview=true]').get_attribute('data-asset-key')
    target = page.locator('.mf-catalog-artwork .mf-tile').filter(has=page.locator('.media-visual[role=button]'))
    other = next(t for t in target.all() if t.get_attribute('data-asset-key') != key
                 and not t.get_attribute('data-asset-key').startswith(('compilation:', 'rendered:')))
    other.locator('.media-visual').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    assert page.evaluate("""() => {
      const current=document.querySelector('.mf-tile[data-preview=true] video');
      return current!==window.previousVideo && window.previousVideo.paused &&
        document.querySelectorAll('.mf-spatial-player:popover-open').length===0;
    }""")
    assert not errors


def demo_frame(page, device, name):
    if not (root := os.getenv('VIS09_DEMO_DIR')):
        return
    folder = Path(root) / device / name
    folder.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(folder / f'{len(list(folder.glob("*.png"))):03}.png'),
                    animations='allow', caret='hide')


def multidirectional_fixture(page):
    """Offline evidence with distinct, paginated source identities per query."""
    import base64
    from urllib.parse import parse_qs, urlsplit
    from test_media_first_browser import REV
    # Distinct offline scenes per query; thumbnails follow the scene description.
    # The tablet can display four posters simultaneously. Avoid repeating a
    # photograph in that window; repeated fixture art previously looked like
    # duplicate search results even when source identities differed.
    scenes = (
        (('coffee', 'Espresso preparation'), ('chelsea', 'Cat portrait'),
         ('astronaut', 'Astronaut portrait'), ('rocket', 'Launch equipment'), ('camera', 'Studio camera')),
        (('chelsea', 'Wildlife portrait'), ('rocket', 'Launch beneath an open sky'),
         ('coffee', 'Coffee study'), ('camera', 'Camera study'), ('astronaut', 'Astronaut portrait')),
        (('camera', 'Camera equipment'), ('rocket', 'Rocket machinery'),
         ('astronaut', 'Flight equipment'), ('coffee', 'Coffee equipment'), ('chelsea', 'Animal study')),
        (('astronaut', 'Astronaut interview portrait'), ('camera', 'Photographer portrait study'),
         ('chelsea', 'Cat portrait'), ('coffee', 'Coffee study'), ('rocket', 'Launch study')),
    )
    entries = [scenes[group][i % len(scenes[group])] for group in range(4) for i in range(16)]
    assets = [dict(asset_id=f'{i:064x}', revision=REV, filename=f'{title} {i:02}.mov',
                   source='apple_photos', media_type='video', duration=4)
              for i, (_, title) in enumerate(entries, 1)]
    photos = {name: base64.b64encode((PHOTOS / (name + '.jpg')).read_bytes()).decode()
              for name, _ in entries}
    def thumbnail(route):
        n = int(route.request.url.split('/assets/')[1].split('/')[0], 16)
        route.fulfill(json={'state': 'ready', 'jpeg': photos[entries[(n-1) % len(entries)][0]], 'quality': 'full'})
    def search(route):
        q = parse_qs(urlsplit(route.request.url).query)['query'][0]
        group = next((i for i, prefix in enumerate(
            ('woodworking', 'natural landscapes', 'electronic', 'spoken explanation')) if q.startswith(prefix)), 0)
        rows = assets[group*16:(group+1)*16]
        route.fulfill(json={'matches': [dict(**a, provider='apple_photos', score=20-i,
            node_id=a['asset_id'], signals={'semantic': .7},
            observation=dict(predicate='spoken_text' if group == 3 else 'sampled_video_description',
                             coverage='sampled_frames', value=entries[group*16+i][1]))
            for i, a in enumerate(rows)]})
    page.route('**/api/assets/*/thumbnail?*', thumbnail)
    def atlas(route):
        from io import BytesIO
        from PIL import Image
        body = route.request.post_data_json
        size = body['size']
        sheet = Image.new('RGB', (size * 8, size * 8), (32, 37, 44))
        for i, ref in enumerate(body['items']):
            n = int(ref['asset_id'], 16)
            image = Image.open(BytesIO(base64.b64decode(photos[entries[(n-1) % len(entries)][0]]))).convert('RGB')
            image.thumbnail((size, size), Image.Resampling.LANCZOS)
            sheet.paste(image, ((i % 8) * size + (size-image.width)//2,
                                (i // 8) * size + (size-image.height)//2))
        output = BytesIO()
        sheet.save(output, format='JPEG', quality=90)
        route.fulfill(body=output.getvalue(), content_type='image/jpeg',
                      headers={'X-Atlas-Ready': '1' * len(body['items'])})
    page.route('**/api/media/library/atlas', atlas)
    page.route('**/api/media/search?*', search)
    page.route('**/api/media/card-context?*', lambda r: r.fulfill(json={'assets': assets}))
    productions = [dict(name=title, revision_id=f'{i+100:064x}',
                        content=dict(duration=4000000, timeline=[
                            dict(source=dict(asset_id=a['asset_id'], revision=REV),
                                 source_interval=dict(start=0, end=1000000),
                                 timeline_start=j*1000000, duration=1000000)
                            for j, a in enumerate(assets[i:i+4])]))
                   for i, title in ((1, 'Studio process sequence'), (5, 'Launch systems sequence'))]
    page.route('**/api/media/compositions', lambda r: r.fulfill(json={'compositions': productions}))
    group = dict(relationship_id='d'*64, kind='recording_session_candidate', start_ms=1700000000000,
                 sources=[dict(asset_id=a['asset_id'], revision=REV,
                               capture_time_ms=1700000000000+i*1000)
                          for i, a in enumerate(assets[48:56])])
    page.route('**/api/media/relationships/collections?*', lambda r: r.fulfill(json={
        'relationships': [group] if 'recording_session_candidate' in r.request.url else []}))
    page.route('**/api/media/assets/*/seed-discovery?*', lambda r: r.fulfill(json={
        'seed_asset_id': assets[0]['asset_id'], 'seed_revision': REV, 'candidate_id': 'e'*64,
        'sources': [dict(asset_id=a['asset_id'], revision=REV) for a in assets[16:22]]}))


def test_assets_distinct_spatial_rails(photo_playback):
    page, errors = photo_playback
    multidirectional_fixture(page)
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    navigate(page, 'Assets')
    workshop = page.locator('[data-rail="rail:workshop"]')
    nature = page.locator('[data-rail="rail:nature"]')
    expect(workshop.locator('.mf-tile')).to_have_count(8)
    for i in range(3):
        expect(workshop.locator('.mf-tile').nth(i).locator('.media-visual img[src]').first).to_be_attached()
    assert workshop.locator('.mf-tile').evaluate_all("(tiles) => new Set(tiles.map(t => t.dataset.assetKey)).size") == 8
    posters = workshop.locator('.mf-tile').evaluate_all(
        "(tiles) => tiles.slice(0,3).map(t => [t.dataset.assetKey, t.querySelector('.media-visual img[src]').src])")
    import hashlib
    fingerprints = [(key, hashlib.sha256(src.encode()).hexdigest()[:10]) for key, src in posters]
    assert len({fingerprint for _, fingerprint in fingerprints}) == 3, fingerprints
    nature.scroll_into_view_if_needed()
    expect(nature.locator('.mf-tile')).to_have_count(8)
    assert workshop.locator('.mf-tile').first.get_attribute('data-asset-key') != nature.locator('.mf-tile').first.get_attribute('data-asset-key')
    nature.evaluate('(n) => n.scrollLeft=n.scrollWidth')
    expect(nature.locator('.mf-tile')).to_have_count(16)
    assert nature.locator('.mf-tile').count() <= 24
    production = page.locator('[data-rail="rail:saved_productions"]')
    production.scroll_into_view_if_needed()
    expect(production.locator('.mf-tile')).to_have_count(2)
    first = workshop.locator('.mf-tile').first
    first.locator('.media-visual').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Find related footage').click()
    related = page.locator('[data-rail^="related:"]')
    related.scroll_into_view_if_needed()
    expect(related.locator('.mf-tile')).to_have_count(6)
    played = page.locator('[data-rail="rail:played_session"]')
    played.scroll_into_view_if_needed()
    expect(played.locator('.mf-tile')).to_have_count(1)
    navigate(page, 'Home')
    navigate(page, 'Assets')
    expect(nature.locator('.mf-tile').first).to_be_attached()
    page.wait_for_function("document.querySelector('[data-rail=\"rail:nature\"]').scrollLeft > 0")
    assert not errors


@pytest.mark.parametrize('device,size', [('mobile', (390, 844)), ('desktop', (1440, 900))])
def test_vis09_interaction_evidence(photo_playback, device, size):
    page, errors = photo_playback
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.emulate_media(reduced_motion='no-preference')
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    navigate(page, 'Assets')
    tile = page.locator('.mf-catalog-artwork .mf-tile').first
    tile.locator('img[src]').first.wait_for()
    tile.scroll_into_view_if_needed()
    demo_frame(page, device, 'resting')
    tile.locator('.media-visual').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    demo_frame(page, device, 'resting')
    for _ in range(3):
        demo_frame(page, device, 'inline')
        page.wait_for_timeout(120)
    page.get_by_role('button', name='Expand video').click()
    for _ in range(4):
        for name in ('expansion', 'backdrop'):
            demo_frame(page, device, name)
    page.get_by_role('button', name='Minimize player').click()
    for _ in range(3):
        demo_frame(page, device, 'docking')
        page.wait_for_timeout(80)
    navigate(page, 'Library')
    demo_frame(page, device, 'browsing-docked')
    navigate(page, 'Projects')
    demo_frame(page, device, 'browsing-docked')
    page.get_by_role('button', name='Restore player').click()
    for _ in range(4):
        demo_frame(page, device, 'restoration')
    demo_frame(page, device, 'dismissal')
    page.get_by_role('button', name='Close preview').click()
    demo_frame(page, device, 'dismissal')
    # Projects uses the same compilation surface and existing sequence player.
    navigate(page, 'Projects')
    tile = page.locator('.mf-production-card').first
    preview = tile.locator('..').locator('.mf-object-preview')
    preview.focus()
    preview.click()
    page.wait_for_function("document.querySelector('.mf-production-card video')?.readyState >= 2")
    demo_frame(page, device, 'cross-source')
    # The sequence reuses the video element as its authorized source changes.
    video = page.locator('.mf-production-card video')
    video.evaluate('(v) => {window.sequenceVideo=v;window.firstSequenceSrc=v.currentSrc}')
    for _ in range(3):
        page.wait_for_function("""() => {
          const v=document.querySelector('.mf-production-card video');
          return v && v === window.sequenceVideo && v.currentSrc && v.currentSrc !== window.firstSequenceSrc
            && v.readyState >= 2
        }""", timeout=8000)
        page.evaluate("window.firstSequenceSrc=window.sequenceVideo.currentSrc")
        demo_frame(page, device, 'cross-source')
    assert not errors


@pytest.mark.parametrize('device,size', [('mobile', (390, 844)), ('desktop', (1440, 900))])
def test_vis10_dense_evidence(photo_playback, device, size):
    """Capture actual Chromium compositor frames for the revision review clock."""
    if not os.getenv('VIS09_DEMO_DIR'):
        pytest.skip('Set VIS09_DEMO_DIR to capture interaction evidence')
    import base64
    import json
    import shutil
    import time
    page, errors = photo_playback
    page.set_viewport_size(dict(width=size[0], height=size[1]))
    page.emulate_media(reduced_motion='no-preference')
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    navigate(page, 'Assets')
    tile = page.locator('.mf-catalog-artwork .mf-tile').first
    tile.locator('img[src]').first.wait_for()
    tile.scroll_into_view_if_needed()

    def record(name, route, action, duration):
        folder = Path(os.environ['VIS09_DEMO_DIR']) / device / name
        folder.mkdir(parents=True, exist_ok=True)
        frames = []
        initial = page.screenshot(animations='allow', caret='hide')
        start = time.monotonic()
        epoch = time.time()
        def save(data, suffix, at=None):
            filename = f'{len(frames):05d}.{suffix}'
            (folder / filename).write_bytes(data)
            t = time.monotonic() - start if at is None else at
            frames.append({'file': filename, 'time': max(0, t, frames[-1]['time'] if frames else 0)})
        save(initial, 'png', 0)
        cdp = page.context.new_cdp_session(page)
        def frame(event):
            save(base64.b64decode(event['data']), 'jpg', event.get('metadata', {}).get('timestamp', time.time()) - epoch)
            cdp.send('Page.screencastFrameAck', {'sessionId': event['sessionId']})
        cdp.on('Page.screencastFrame', frame)
        cdp.send('Page.startScreencast', {'format': 'jpeg', 'quality': 90,
            'maxWidth': size[0], 'maxHeight': size[1], 'everyNthFrame': 1})
        action()
        page.wait_for_timeout(duration)
        cdp.send('Page.stopScreencast')
        cdp.detach()
        save(page.screenshot(animations='allow', caret='hide'), 'png')
        (folder / 'frames.json').write_text(json.dumps(
            {'route': route, 'duration': time.monotonic() - start, 'frames': frames}))

    record('resting', 'Assets / resting artwork', lambda: None, 300)
    record('inline', 'Assets / inline playback', lambda: tile.locator('.media-visual').click(), 800)
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    record('expansion', 'Assets / expand player',
           lambda: page.get_by_role('button', name='Expand video').click(), 450)
    base = Path(os.environ['VIS09_DEMO_DIR']) / device
    shutil.copytree(base / 'expansion', base / 'backdrop', dirs_exist_ok=True)
    import json
    backdrop = base / 'backdrop' / 'frames.json'
    timing = json.loads(backdrop.read_text())
    timing['route'] = 'Assets / backdrop during expansion'
    backdrop.write_text(json.dumps(timing))
    record('docking', 'Assets / minimize player',
           lambda: page.get_by_role('button', name='Minimize player').click(), 450)
    def browse():
        navigate(page, 'Library')
        expect(page.locator('#mf-session-layer .mf-tile-title')).to_be_hidden()
        page.wait_for_timeout(400)
        navigate(page, 'Projects')
    record('browsing-docked', 'Library to Projects / docked playback', browse, 450)
    record('restoration', 'Projects / restore player',
           lambda: page.get_by_role('button', name='Restore player').click(), 450)
    record('dismissal', 'Projects / close preview',
           lambda: page.get_by_role('button', name='Close preview').click(), 350)
    tile = page.locator('.mf-production-card').first
    preview = tile.locator('..').locator('.mf-object-preview')
    record('cross-source', 'Projects / four-source composition playback',
           lambda: (preview.focus(), preview.click()), 4500)
    page.goto('https://companion.test/')
    multidirectional_fixture(page)
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    navigate(page, 'Assets')
    def browse_rails():
        rail = page.locator('[data-rail="rail:workshop"]')
        expect(rail.locator('.mf-tile')).to_have_count(8)
        rail.evaluate("(n) => n.scrollTo({left:n.scrollWidth,behavior:'smooth'})")
        page.wait_for_timeout(450)
        page.locator('[data-rail="rail:nature"]').evaluate(
            "(n) => n.closest('section').scrollIntoView({behavior:'smooth',block:'center'})")
        page.wait_for_timeout(450)
        page.locator('[data-rail="rail:engineering"]').evaluate(
            "(n) => n.closest('section').scrollIntoView({behavior:'smooth',block:'center'})")
    record('multidirectional', 'Assets / independent discovery rails', browse_rails, 1200)
    assert not errors


def test_portfolio_workspace_and_dock(photo_playback):
    page, errors = photo_playback
    requests = []
    page.on('request', lambda r: requests.append(r.url))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    navigate(page, 'Assets')
    page.locator('.mf-catalog-artwork .mf-tile .media-visual').first.click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.get_by_role('button', name='Expand video').click()
    page.get_by_role('button', name='Minimize player').click()
    navigate(page, 'Library')
    expect(page.locator('#mf-session-layer .mf-tile-title')).to_be_hidden()
    page.locator('.mf-app-nav').get_by_role('button', name='Portfolio').click()
    expect(page.locator('#view-media-first[data-stage=portfolio] #view-portfolio')).to_be_visible()
    expect(page.locator('.mf-app-nav button')).to_have_count(5)
    expect(page.locator('.mf-spatial-player.mf-docked:popover-open')).to_have_count(1)
    page.get_by_role('button', name='Workspace', exact=True).click()
    page.locator('#inventory-query').fill('coffee')
    page.locator('#inventory-query').press('Enter')
    expect(page.locator('#inventory-results .portfolio-art-label').first).to_be_visible()
    assert any('/api/inventory?' in url and 'collection=workspace' in url and 'query=coffee' in url
               for url in requests)
    page.locator('.mf-app-nav').get_by_role('button', name='Home').click()
    expect(page.locator('.mf-spatial-player.mf-docked:popover-open')).to_have_count(1)
    assert not errors


def test_portfolio_local_lifecycle_is_not_publication(photo_playback):
    page, errors = photo_playback
    writes = []
    page.on('request', lambda r: writes.append(r.url) if r.method != 'GET' and '/api/media/library/atlas' not in r.url else None)
    page.route('**/api/media/destination-receipts?*', lambda r: r.fulfill(json={'receipts': [
        dict(receipt_id='a'*32, state='response_sent', review={'profile': 'personal_story'},
             output_validation={'sha256': 'b'*64})]}))
    page.route('**/api/media/destination-delivery', lambda r: r.fulfill(json={
        'youtube': {'state': 'not_connected', 'upload_authorized': False}}))
    page.goto('https://companion.test/')
    page.get_by_role('button', name='Open media library').click()
    page.locator('[data-view="media-first"]').click()
    page.locator('.mf-app-nav').get_by_role('button', name='Portfolio').click()
    page.get_by_text('Publication & destination activity').click()
    expect(page.get_by_text('personal_story · response sent', exact=False)).to_be_visible()
    expect(page.get_by_text('YouTube: not_connected', exact=False)).to_be_visible()
    page.get_by_role('button', name='Workspace', exact=True).click()
    expect(page.locator('#inventory-collection')).to_have_value('workspace')
    expect(page.locator('#inventory-results .portfolio-art-label').first).to_be_visible()
    assert not writes
    assert not errors
