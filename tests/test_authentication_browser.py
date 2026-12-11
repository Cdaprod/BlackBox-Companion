"""Browser acceptance for operator session establishment and recovery."""
import os
from pathlib import Path
import pytest
from playwright.sync_api import sync_playwright, expect

ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('mode',['success','invalid','rejected'])
def test_operator_session_lifecycle(mode):
    state={'authenticated':False,'checks':0,'status':0}
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page()
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        def route(r):
            path=r.request.url
            if path.endswith('/auth/operator/login'):
                if mode=='invalid':return r.fulfill(status=401,json={'detail':'Incorrect Companion password'})
                state['authenticated']=mode!='rejected'
                return r.fulfill(json={'authenticated':True})
            if path.endswith('/auth/operator/check'):
                state['checks']+=1
                return r.fulfill(status=200 if state['authenticated'] else 401,json={'authenticated':state['authenticated']})
            if path.endswith('/auth/status'):
                state['status']+=1
                return r.fulfill(status=200 if state['authenticated'] else 401,json={'state':'disconnected','enabled':True,'last_success':None,'message':'Not connected'})
            if path.endswith('/api/media/library/grid.js'):return r.fulfill(body=(ROOT/'bridge/library_grid.js').read_text(),content_type='application/javascript')
            html=Path(os.getenv('AUTH_DASHBOARD',str(ROOT/'blackbox-portable-dashboard.html'))).read_text()
            html=html.replace('async function portalAction(', 'window.testRefresh=refreshPortal;async function portalAction(')
            return r.fulfill(body=html,content_type='text/html')
        page.route('https://companion.test/**',route)
        page.goto('https://companion.test/')
        expect(page.locator('#signin-stage')).to_be_visible()
        page.locator('#operator-password').fill('fixture password only')
        page.locator('#operator-login').click()
        if mode=='success':
            expect(page.locator('#connect-stage')).to_be_visible()
            expect(page.locator('#operator-password')).to_have_value('')
            before=state['status']
            page.evaluate('Promise.all([testRefresh(),testRefresh(),testRefresh()])')
            assert state['status']==before+1
            page.locator('#open-media-library').click()
            expect(page.locator('#view-assets')).to_be_visible()
            state['authenticated']=False
            page.evaluate('testRefresh()')
            expect(page.locator('#signin-stage')).to_be_visible()
            expect(page.locator('#onboarding-error')).to_contain_text('session expired')
        else:
            expect(page.locator('#onboarding-error')).to_contain_text('Incorrect' if mode=='invalid' else 'session cookie was not retained')
            expect(page.locator('#operator-password')).to_have_value('fixture password only')
            expect(page.locator('#signin-stage')).to_be_visible()
            assert page.locator('#operator-login').is_enabled()
        assert not errors
        browser.close()
