"""Opt-in real Caddy commissioning check, no portal credentials or synthetic inventory.

Run inside an ephemeral container with the production CA file and network access.
Uses only the existing operator password; never redeems invitations or changes credentials.
"""
import os
import socket
import subprocess
import tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def main():
    base=os.environ.get('LIVE_URL','https://cda-macbook.local:8443')
    with tempfile.TemporaryDirectory(prefix='companion-live-check-') as directory:
        # Explicitly trust this deployment's CA in an isolated browser trust store.
        # Certificate errors remain enabled; no ignore-HTTPS or security bypass flag.
        os.environ['HOME']=directory
        os.environ['NODE_EXTRA_CA_CERTS']=os.environ['LIVE_CA']
        nss=Path(directory)/'.pki/nssdb';nss.mkdir(parents=True)
        subprocess.run(['certutil','-N','--empty-password','-d','sql:'+str(nss)],check=True,capture_output=True)
        subprocess.run(['certutil','-A','-d','sql:'+str(nss),'-n','Companion commissioning CA','-t','C,,',
                        '-i',os.environ['LIVE_CA']],check=True,capture_output=True)
        ip=socket.gethostbyname('caddy')
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path='/usr/bin/chromium',headless=True,
                args=['--host-resolver-rules=MAP cda-macbook.local '+ip])
            context=browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
            page=context.new_page()
            errors=[];requests=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.on('request',lambda r:requests.append((r.url,r.headers.get('authorization'))))
            page.add_init_script("sessionStorage.setItem('bb-companion-token','stale-test-value');localStorage.setItem('bb-companion-bridge-url','https://wrong.invalid')")
            page.goto(base,wait_until='networkidle')
            expect(page.locator('#signin-stage')).to_be_visible()
            page.set_viewport_size({'width':1440,'height':900})
            page.screenshot(path='/tmp/onboarding-desktop.png',full_page=True)
            page.set_viewport_size({'width':390,'height':844})
            expect(page.locator('.shell')).to_be_hidden()
            assert not any('/api/inventory' in url for url,_ in requests)
            assert page.request.get(base+'/api/inventory').status==401
            page.locator('#operator-password').fill('not the Companion password')
            page.locator('#operator-login').click()
            expect(page.locator('#onboarding-error')).to_contain_text('Incorrect Companion password')
            page.wait_for_timeout(4500)  # Verify polling cannot overwrite the sign-in error.
            expect(page.locator('#onboarding-error')).to_contain_text('Incorrect Companion password')
            page.locator('#operator-password').fill(os.environ['OPERATOR_PASSWORD'])
            page.locator('#operator-login').click()
            expect(page.locator('#connect-stage')).to_be_visible(timeout=20000)
            assert page.request.get(base+'/api/inventory').status==200
            assert not any(auth for _,auth in requests)
            assert context.cookies()[0]['secure'] and context.cookies()[0]['httpOnly']
            page.reload(wait_until='networkidle')
            expect(page.locator('#connect-stage')).to_be_visible()
            for width in (320,375,390,430):
                page.set_viewport_size({'width':width,'height':844})
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'),width
            page.set_viewport_size({'width':390,'height':844})
            page.screenshot(path='/tmp/onboarding-mobile.png',full_page=True)
            page.locator('#onboarding-settings').click()
            expect(page.locator('#view-account')).to_be_visible()
            page.wait_for_timeout(4500)
            expect(page.locator('#view-account')).to_be_visible()
            page.locator('#operator-logout').click()
            expect(page.locator('#signin-stage')).to_be_visible()
            assert page.request.get(base+'/api/inventory').status==401
            page.locator('#operator-password').fill(os.environ['OPERATOR_PASSWORD'])
            page.locator('#operator-login').click()
            expect(page.locator('#connect-stage')).to_be_visible()
            page.locator('#portal-login').click()
            page.wait_for_timeout(500)
            page.wait_for_timeout(500)
            expect(page.locator('#waiting-stage')).to_be_visible(timeout=25000)
            expect(page.locator('#portal-browser')).to_have_attribute('src',__import__('re').compile('/browser/vnc.html'))
            assert page.request.get(base+'/browser/vnc.html').status==200
            for _ in range(20):
                if page.request.get(base+'/auth/status').json().get('login_page_ready'):break
                page.wait_for_timeout(1000)
            assert page.request.get(base+'/auth/status').json()['login_page_ready'], 'Actual BlackBox password field is not ready'
            page.screenshot(path='/tmp/blackbox-login.png',full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            assert not errors,errors
            browser.close()
    print('PASS: real Caddy HTTPS sign-in, incorrect-password persistence, cookie-authorized inventory, stale-token migration, reload, protected BlackBox browser and four mobile widths')


if __name__=='__main__':main()
