from pathlib import Path
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
DASH = ROOT / 'blackbox-portable-dashboard.html'
VIDEO = ROOT / 'tests/sample.mp4'

def make_sample():
    if not VIDEO.exists():
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc=size=320x180:rate=25','-t','6','-c:v','mpeg4','-q:v','7',str(VIDEO)],check=True)

def test_local_html_dashboard():
    make_sample()
    http = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(ROOT)))
    threading.Thread(target=http.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{http.server_address[1]}/blackbox-portable-dashboard.html'
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=['--no-sandbox','--disable-web-security'])
        page = browser.new_page(viewport={'width':1440,'height':900}, accept_downloads=True)
        failures=[]
        page.on('pageerror',lambda error:failures.append(str(error)))
        page.set_content(DASH.read_text(),wait_until="load")
        assert page.title().startswith('BlackBox Companion')
        assert page.locator('#stat-clips').inner_text()=='0'
        page.screenshot(path=str(ROOT/'dashboard-preview-desktop.png'),full_page=True)
        page.locator('#files-input').set_input_files(str(VIDEO))
        page.wait_for_timeout(2200)
        assert page.locator('#stat-clips').inner_text()=='1'
        assert page.locator('.clip').count()==1
        page.get_by_role('button',name='Edit',exact=True).click()
        page.locator('#edit-title').fill('Colorful animated test pattern')
        page.locator('#edit-description').fill('Colorful television test patterns move across the display')
        page.locator('#edit-keywords').fill('abstract;test;pattern;color;screen;texture;motion;technology')
        page.locator('#edit-reviewed').check()
        page.locator('#save-editor').click()
        assert page.locator('#stat-meta').inner_text()=='1'
        page.locator('[data-view="settings"]').click()
        assert page.locator('#view-settings').is_visible()
        page.locator('#template-input').set_input_files({'name':'official-template.csv','mimeType':'text/csv','buffer':b'FILENAME,DESCRIPTION,KEY WORDS,BATCHNAME,EDITORIAL,EDITORIAL CAPTION\n'})
        expect(page.locator('#schema-state')).to_contain_text('FILENAME')
        page.locator('[data-view="workspace"]').click()
        with page.expect_download() as download_info:
            page.locator('#export-csv').click()
        download=download_info.value
        data=Path(download.path()).read_text(encoding='utf-8-sig')
        assert 'Colorful television test patterns' in data
        assert 'sample.mp4' in data
        with page.expect_download() as download_info:
            page.locator('#export-workspace').click()
        assert download_info.value.suggested_filename.endswith('.json')
        page.screenshot(path=str(ROOT/'dashboard-preview-with-clip.png'),full_page=True)
        mobile=browser.new_page(viewport={'width':390,'height':844},device_scale_factor=2,accept_downloads=True)
        mobile.set_content(DASH.read_text(),wait_until="load")
        mobile.screenshot(path=str(ROOT/'dashboard-preview-mobile.png'),full_page=True)
        assert not failures,failures
        browser.close()
    http.shutdown()


def test_inventory_view_and_capture_pagination():
    import sys
    sys.path.insert(0, str(ROOT / 'bridge'))
    from capture_inventory import capture
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width':390,'height':844})
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.set_content(DASH.read_text())
        page.locator('[data-view="account"]').click()
        assert page.locator('#inventory-search').is_visible()
        page.screenshot(path=str(ROOT/'dashboard-preview-mobile.png'), full_page=True)
        page.locator('[data-view="settings"]').click()
        page.locator('#bridge-url').fill('http://localhost:8795')
        page.locator('#bridge-token').fill('x'*32)
        page.locator('[data-view="account"]').click()
        def respond(route):
            route.fulfill(json={'total':1,'videos':[{'id':'1','filename':'<img src=x onerror=alert(1)>',
                'description':'Trees','keywords':['nature'],'status':'submitted','observed_at':'2026-11-30'}],
                'sync_history':[{'observed_at':'2026-11-30'}]}, headers={'Access-Control-Allow-Origin':'*'})
        page.route('http://localhost:8795/api/inventory?*', respond)
        page.locator('#inventory-search').click()
        page.wait_for_function("document.querySelector('#inventory-status').textContent.includes('of 1')")
        assert page.locator('#inventory-results img').count() == 0
        assert page.locator('#inventory-next').is_disabled()
        assert not errors
        # Exercise the capture algorithm over six synthetic DOM pages, without a portal session.
        page.set_content('''<table><tbody></tbody></table><button id="next">Next</button><script>
        let n=0;function render(){document.querySelector('tbody').innerHTML=Array.from({length:Math.min(10,59-n*10)},(_,i)=>`<tr data-id="${n*10+i}"><td>clip-${n*10+i}.mov</td></tr>`).join('')};
        document.querySelector('#next').onclick=()=>{n++;render()};render();</script>''')
        s = capture(page, {'rows':'tbody tr','id_attribute':'data-id','fields':{'filename':'td'},
                           'next':'#next','collection':'submitted','expected_total':59})
        assert len(s.videos) == 59
        assert s.videos[-1].id == '58'
        browser.close()
