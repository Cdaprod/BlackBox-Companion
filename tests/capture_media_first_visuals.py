"""Capture the media workspace against local, explicitly supplied visual fixtures.

Run with --fixtures DIR --output DIR [--references DIR]. Fixtures are four
matching .jpg/.mp4 pairs. References, when supplied, are 01.png through 05.png.
No network or Photos access is used; output is for local review.
"""
import argparse
import base64
import hashlib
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--references', type=Path)
    parser.add_argument('--chromium')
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
    args.output.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.chromium, headless=True)
        page = browser.new_page(reduced_motion='reduce')
        for device, size in [('mobile', (390, 844)), ('desktop', (1440, 900))]:
            page.set_viewport_size(dict(width=size[0], height=size[1]))
            initial = dict(name='Landscape study', revision_id='9' * 64, composition_id='8' * 64,
                source_stale=False, source_names={ids[0]: assets[0]['filename']},
                content=dict(timeline=[dict(source=dict(asset_id=ids[0], revision=REV),
                    selection_id='7' * 64, source_interval=dict(start=0, end=6000000, rate=1000000),
                    timeline_start=0, duration=6000000)], duration=6000000, captions=[],
                    audio='preserve', output=dict(width=1920, height=1080, container='mp4',
                    fit='contain', crop_confirmed=False)))
            saved, clips, errors = [initial], [], []
            job_id = '1' * 32
            video_path = '/api/media/renders/' + job_id + '/files/video'
            # A simulated receipt for the local fixture, never a production result.
            job = dict(job_id=job_id, revision='f' * 64, state='completed', progress=1,
                artifact_present=True, playback_url=video_path, download_url=video_path + '?download=true',
                artifact=dict(sha256=hashlib.sha256(videos[0]).hexdigest(), bytes=len(videos[0]),
                              width=640, height=360, duration_us=6000000, container='mp4'))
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
                    return r.fulfill(json=dict(assets=assets, sources=[]))
                if path.endswith('/thumbnail'):
                    i = ids.index(path.split('/')[3])
                    return r.fulfill(json=dict(state='ready', jpeg=posters[i], quality='full',
                                               width=1280, height=720))
                if path.endswith('/preview-frames'):
                    return r.fulfill(json=dict(frames=[]))
                if path == '/api/media/browser-previews':
                    body = r.request.post_data_json
                    i = ids.index(body['asset_id'])
                    session = ids[i][:48]
                    return r.fulfill(json=dict(session_id=session, asset_id=ids[i], revision=REV,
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
                targets = ['.mf-action-primary', '.mf-tile-select', '.mf-transport',
                           '.edit-save', '.mf-destination']
                page.locator(targets[index]).first.scroll_into_view_if_needed()
                page.screenshot(path=str(folder / 'actions.png'), animations='disabled')
                page.evaluate('window.scrollTo(0, 0)')

            capture(0)
            page.get_by_role('button', name='Create a production').click()
            page.locator('.mf-grid img:not([hidden])').first.wait_for()
            page.locator('.mf-tile-select').nth(0).click()
            page.locator('.mf-tile-select').nth(1).click()
            capture(1)
            page.get_by_role('button', name=photos[0].stem.title(), exact=True).click()
            page.get_by_role('button', name='Play selected interval').click()
            page.locator('.mf-review video:not([hidden])').wait_for()
            page.wait_for_function("document.querySelector('.mf-review video').readyState >= 2")
            page.get_by_role('button', name='Pause playback').click()
            capture(2)
            page.get_by_role('button', name='Add to project').click()
            page.locator('.edit-commit').click()
            page.get_by_role('button', name='Discover more footage').click()
            page.get_by_role('button', name=photos[1].stem.title(), exact=True).click()
            page.get_by_role('button', name='Add to project').click()
            page.locator('.edit-commit').click()
            page.get_by_role('textbox', name='Production name').fill('Local visual study')
            capture(3)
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
            page.unroute('**/*')
            page.remove_listener('pageerror', on_error)
        browser.close()
    sections = []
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
        + ''.join(sections), encoding='utf-8')


if __name__ == '__main__':
    main()
