"""Protected browser snapshots. Baselines are never rewritten by a normal test run.

VIS_BASELINE_CAPTURE=1 is reserved for an explicitly authorized baseline change.
Uses the same offline, synthetic media and authenticated route fixtures as browser tests.
"""
import json
import os
from pathlib import Path
import pytest

from PIL import Image, ImageChops
from io import BytesIO
from playwright.sync_api import expect
from test_media_first_browser import surface, media, navigate, ASSET, REV

BASE = Path(__file__).resolve().parent / 'visual-baselines' / 'vis-01'
CAPTURE = os.environ.get('VIS_BASELINE_CAPTURE', '')


def snapshot(page, device, name):
    path = (BASE.parent / 'vis-02' if name == 'assets' else BASE) / device / (name + '.png')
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
    if output := os.environ.get('VIS_CAPTURE_OUTPUT'):
        capture = Path(output) / device / (name + '.png')
        capture.parent.mkdir(parents=True, exist_ok=True)
        capture.write_bytes(data)
    if CAPTURE == '1' or CAPTURE == name:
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
        page.locator('#view-media-first .mf-menu summary').click()
        page.locator('#view-media-first [data-view="portfolio"]').click()
        expect(page.locator('#view-portfolio')).to_be_visible()
        snapshot(page, device, 'portfolio')
        page.locator('[data-view="media-first"]').click()
        page.get_by_role('button', name='Create a production').click()
        expect(page.get_by_role('heading', name='Discover footage')).to_be_visible()
        snapshot(page, device, 'discovery')
        page.get_by_role('button', name='Open Workshop footage').click()
        page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
        snapshot(page, device, 'inline-preview')
        page.get_by_role('button', name='Media actions').click()
        page.locator('.mf-preview-menu:popover-open').get_by_role('button', name='Review interval').click()
        snapshot(page, device, 'review')
        page.get_by_role('button', name='Add to project').click()
        expect(page.locator('#view-media-first #composition-builder')).to_be_visible()
        snapshot(page, device, 'composition')
        navigate(page, 'Deliver')
        snapshot(page, device, 'delivery')
        navigate(page, 'Home')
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
            scroll:[scrollX,scrollY,r.scrollLeft]};
        }""")

    original = geometry()
    tile.get_by_role('button', name='Open Workshop footage').click()
    page.wait_for_function("document.querySelector('.mf-tile[data-preview=true] video')?.readyState >= 2")
    tile.locator('video').evaluate('(v) => {window.visVideo=v;v.pause();v.currentTime=.5}')
    assert geometry() == original
    review_pause()
    page.get_by_role('button', name='Expand video').click()
    expect(page.locator('.mf-spatial-player:popover-open')).to_have_count(1)
    # Sample while the shared element is moving, then after each state change.
    samples = page.evaluate("""async () => {
      const r=document.querySelector('[data-rail="rail:workshop"]'), out=[];
      for(let i=0;i<5;i++){await new Promise(requestAnimationFrame);
        const b=r.getBoundingClientRect();out.push([b.x,b.y,b.width,b.height,scrollX,scrollY,r.scrollLeft])}
      return out
    }""")
    assert all(s == [*original['rail'], *original['scroll']] for s in samples)
    assert geometry() == original
    review_pause()
    page.get_by_role('button', name='Minimize player').click()
    expect(page.locator('.mf-spatial-player.mf-docked:popover-open')).to_have_count(1)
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
