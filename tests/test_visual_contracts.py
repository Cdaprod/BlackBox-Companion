"""Protected browser snapshots. Baselines are never rewritten by a normal test run.

VIS_BASELINE_CAPTURE=1 is reserved for an explicitly authorized baseline change.
Uses the same offline, synthetic media and authenticated route fixtures as browser tests.
"""
import json
import os
from pathlib import Path

from PIL import Image, ImageChops
from io import BytesIO
from playwright.sync_api import expect
from test_media_first_browser import surface, media, navigate, ASSET, REV

BASE = Path(__file__).resolve().parent / 'visual-baselines' / 'vis-01'
CAPTURE = os.environ.get('VIS_BASELINE_CAPTURE') == '1'


def snapshot(page, device, name):
    path = BASE / device / (name + '.png')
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
    if CAPTURE:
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
