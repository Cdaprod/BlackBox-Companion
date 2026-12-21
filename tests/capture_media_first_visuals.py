"""Capture the media workspace against local, explicitly supplied visual fixtures.

Run with --fixtures DIR --output DIR [--references DIR]. Fixtures are four
matching .jpg/.mp4 pairs. References, when supplied, are 01.png through 05.png.
No network or Photos access is used; output is for local review.
"""
import argparse
import base64
import hashlib
import html
import json
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
REV = 'b' * 64
NAMES = ('home', 'discovery', 'review', 'composition', 'delivery')


def comparison(reference, viewport, output, label):
    a, b = Image.open(reference).convert('RGB'), Image.open(viewport).convert('RGB')
    a.thumbnail((500, 850))
    b.thumbnail((1000, 850))
    sheet = Image.new('RGB', (a.width + b.width + 36, max(a.height, b.height) + 40), '#151918')
    draw = ImageDraw.Draw(sheet)
    draw.text((8, 8), label, fill='white')
    draw.text((a.width + 24, 8), 'Browser viewport', fill='white')
    sheet.paste(a, (8, 32))
    sheet.paste(b, (a.width + 24, 32))
    sheet.save(output)


def demonstrate_timeline(page, device):
    """Exercise the real editor against local media; never save or render."""
    page.wait_for_timeout(500)
    clips = page.locator('#composition-builder .edit-clip')
    clips.nth(0).click(position={'x': 55, 'y': 20})
    page.evaluate('() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    editor = page.locator('#composition-builder')
    editor.get_by_role('button', name='Play video').click()
    page.wait_for_function("document.querySelector('#composition-builder video:not([hidden])')?.readyState >= 2")
    page.wait_for_timeout(500)
    editor.get_by_role('button', name='Pause video').click()
    page.wait_for_timeout(350)
    cdp = page.context.new_cdp_session(page) if device == 'mobile' else None

    def drag(locator, dx, at_top=False):
        box = locator.bounding_box()
        x = box['x'] + box['width'] / 2
        y = box['y'] + (8 if at_top else box['height'] / 2)
        if cdp:
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
        else:
            page.mouse.move(x, y)
            page.mouse.down()
        for i in range(1, 13):
            point = {'x': x + dx * i / 12, 'y': y}
            if cdp:
                cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [point]})
            else:
                page.mouse.move(point['x'], y)
            page.wait_for_timeout(24)
        if cdp:
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        else:
            page.mouse.up()
        page.wait_for_timeout(450)

    drag(page.get_by_label('Drag composition playhead'), 32, at_top=True)
    handle = page.locator('.edit-trim-overlay .edit-out')
    before = float(handle.get_attribute('aria-valuenow'))
    drag(handle, -28 if cdp else -90)
    assert float(handle.get_attribute('aria-valuenow')) < before, 'trim gesture did not commit'
    page.get_by_role('button', name='Undo edit').click()
    page.wait_for_timeout(400)
    page.get_by_role('button', name='Split', exact=True).click()
    assert clips.count() == 3, 'split did not create a clip'
    page.wait_for_timeout(450)

    page.get_by_role('button', name='Remove', exact=True).click()
    assert clips.count() == 2, 'remove did not remove a clip'
    page.wait_for_timeout(450)
    page.get_by_role('button', name='Undo edit').click()
    assert clips.count() == 3, 'undo did not restore the clip'
    page.wait_for_timeout(450)
    first, last = clips.nth(0).bounding_box(), clips.nth(2).bounding_box()
    first_label = clips.nth(0).get_attribute('aria-label')
    drag(clips.nth(0), last['x'] + last['width'] * .8 - first['x'] - first['width'] / 2)
    assert clips.nth(2).get_attribute('aria-label') == first_label, 'reorder did not move the clip'
    page.get_by_role('button', name='Undo edit').click()
    page.get_by_role('button', name='Zoom in').click()
    page.wait_for_timeout(450)
    page.get_by_role('button', name='Zoom out').click()
    if cdp:
        cdp.detach()
    page.wait_for_timeout(450)


