"""Browser regression for presentation, consent and revision cleanup. No Photos access."""
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
ASSETS = [dict(asset_id=c * 64, revision='r1', filename=f'{c}.mov',
               source='apple_photos', media_type='video', duration=10,
               geometry=dict(width=90 if c == 'b' else 160, height=160 if c == 'b' else 90),
               context=dict(description=f'Source {c}')) for c in 'abc']


@pytest.mark.parametrize('nested', [False, True])
def test_scene_consent_selection_and_cleanup(tmp_path, nested):
    videos = {}
    for asset, size in zip(ASSETS, ('160x90', '90x160', '160x90')):
        path = tmp_path / (asset['asset_id'][0] + '.mp4')
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        f'testsrc2=s={size}:r=15:d=10', '-c:v', 'libx264',
                        '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(path)], check=True)
        videos[asset['asset_id']] = path.read_bytes()
    sessions, approvals, releases = {}, [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.set_default_timeout(6000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))

        def route(r):
            path, method = urlsplit(r.request.url).path, r.request.method
            if path == '/':
                return r.fulfill(content_type='text/html', body=(ROOT / 'blackbox-portable-dashboard.html').read_text())
            if path.endswith('.js'):
                return r.fulfill(content_type='application/javascript', body='')
            if path == '/api/media/relationships':
                return r.fulfill(json={'relationships': [dict(relationship_id='fixture',
                    shared_concepts=['tools'], assets=ASSETS,
                    sources=[dict(selection_id=str(i)) for i in range(3)])]})
            if path == '/api/media/browser-previews' and method == 'POST':
                data = r.request.post_data_json
                key = format(len(sessions) + 1, '048x')
                session = dict(**data, session_id=key, state='network_required',
                               network_allowed=False, original_export=False,
                               source_duration=10, policy_managed=True)
                sessions[key] = session
                return r.fulfill(json=session)
            if path.startswith('/api/media/browser-previews/'):
                parts = path.split('/')
                key = parts[4]
                if method == 'DELETE':
                    releases.append(key)
                    return r.fulfill(json={'closed': True})
                if path.endswith('/allow-network'):
                    approvals.append(key)
                    session = sessions[key]
                    session.update(state='ready', network_allowed=True,
                                   url=f'/api/media/browser-previews/{key}/video')
                    return r.fulfill(json=session)
                if path.endswith('/video'):
                    return r.fulfill(body=videos[sessions[key]['asset_id']], content_type='video/mp4')
            return r.fulfill(json={'state': 'pending', 'frames': [], 'suggestions': [],
                'relationships': [], 'narratives': [], 'discoveries': [], 'opportunities': [], 'compositions': []})

        page.route('**/*', route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        strip = page.locator('#assets-related .scene-strip').first
        strip.wait_for(state='attached')
        page.wait_for_load_state('networkidle')
        if nested:
            strip.evaluate('''el => {
              for(const card of [...el.children]){
                const panel=document.createElement('div');
                panel.className='scene-panel';card.before(panel);panel.append(card);
                card.classList.remove('scene-panel');
                if(card.dataset.spatialState){panel.dataset.spatialState=card.dataset.spatialState;
                  delete card.dataset.spatialState}
                if(card.hasAttribute('aria-current')){panel.setAttribute('aria-current','true');card.removeAttribute('aria-current')}
              }
              el.id='nested-fixture';
            }''')
            strip = page.locator('#nested-fixture')
        cards = strip.locator('.immersive-card')
        expect(cards).to_have_count(3)
        for i in range(3):
            card = cards.nth(i)
            # Focus via the existing scene chooser, including wrapped panels.
            strip.locator('xpath=..').locator('.scene-choice').nth(i).click()
            expect(card.locator('[aria-label^="Play original video"]')).to_be_visible()
            card.get_by_role('button', name=f'Play original video: {ASSETS[i]["filename"]}').click()
            prompt = card.get_by_role('group', name='iCloud preview approval')
            expect(prompt).to_be_visible()
            prompt.get_by_role('button', name='Not now').click()
            expect(prompt).to_have_count(0)
            assert card.evaluate("el => el.closest('.scene-panel').getAttribute('aria-current')") == 'true'
        for i in (1, 2):
            strip.locator('xpath=..').locator('.scene-choice').nth(i).click()
            card = cards.nth(i)
            card.get_by_role('button', name=f'Play original video: {ASSETS[i]["filename"]}').click()
            card.get_by_role('button', name='Allow once').click()
            video = card.locator('video:not([hidden])')
            expect(video).to_be_visible()
            page.wait_for_function('el => el.readyState >= 2', arg=video.element_handle())
            assert video.evaluate("el => getComputedStyle(el).objectFit") == 'contain'
            video.evaluate('el => el.pause()')
            expect(card).to_have_attribute('data-playback-state', 'paused')
            assert card.evaluate("el => el.closest('.scene-panel').getAttribute('aria-current')") == 'true'
            card.evaluate('el => el.stopImmersive()')
            assert card.evaluate("el => el.closest('.scene-panel').getAttribute('aria-current')") == 'true'
        assert len(approvals) == 2
        assert len(releases) >= 5
        if not nested:
            strip.locator('xpath=..').locator('.scene-choice').nth(1).click()
            playing=cards.nth(1)
            playing.get_by_role('button', name='Play original video: b.mov').click()
            playing.get_by_role('button', name='Allow once').click()
            video=playing.locator('video:not([hidden])')
            page.wait_for_function('el => el.readyState >= 2', arg=video.element_handle())
            strip.locator('xpath=..').locator('.scene-choice').nth(2).click()
            expect(video).to_have_count(0)
            assert cards.nth(2).get_attribute('aria-current') == 'true'
            # Consent must remain visible outside spatial presentation as well.
            for mode in ('browse', 'interval', 'narrative', 'editorial'):
                page.evaluate('''([asset,mode]) => {
                  const card=window.CompanionLibraryHost.mediaAssetCard(asset,null,mode);
                  card.id='consent-fixture';document.querySelector('#view-assets').append(card);
                }''', [ASSETS[0], mode])
                fixture=page.locator('#consent-fixture')
                fixture.get_by_role('button', name='Play original video: a.mov').click()
                prompt=fixture.get_by_role('group', name='iCloud preview approval')
                expect(prompt).to_be_visible()
                prompt.get_by_role('button', name='Not now').click()
                expect(prompt).to_have_count(0)
                fixture.evaluate('el => {el.clearImmersive();el.remove()}')
        # Revision invalidation must remove actual cached images and reject late frames.
        card = cards.nth(1)
        assert card.evaluate('''el => {
          const jpeg=document.createElement('canvas').toDataURL('image/jpeg').split(',')[1];
          el.setPreviewFrames(Array.from({length:10},(_,i)=>({seconds:i,jpeg})));
          return el.querySelectorAll('.shared-filmstrip img').length;
        }''') == 6
        card.evaluate('(el, asset) => el.updateContext({...asset, revision:"r2"})', ASSETS[1])
        expect(card.locator('.shared-filmstrip img')).to_have_count(0)
        assert card.evaluate("el => el.setPreviewFrames([{seconds:1,jpeg:'AAAA'}])") == 0
        assert not errors, errors
        browser.close()


def test_browse_and_interval_do_not_build_hidden_sample_images():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.set_default_timeout(6000)
        def route(r):
            path = urlsplit(r.request.url).path
            if path == '/':
                return r.fulfill(content_type='text/html', body=(ROOT / 'blackbox-portable-dashboard.html').read_text())
            if path.endswith('.js'):
                return r.fulfill(content_type='application/javascript', body='')
            return r.fulfill(json={'state': 'pending', 'frames': [], 'suggestions': [],
                'relationships': [], 'narratives': [], 'discoveries': [], 'opportunities': [], 'compositions': []})
        page.route('**/*', route)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').click()
        result = page.evaluate('''asset => {
          const card=window.CompanionLibraryHost.mediaAssetCard(asset), jpeg=document.createElement('canvas').toDataURL('image/jpeg').split(',')[1];
          document.querySelector('#asset-intervals').append(card);
          card.setPreviewFrames(Array.from({length:10},(_,i)=>({seconds:i,jpeg})));
          const before=card.querySelectorAll('.shared-filmstrip img').length;
          card.querySelector('.card-details-toggle').click();
          const expanded=card.querySelectorAll('.shared-filmstrip img').length;
          const interval=window.CompanionLibraryHost.mediaAssetCard(asset,null,'interval');
          interval.setPreviewFrames(Array.from({length:10},(_,i)=>({seconds:i,jpeg})));
          return [before,expanded,interval.querySelectorAll('.shared-filmstrip img').length];
        }''', ASSETS[0])
        assert result == [0, 6, 0]
        browser.close()
