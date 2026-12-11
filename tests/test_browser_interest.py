"""Browsing/rendering is passive; explicit card interactions produce bounded hints."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
ROOT=Path(__file__).resolve().parents[1]

def test_web_card_interest_is_explicit_and_deduplicated():
    calls=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page()
        def route(r):
            if r.request.url.endswith('/api/media/interest'):
                calls.append(r.request.post_data_json);return r.fulfill(json={'priority_recorded':True})
            if '/auth/operator/check' in r.request.url:return r.fulfill(status=401,json={'detail':'Sign in'})
            if '/api/media/library/grid.js' in r.request.url:return r.fulfill(body=(ROOT/'bridge/library_grid.js').read_text(),content_type='application/javascript')
            return r.fulfill(body=Path(os.getenv('INTEREST_DASHBOARD',str(ROOT/'blackbox-portable-dashboard.html'))).read_text(),content_type='text/html')
        page.route('https://companion.test/**',route)
        page.goto('https://companion.test/')
        page.evaluate('''() => {
          const asset={asset_id:'a'.repeat(64),revision:'r1',source:'apple_photos',media_type:'video',filename:'fixture.mov',duration:10,context:{}};
          const card=window.CompanionLibraryHost.mediaAssetCard(asset);card.id='interest-fixture';document.body.append(card);
        }''')
        assert not calls
        # Dispatch events to the actual existing card, without source acquisition.
        page.evaluate("document.getElementById('interest-fixture').click()")
        page.wait_for_function("true")
        page.evaluate("document.getElementById('interest-fixture').click()")
        page.evaluate("document.getElementById('interest-fixture').dispatchEvent(new Event('play'))")
        page.wait_for_timeout(200)
        assert [c['action'] for c in calls]==['select','play']
        assert all(c['revision']=='r1' for c in calls)
        browser.close()