def demonstrate_assets(page, device, folder, catalog_size, requests):
    """Exercise native scrolling and the same media element across presentation changes."""
    folder.mkdir(parents=True, exist_ok=True)
    page.get_by_label('Open workspace menu').click()
    page.locator('#mf-nav').get_by_role('button', name='Assets', exact=True).click()
    rail = page.locator('[data-rail="rail:workshop"]')
    rail.locator('.mf-tile').first.wait_for()
    page.locator('.mf-rail-scroll img:not([hidden])').first.wait_for()
    page.screenshot(path=str(folder / 'spatial.png'))
    mixed = page.locator('[data-rail="suggested:landscape"]')
    mixed.evaluate('(n) => {n.scrollIntoView({block:"center",inline:"nearest",behavior:"instant"});n.scrollLeft=0}')
    mixed.evaluate('(n) => {n.scrollTo({left:0,behavior:"instant"});n.parentElement.scrollIntoView({block:"start",behavior:"instant"})}')
    page.wait_for_function("[...document.querySelectorAll('[data-rail=\"suggested:landscape\"] img:not([hidden])')].some(i=>i.naturalWidth>0)")
    page.wait_for_timeout(300)
    page.screenshot(path=str(folder / 'mixed-artwork.png'))
    target = page.locator('[data-rail="suggested:landscape"]').get_by_role('button', name='Open Landscape study')
    target.scroll_into_view_if_needed()
    def catalog_geometry():
        return page.evaluate("""() => {
          const rect=n=>{const b=n.getBoundingClientRect();return [b.x,b.y,b.width,b.height]};
          const rail=document.querySelector('[data-rail=\"suggested:landscape\"]');
          return {tiles:[...rail.querySelectorAll('.mf-tile')].map(rect),rail:rect(rail),
            next:rect(rail.closest('.mf-asset-rail').nextElementSibling),scroll:[scrollX,scrollY,rail.scrollLeft]};
        }""")
    before=catalog_geometry()
    target.click()
    active = page.locator('.mf-tile[data-preview=true]')
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.currentTime > 0.2")
    assert catalog_geometry() == before, (before, catalog_geometry())
    page.screenshot(path=str(folder / 'inline-controls.png'))
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true]')?.dataset.controls === 'false'")
    page.screenshot(path=str(folder / 'inline-playback.png'))
    bounds = active.locator('.media-visual').bounding_box()
    page.mouse.move(bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
    active.get_by_role('button', name='Expand video').click()
    page.wait_for_function('!!document.fullscreenElement')
    assert catalog_geometry() == before, (before, catalog_geometry())
    active.get_by_role('button', name='Pause video').click()
    active.get_by_role('button', name='Seek to clip 2').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.screenshot(path=str(folder / 'fullscreen-cross-source.png'))
    active.get_by_role('button', name='Exit fullscreen').click()
    page.wait_for_function('!document.fullscreenElement')
    active.get_by_role('button', name='Close preview').click()
    assert page.locator('.mf-rail-scroll video').count() == 0
    assert catalog_geometry() == before
    page.screenshot(path=str(folder / 'collapsed.png'))
    mixed.locator('.mf-tile').first.evaluate('(n) => n.parentElement.scrollTo({left:0,behavior:"instant"})')
    page.evaluate('window.scrollTo({top:0,behavior:"instant"})')
    cdp = page.context.new_cdp_session(page)
    cdp.send('Performance.enable')
    decoders = {}
    def media_properties(event):
        for prop in event.get('properties', []):
            if prop.get('name') in ('kVideoDecoderName', 'kIsPlatformVideoDecoder'):
                decoders.setdefault(event['playerId'], {})[prop['name']] = prop.get('value')
    cdp.on('Media.playerPropertiesChanged', media_properties)
    cdp.send('Media.enable')
    samples = []

    def measure(label):
        values = page.evaluate("""() => ({
          tiles: document.querySelectorAll('#mf-content .mf-tile').length,
          videos: document.querySelectorAll('#view-media-first video').length,
          images: document.querySelectorAll('#mf-content img:not([hidden])').length,
          scrollY, rail: document.querySelector('[data-rail=\"rail:workshop\"]')?.scrollLeft ?? null,
          posterDecodedBytesEstimate: [...new Map([...document.querySelectorAll('#view-media-first img')]
            .filter(i=>i.complete&&i.naturalWidth).map(i=>[i.currentSrc,i.naturalWidth*i.naturalHeight*4])).values()].reduce((a,b)=>a+b,0),
          videoQuality: [...document.querySelectorAll('#view-media-first video')].map(v=>{
            const q=v.getVideoPlaybackQuality?.();return q?{decodedFrames:q.totalVideoFrames,droppedFrames:q.droppedVideoFrames}:null
          })
        })""")
        metrics = {m['name']: m['value'] for m in cdp.send('Performance.getMetrics')['metrics']}
        samples.append(dict(label=label, catalogSize=catalog_size[0], requests=len(requests),
                            **values, jsHeapBytes=metrics.get('JSHeapUsedSize'),
                            observedDecoders=list(decoders.values())))

    measure('spatial')
    for size in (500, 5000):
        catalog_size[0] = size
        page.get_by_label('Open workspace menu').click()
        page.locator('#mf-nav').get_by_role('button', name='Home', exact=True).click()
        page.get_by_label('Open workspace menu').click()
        page.locator('#mf-nav').get_by_role('button', name='Assets', exact=True).click()
        rail.locator('.mf-tile').first.wait_for()
        page.wait_for_timeout(400)
        measure('spatial')
    # Exercise the vertical workspace independently of the horizontal rail.
    if device == 'mobile':
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': 180, 'y': 650}]})
        for i in range(1, 11):
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': 180, 'y': 650-i*30}]})
            page.wait_for_timeout(20)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    else:
        page.mouse.move(500, 600)
        page.mouse.wheel(0, 450)
    if page.evaluate('document.documentElement.scrollHeight > innerHeight'):
        page.wait_for_function('scrollY > 0')
    measure('vertical browse')
    page.evaluate('window.scrollTo({top:0,behavior:"instant"})')
    rail.scroll_into_view_if_needed()
    box = rail.bounding_box()
    x, y = box['x'] + box['width'] * .75, box['y'] + min(65, box['height'] / 2)
    if device == 'mobile':
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
        for i in range(1, 13):
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x - i * 13, 'y': y}]})
            page.wait_for_timeout(20)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    else:
        page.mouse.move(x, y)
        page.mouse.wheel(550, 0)
    page.wait_for_function("document.querySelector('[data-rail=\"rail:workshop\"]').scrollLeft > 0")
    page.wait_for_timeout(600)
    measure('horizontal browse')
    rail.evaluate('(n) => n.scrollTo({left: 0, behavior: "instant"})')
    rail.locator('.media-visual[role=button]').first.click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.screenshot(path=str(folder / 'expanded.png'))
    bounds = page.locator('.mf-tile[data-preview=true] .media-visual').bounding_box()
    page.mouse.move(bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
    page.get_by_role('button', name='Close preview').click()
    assert rail.locator('video').count() == 0
    measure('restored playback')
    page.locator('[data-rail="suggested:landscape"]').get_by_role('button', name='Open Landscape study').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    page.get_by_role('button', name='Expand video').click()
    page.wait_for_function('!!document.fullscreenElement')
    page.get_by_role('button', name='Pause video').click()
    page.get_by_role('button', name='Seek to clip 2').click()
    page.wait_for_function("""() => document.querySelector('.mf-tile[data-preview=true] [aria-label=\"Seek to clip 2\"]')?.getAttribute('aria-current') === 'true'""")
    page.get_by_role('button', name='Play video').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.currentTime > 0.2")
    page.screenshot(path=str(folder / 'compilation.png'))
    page.get_by_role('button', name='Exit fullscreen').click()
    page.wait_for_function('!document.fullscreenElement')
    bounds = page.locator('.mf-tile[data-preview=true] .media-visual').bounding_box()
    page.mouse.move(bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
    page.get_by_role('button', name='Close preview').click()
    assert page.locator('[data-rail="suggested:landscape"] video').count() == 0
    measure('unrendered compilation seek')
    page.get_by_role('button', name='Grid browsing').click()
    page.locator('.mf-grid .mf-tile').first.wait_for()
    page.screenshot(path=str(folder / 'grid.png'))
    measure('grid')
    page.get_by_role('button', name='Recordings', exact=True).click()
    if page.get_by_role('button', name='Close playback').is_visible():
        page.get_by_role('button', name='Close playback').click()
    page.locator('#mf-content .mf-tile').first.wait_for()
    page.locator('#mf-content .mf-tile .media-visual[role=button]').first.click()
    page.get_by_role('button', name='Media actions').click()
    page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Select for composition').click()
    page.get_by_role('button', name='Next', exact=True).click()
    page.locator('#mf-content .mf-tile').first.wait_for()
    assert page.get_by_text('1 selected').is_visible()
    measure('selection across pages')
    page.locator('#mf-content').get_by_label('Search assets').fill('woodworking')
    page.locator('#mf-content').get_by_label('Search assets').press('Enter')
    page.get_by_text('Sampled evidence').first.wait_for()
    measure('indexed search')
    cdp.detach()
    (folder / 'measurements.json').write_text(json.dumps(dict(
        sourceSha256=hashlib.sha256((ROOT / 'blackbox-portable-dashboard.html').read_bytes()).hexdigest(),
        browser=page.context.browser.version, environment='local fixtures and simulated API',
        samples=samples), indent=2))


def write_offline_assets_preview(output):
    """Write a portable preview with no server, credentials or external requests."""
    sections = []
    for device in ('mobile', 'desktop'):
        recording = output / 'recordings' / f'{device}-assets.webm'
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / 'recording.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-i', str(recording), '-an',
                            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '23',
                            '-movflags', '+faststart', str(mp4)], check=True)
            video = base64.b64encode(mp4.read_bytes()).decode('ascii')
        folder = output / device / 'assets'
        images = ''.join(
            f'<figure><figcaption>{name.title()}</figcaption><img alt="{name.title()}" '
            f'src="data:image/png;base64,{base64.b64encode((folder / (name + ".png")).read_bytes()).decode("ascii")}"></figure>'
            for name in ('spatial', 'expanded', 'compilation', 'grid'))
        measurements = html.escape((folder / 'measurements.json').read_text())
        sections.append(f'<section><h2>{device.title()} Assets</h2>'
                        f'<video controls playsinline preload="metadata" aria-label="{device.title()} interaction recording">'
                        f'<source src="data:video/mp4;base64,{video}" type="video/mp4"></video>'
                        f'<details><summary>Measurements</summary><pre>{measurements}</pre></details>{images}</section>')
    (output / 'index.html').write_text(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; media-src data:; style-src \'unsafe-inline\'">'
        '<title>Assets visual review</title><style>body{background:#151918;color:#eee;font:16px system-ui;margin:24px}'
        'section{border-top:1px solid #48534d;padding:16px 0}img,video{display:block;max-width:100%;max-height:75vh;margin:12px 0}'
        'figure{margin:20px 0}pre{overflow:auto}summary{cursor:pointer}</style></head>'
        '<body><h1>Assets visual review</h1><p>Offline fixture recordings. No sign in required.</p>'
        + ''.join(sections) + '</body></html>', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--references', type=Path)
    parser.add_argument('--chromium')
    parser.add_argument('--record-interactions', action='store_true')
    parser.add_argument('--assets-only', action='store_true')
    parser.add_argument('--assets-reference', type=Path)
    args = parser.parse_args()
    photos = sorted(args.fixtures.glob('*.jpg'))[:4]
    if len(photos) != 4 or not all(p.with_suffix('.mp4').exists() for p in photos):
        parser.error('four matching local JPG and MP4 pairs are required')
    ids = [c * 64 for c in 'acde']
    assets = [dict(asset_id=id_, revision=REV, filename=p.stem.title() + '.mov',
                   source='apple_photos', media_type='video', duration=6,
                   geometry=dict(width=640, height=360, orientation='landscape'),
                   context=dict(description=p.stem.title()))
              for id_, p in zip(ids, photos)]
    posters = [base64.b64encode(p.read_bytes()).decode() for p in photos]
    videos = [p.with_suffix('.mp4').read_bytes() for p in photos]
    # A local, actual two-source fixture. Its receipt below is simulated.
    sequence = None
    if args.assets_only:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / 'concat.txt'
            manifest.write_text(''.join("file '" + str(p.with_suffix('.mp4').resolve()) + "'\n" for p in photos[:2]))
            out = Path(tmp) / 'sequence.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', str(manifest),
                            '-c', 'copy', '-movflags', '+faststart', str(out)], check=True)
            sequence = out.read_bytes()
    args.output.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.chromium, headless=True)
        for device, size in [('mobile', (390, 844)), ('desktop', (1440, 900))]:
            viewport = dict(width=size[0], height=size[1])
            options = dict(viewport=viewport, reduced_motion='reduce')
            if args.record_interactions or args.assets_only:
                options.update(record_video_dir=str(args.output / 'recordings'), record_video_size=viewport)
            context = browser.new_context(**options)
            page = context.new_page()
            initial = dict(name='Landscape study', revision_id='9' * 64, composition_id='8' * 64,
                source_stale=False, source_names={ids[0]: assets[0]['filename']},
                content=dict(timeline=[dict(source=dict(asset_id=ids[0], revision=REV),
                    selection_id='7' * 64, source_interval=dict(start=0, end=6000000, rate=1000000),
                    timeline_start=0, duration=6000000)], duration=6000000, captions=[],
                    audio='preserve', output=dict(width=1920, height=1080, container='mp4',
                    fit='contain', crop_confirmed=False)))
            saved, clips, errors = [initial], [], []
            if args.assets_only:
                initial['content']['timeline'].append(dict(source=dict(asset_id=ids[1], revision=REV),
                    selection_id='6'*64, source_interval=dict(start=0, end=6000000, rate=1000000),
                    timeline_start=6000000, duration=6000000))
                initial['content']['duration'] = 12000000
                initial['source_names'][ids[1]] = assets[1]['filename']
                for count, key in ((4, 'a'), (12, 'b')):
                    timeline = [dict(source=dict(asset_id=ids[n % 4], revision=REV),
                        source_interval=dict(start=0, end=6000000, rate=1000000),
                        timeline_start=n*6000000, duration=6000000) for n in range(count)]
                    saved.append(dict(name=f'{count} clip landscape', revision_id=key*64,
                        source_stale=False, content=dict(initial['content'], timeline=timeline,
                                                       duration=count*6000000)))
            catalog_size = [50]
            requests = []
            page.on('request', lambda r: requests.append((r.method, urlsplit(r.url).path)))
            job_id = '1' * 32
            video_path = '/api/media/renders/' + job_id + '/files/video'
            # A simulated receipt for the local fixture, never a production result.
            job = dict(job_id=job_id, revision='f' * 64, state='completed', progress=1,
                artifact_present=True, playback_url=video_path, download_url=video_path + '?download=true',
                artifact=dict(sha256=hashlib.sha256(videos[0]).hexdigest(), bytes=len(videos[0]),
                              width=640, height=360, duration_us=6000000, container='mp4'))
            asset_job_id = '2' * 32
            asset_video_path = '/api/media/renders/' + asset_job_id + '/files/video'
            asset_job = dict(job_id=asset_job_id, revision='9'*64, state='completed', artifact_present=True,
                playback_url=asset_video_path, artifact=dict(sha256=hashlib.sha256(sequence or b'').hexdigest()))
            on_error = lambda e: errors.append(str(e))
            page.on('pageerror', on_error)

            def route(r):
                path, method = urlsplit(r.request.url).path, r.request.method
                if path == '/':
                    return r.fulfill(body=(ROOT / 'blackbox-portable-dashboard.html').read_text(),
                                     content_type='text/html')
                if path.endswith('.js'):
                    return r.fulfill(body='', content_type='application/javascript')
                if path == '/api/assets':
                    if args.assets_only:
                        from urllib.parse import parse_qs
                        offset = int(parse_qs(urlsplit(r.request.url).query).get('offset', ['0'])[0])
                        rows = [dict(assets[i % 4], asset_id=ids[i] if i < 4 else f'{i:064x}',
                                     context=assets[i % 4]['context'] if i < 4 else dict(description=f'Study {i}'),
                                     filename=assets[i % 4]['filename'] if i < 4 else f'Study {i}.mov')
                                for i in range(offset, min(offset + 50, catalog_size[0]))]
                        return r.fulfill(json=dict(assets=rows, sources=[]))
                    return r.fulfill(json=dict(assets=assets, sources=[]))
                if path.endswith('/thumbnail'):
                    asset_id = path.split('/')[3]
                    i = ids.index(asset_id) if asset_id in ids else int(asset_id, 16) % 4
                    return r.fulfill(json=dict(state='ready', jpeg=posters[i], quality='full',
                                               width=1280, height=720))
                if path.endswith('/preview-frames'):
                    return r.fulfill(json=dict(frames=[]))
                if path == '/api/media/browser-previews':
                    body = r.request.post_data_json
                    asset_id = body['asset_id']
                    i = ids.index(asset_id) if asset_id in ids else int(asset_id, 16) % 4
                    session = ids[i][:48]
                    return r.fulfill(json=dict(session_id=session, asset_id=asset_id, revision=REV,
                        start=body['start'], end=body['end'], source_duration=6, state='ready',
                        network_allowed=False, policy_managed=True, original_export=False,
                        url='/api/media/browser-previews/' + session + '/video'))
                if path.endswith('/video') and '/browser-previews/' in path:
                    i = next(i for i, id_ in enumerate(ids) if id_[:48] == path.split('/')[-2])
                    return r.fulfill(body=videos[i], content_type='video/mp4',
                                     headers={'Accept-Ranges': 'bytes'})
                if path == '/api/media/clips' and method == 'POST':
                    body = r.request.post_data_json
                    clip_id = chr(ord('1') + len(clips)) * 64
                    clips.append(dict(body, clip_id=clip_id))
                    return r.fulfill(json=dict(clip_id=clip_id))
                if path == '/api/media/compositions':
                    if method == 'POST':
                        body = r.request.post_data_json
                        timeline = []
                        for clip_id in body['selection_ids']:
                            c = next(c for c in clips if c['clip_id'] == clip_id)
                            timeline.append(dict(selection_id=clip_id,
                                source=dict(asset_id=c['asset_id'], revision=REV),
                                source_interval=dict(start=int(c['start'] * 1e6),
                                                     end=int(c['end'] * 1e6), rate=1000000),
                                timeline_start=0, duration=int((c['end'] - c['start']) * 1e6)))
                        duration = sum(t['duration'] for t in timeline)
                        saved[:] = [dict(name=body['name'], revision_id='f' * 64, composition_id='e' * 64,
                            source_stale=False, source_names={a['asset_id']: a['filename'] for a in assets},
                            content=dict(timeline=timeline, duration=duration,
                            captions=[], audio='preserve', output=dict(width=1920, height=1080,
                            container='mp4', fit='contain', crop_confirmed=False)))]
                        return r.fulfill(json=saved[0])
                    return r.fulfill(json=dict(compositions=saved))
                if path == '/api/media/search' and args.assets_only:
                    from urllib.parse import parse_qs
                    term = parse_qs(urlsplit(r.request.url).query).get('query', [''])[0]
                    if 'woodworking' not in term:
                        return r.fulfill(json=dict(matches=[]))
                    matches = [dict(assets[i % 4], asset_id=ids[i] if i < 4 else f'{i:064x}',
                        provider='apple_photos', score=50-i, node_id=f'{i:064x}', signals={'lexical': {'rank': i+1}},
                        observation=dict(predicate='sampled_video_description', coverage='sampled_frames',
                                         value='Workshop footage')) for i in range(min(50, catalog_size[0]))]
                    return r.fulfill(json=dict(matches=matches))
                if path == '/api/media/interval-suggestions' and args.assets_only:
                    return r.fulfill(json=dict(suggestions=[dict(clip_id=str(n+1)*64, asset_id=ids[n],
                        revision=REV, start=1, end=3, name='Landscape interval', stale=False,
                        review_topic='Landscape') for n in range(2)]))
                if path == '/api/media/card-context' and args.assets_only:
                    return r.fulfill(json=dict(assets=assets))
                if args.assets_only and path == '/api/media/compositions/' + '9'*64 + '/renders':
                    return r.fulfill(json=dict(revision='9'*64, jobs=[asset_job]))
                if args.assets_only and path == '/api/media/renders/' + asset_job_id:
                    return r.fulfill(json=asset_job)
                if args.assets_only and path == asset_video_path:
                    return r.fulfill(body=sequence, content_type='video/mp4', headers={'Accept-Ranges':'bytes'})
                if path.endswith('/renders'):
                    return r.fulfill(json=dict(revision='f' * 64, jobs=[job], executor_available=True))
                if path == '/api/media/renders/' + job_id:
                    return r.fulfill(json=job)
                if path == video_path:
                    return r.fulfill(body=videos[0], content_type='video/mp4')
                return r.fulfill(json={})

            page.route('**/*', route)
            page.goto('https://companion.test/')
            page.get_by_role('button', name='Open media library').click()
            page.locator('[data-view="media-first"]').click()

            if args.assets_only:
                folder = args.output / device / 'assets'
                demonstrate_assets(page, device, folder, catalog_size, requests)
                if args.assets_reference:
                    comparison(args.assets_reference, folder / 'spatial.png', folder / 'comparison.png',
                               'Owner reference')
                video = page.video
                context.close()
                if video:
                    Path(video.path()).rename(args.output / 'recordings' / f'{device}-assets.webm')
                continue

            def capture(index):
                folder = args.output / device / f'{index + 1:02}-{NAMES[index]}'
                folder.mkdir(parents=True, exist_ok=True)
                page.evaluate('document.activeElement?.blur(); window.scrollTo(0, 0)')
                page.evaluate('document.fonts.ready')
                page.wait_for_timeout(500)
                page.screenshot(path=str(folder / 'viewport.png'), animations='disabled')
                page.screenshot(path=str(folder / 'full-page.png'), full_page=True, animations='disabled')
                if args.references and (ref := args.references / f'{index + 1:02}.png').exists():
                    # Keep the supplied reference intact; scale only the comparison copy.
                    import shutil
                    shutil.copy2(ref, folder / 'reference.png')
                    comparison(ref, folder / 'viewport.png', folder / 'comparison.png', 'Owner reference')
                    concept = args.references / f'{index + 1:02}-{device}.png'
                    if concept.exists():
                        shutil.copy2(concept, folder / 'concept-reference.png')
                        comparison(concept, folder / 'viewport.png', folder / 'concept-comparison.png',
                                   'Owner responsive concept')
                targets = ['.mf-action-primary', '.mf-pick-bar .mf-primary', '.mf-review .mf-transport',
                           '.edit-save', '.mf-destination']
                page.locator(targets[index]).first.scroll_into_view_if_needed()
                page.screenshot(path=str(folder / 'actions.png'), animations='disabled')
                page.evaluate('window.scrollTo(0, 0)')

            capture(0)
            page.get_by_role('button', name='Create a production').click()
            page.locator('.mf-grid img:not([hidden])').first.wait_for()
            page.locator('.mf-tile .media-visual[role=button]').nth(1).click()
            page.get_by_role('button', name='Media actions').click()
            page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Select for composition').click()
            page.mouse.move(0, 0)
            capture(1)
            page.locator('.mf-tile .media-visual[role=button]').first.click()
            page.get_by_role('button', name='Media actions').click()
            page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Review interval').click()
            page.get_by_role('button', name='Play video').click()
            page.locator('.mf-review video:not([hidden])').wait_for()
            page.wait_for_function("document.querySelector('.mf-review video').readyState >= 2")
            if args.record_interactions:
                page.get_by_role('button', name='Expand video').click()
                page.wait_for_timeout(600)
                page.get_by_role('button', name='Exit fullscreen').click()
                page.wait_for_timeout(400)
            page.get_by_role('button', name='Pause video').click()
            capture(2)
            page.get_by_role('button', name='Add to project').click()
            page.locator('.edit-commit').click()
            page.get_by_role('button', name='Add source').click()
            page.locator('.edit-media-drawer').get_by_role('button', name=assets[1]['filename'], exact=True).click()
            page.locator('.edit-commit').click()
            page.get_by_role('textbox', name='Production name').fill('Local visual study')
            capture(3)
            if args.record_interactions:
                demonstrate_timeline(page, device)
            page.get_by_role('button', name='Save composition').click()
            page.get_by_role('button', name='Prepare delivery').click()
            page.locator('.mf-delivery-preview video:not([hidden])').wait_for()
            page.wait_for_function("document.querySelector('.mf-delivery-preview video').readyState >= 2")
            page.locator('.mf-delivery-preview video').evaluate("(v) => v.play()")
            page.wait_for_function("document.querySelector('.mf-delivery-preview video').currentTime > 0.2")
            page.locator('.mf-delivery-preview video').evaluate("(v) => v.pause()")
            capture(4)
            if errors:
                raise RuntimeError(errors)
            video = page.video
            context.close()
            if video:
                Path(video.path()).rename(args.output / 'recordings' / f'{device}-interactions.webm')
        browser.close()
    if args.assets_only:
        write_offline_assets_preview(args.output)
        return
    sections = []
    if args.assets_only:
        for device in ('mobile', 'desktop'):
            folder = f'{device}/assets'
            sections.append(f'<section><h2>{device.title()} Assets</h2>'
                f'<p><a href="recordings/{device}-assets.webm">Interaction recording</a> · '
                f'<a href="{folder}/measurements.json">Measurements</a></p>'
                + ''.join(f'<p>{name.title()}</p><img src="{folder}/{name}.png">'
                          for name in ('spatial', 'expanded', 'compilation', 'grid')) + '</section>')
    for device in ('mobile', 'desktop'):
        for i, name in enumerate(NAMES, 1):
            folder = f'{device}/{i:02}-{name}'
            links = ' · '.join(f'<a href="{folder}/{file}">{label}</a>'
                               for file, label in [('viewport.png', 'Viewport'),
                                                   ('full-page.png', 'Full page'),
                                                   ('actions.png', 'Actions')])
            comparisons = ''.join(f'<a href="{folder}/{file}"><img src="{folder}/{file}"></a>'
                                  for file in ('comparison.png', 'concept-comparison.png')
                                  if (args.output / folder / file).exists())
            sections.append(f'<section><h2>{device.title()} · {name.title()}</h2>'
                            f'<p>{links}</p>{comparisons}</section>')
    (args.output / 'index.html').write_text(
        '<!doctype html><meta charset="utf-8"><title>Media workspace visual review</title>'
        '<style>body{background:#151918;color:#eee;font:16px system-ui;margin:24px}'
        'a{color:#bcd6c9}section{border-top:1px solid #48534d;padding:12px 0}'
        'img{display:block;max-width:100%;max-height:700px;margin:12px 0}</style>'
        '<h1>Local visual review</h1><p>Fixture media and simulated API responses.</p>'
        + ''.join(f'<p><a href="recordings/{device}-interactions.webm">{device.title()} interaction recording</a></p>'
                  for device in ('mobile', 'desktop')
                  if (args.output / 'recordings' / f'{device}-interactions.webm').exists())
        + ''.join(sections), encoding='utf-8')


if __name__ == '__main__':
    main()
