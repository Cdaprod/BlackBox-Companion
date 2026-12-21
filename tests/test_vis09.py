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
    page.on('request', lambda r: writes.append(r.url) if r.method != 'GET' else None)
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
        assert page.evaluate("""() => {
          const v=document.querySelector('.mf-spatial-player video');
          return v===window.originalVideo && v.currentSrc===window.originalSrc;
        }""")
    assert page.locator('#view-media-first #composition-builder').count() == 0
    page.locator('#view-media-first .mf-menu summary').click()
    page.locator('#view-media-first [data-view="portfolio"]').click()
    expect(page.locator('#view-portfolio')).to_be_visible()
    expect(page.locator('.mf-spatial-player.mf-docked:popover-open')).to_have_count(1)
    assert page.evaluate("document.querySelector('.mf-spatial-player video') === window.originalVideo")
    page.locator('[data-view="media-first"]').click()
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


def demo_frame(page, device, name):
    if not (root := os.getenv('VIS09_DEMO_DIR')):
        return
    folder = Path(root) / device / name
    folder.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(folder / f'{len(list(folder.glob("*.png"))):03}.png'),
                    animations='allow', caret='hide')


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
    tile.locator('.media-visual').click()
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
