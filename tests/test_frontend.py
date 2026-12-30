import os
from pathlib import Path
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
DASH = ROOT / 'blackbox-portable-dashboard.html'

def make_sample(video):
    if not video.exists():
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc=size=320x180:rate=25','-t','6','-c:v','mpeg4','-q:v','7',str(video)],check=True)

def test_local_html_dashboard(tmp_path):
    video=tmp_path/'sample.mp4'
    make_sample(video)
    http = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(ROOT)))
    threading.Thread(target=http.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{http.server_address[1]}/blackbox-portable-dashboard.html'
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True, args=['--no-sandbox','--disable-web-security'])
        page = browser.new_page(viewport={'width':1440,'height':900}, accept_downloads=True)
        failures=[]
        page.on('pageerror',lambda error:failures.append(str(error)))
        page.set_content(DASH.read_text(),wait_until="load")
        assert page.title().startswith('BlackBox Companion')
        assert page.locator('#stat-clips').inner_text()=='0'
        page.screenshot(path=str(tmp_path/'dashboard-preview-desktop.png'),full_page=True)
        page.locator('#files-input').set_input_files(str(video))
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
        # Offline mode keeps the workspace menu hidden; exercise its existing
        # navigation handlers while retaining the local settings and export checks.
        page.locator('[data-view="settings"]').last.evaluate('(button)=>button.click()')
        assert page.locator('#view-settings').is_visible()
        page.locator('#template-input').set_input_files({'name':'official-template.csv','mimeType':'text/csv','buffer':b'FILENAME,DESCRIPTION,KEY WORDS,BATCHNAME,EDITORIAL,EDITORIAL CAPTION\n'})
        expect(page.locator('#schema-state')).to_contain_text('FILENAME')
        page.locator('[data-view="workspace"]').last.evaluate('(button)=>button.click()')
        with page.expect_download() as download_info:
            page.locator('#export-csv').click()
        download=download_info.value
        data=Path(download.path()).read_text(encoding='utf-8-sig')
        assert 'Colorful television test patterns' in data
        assert 'sample.mp4' in data
        with page.expect_download() as download_info:
            page.locator('#export-workspace').click()
        assert download_info.value.suggested_filename.endswith('.json')
        page.screenshot(path=str(tmp_path/'dashboard-preview-with-clip.png'),full_page=True)
        mobile=browser.new_page(viewport={'width':390,'height':844},device_scale_factor=2,accept_downloads=True)
        mobile.set_content(DASH.read_text(),wait_until="load")
        mobile.screenshot(path=str(tmp_path/'dashboard-preview-mobile.png'),full_page=True)
        assert not failures,failures
        browser.close()
    http.shutdown()


def test_inventory_view_and_capture_pagination():
    import sys
    sys.path.insert(0, str(ROOT / 'bridge'))
    from capture_inventory import capture
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        page = browser.new_page(viewport={'width':390,'height':844})
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        def respond(route):
            path=route.request.url
            if path.endswith('/auth/operator/check'): return route.fulfill(json={'authenticated':True})
            if path.endswith('/auth/status'): return route.fulfill(json={'state':'authenticated','last_success':'2026-11-30T00:00:00Z','enabled':True,'message':'Connected'})
            if '/api/inventory?' in path: return route.fulfill(json={'total':1,'videos':[{'id':'1','filename':'<img src=x onerror=alert(1)>','description':'Trees','keywords':['nature'],'status':'submitted','observed_at':'2026-11-30'}],'sync_history':[{'observed_at':'2026-11-30'}]})
            if path.endswith('/api/earnings'): return route.fulfill(json={'available':False})
            if route.request.url.endswith('/api/media/library/grid.js'): return route.fulfill(body=(ROOT/'bridge/library_grid.js').read_text(),content_type='application/javascript')
            return route.fulfill(body=DASH.read_text(),content_type='text/html')
        page.route('https://companion.test/**', respond)
        page.goto('https://companion.test/')
        page.locator('[data-primary=portfolio]').click()
        expect(page.locator('#view-portfolio')).to_be_visible()
        expect(page.locator('#inventory-status')).to_contain_text('1 submitted')
        assert page.locator('#inventory-results img').count()==0
        assert page.locator('#inventory-next').is_disabled()
        for width in (320,390,430):
            page.set_viewport_size({'width':width,'height':844})
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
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


def test_onboarding_connection_states_on_mobile():
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page(viewport={'width':320,'height':844})
        state={'state':'disconnected','last_success':None,'enabled':True,'message':'Not connected'}
        def respond(route):
            url=route.request.url
            if '/auth/operator/check' in url:return route.fulfill(json={'authenticated':True})
            if '/auth/status' in url:return route.fulfill(json=state)
            if '/api/inventory?' in url:return route.fulfill(json={'total':0,'videos':[],'sync_history':[]})
            if '/api/earnings' in url:return route.fulfill(json={'available':False})
            if route.request.url.endswith('/api/media/library/grid.js'): return route.fulfill(body=(ROOT/'bridge/library_grid.js').read_text(),content_type='application/javascript')
            return route.fulfill(body=DASH.read_text(),content_type='text/html')
        page.route('https://companion.test/**',respond)
        for remote,success,visible in [('disconnected',None,'connect'),('authenticated',None,'sync'),
                ('synchronizing',None,'sync'),('expired',None,'connect'),('error',None,'error')]:
            state.update(state=remote,last_success=success)
            page.goto('https://companion.test/')
            expect(page.locator('#'+visible+'-stage')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        state.update(state='error',last_success='2026-11-30T00:00:00Z')
        page.goto('https://companion.test/')
        page.locator('[data-primary=portfolio]').click()
        expect(page.locator('#view-portfolio')).to_be_visible()
        expect(page.locator('#portfolio-banner')).to_contain_text('saved portfolio')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()
