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
        os.environ['NODE_EXTRA_CA_CERTS']=os.environ['LIVE_CA']
        nss=Path.home()/'.pki/nssdb';nss.mkdir(parents=True)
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
            if os.environ.get('LIVE_READ_ONLY') == 'true':
                # Owner-minted session tests cookie authorization without knowing or changing
                # the operator's newly chosen password or touching the BlackBox login page.
                cookie=Path(os.environ['LIVE_COOKIE_FILE']).read_text().strip()
                context.add_cookies([{'name':'blackbox_operator','value':cookie,'url':base,'secure':True,'httpOnly':True,'sameSite':'Strict'}])
                page.reload(wait_until='networkidle')
                if page.locator('#sync-stage').is_visible():
                    page.locator('#sync-browse-cached').click()
                expect(page.locator('#view-portfolio')).to_be_visible(timeout=25000)
                expect(page.locator('#portfolio-total')).to_have_text('59')
                result=page.request.get(base+'/api/inventory?collection=submitted&limit=100')
                assert result.status==200
                certificate=page.request.get(base+'/trust/companion-root.crt')
                assert certificate.status==200 and certificate.body()==Path(os.environ['LIVE_CA']).read_bytes()
                assert page.request.get(base+'/browser/vnc.html',headers={'Origin':'https://untrusted.invalid'}).status==403
                videos=result.json()['videos']
                assert len(videos)==59 and len({v['id'] for v in videos})==59
                assert all(v['thumbnail_url'].startswith('data:image/jpeg;base64,') for v in videos)
                assert all(v['status'] and v['description'] for v in videos)
                if os.environ.get('LIVE_REQUIRE_DETAILS')=='true':
                    assert all(v['keywords'] and v['metadata'].get('details',{}).get('observed_at') for v in videos)
                earnings=page.request.get(base+'/api/earnings').json()
                assert earnings['available'] and earnings['values']['lifetime_usd']=='2808.56'
                expect(page.locator('#inventory-results article')).to_have_count(20)
                page.locator('#inventory-next').click()
                expect(page.locator('#inventory-status')).to_contain_text('21–40 of 59')
                page.locator('#inventory-next').click()
                expect(page.locator('#inventory-status')).to_contain_text('41–59 of 59')
                expect(page.locator('#inventory-results article')).to_have_count(19)
                for width in (320,375,390,430):
                    page.set_viewport_size({'width':width,'height':844})
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'),width
                page.locator('#inventory-prev').click()
                expect(page.locator('#inventory-status')).to_contain_text('21–40 of 59')
                page.locator('#inventory-prev').click()
                expect(page.locator('#inventory-status')).to_contain_text('1–20 of 59')
                page.set_viewport_size({'width':390,'height':844})
                page.evaluate('window.scrollTo(0,0)')
                page.screenshot(path='/tmp/portfolio-mobile.png')
                # A genuine VNC framebuffer handshake proves Caddy's protected upgrade path.
                socket_result=page.evaluate("""() => new Promise(resolve => {
                    const ws=new WebSocket('wss://'+location.host+'/browser/websockify','binary');
                    ws.binaryType='arraybuffer';const timer=setTimeout(()=>{ws.close();resolve('timeout')},8000);
                    ws.onmessage=e=>{clearTimeout(timer);const text=typeof e.data==='string'?e.data:new TextDecoder().decode(e.data);ws.close();resolve(text.slice(0,3))};
                    ws.onerror=()=>{clearTimeout(timer);resolve('error')};
                })""")
                assert socket_result=='RFB',socket_result
                preview=context.new_page()
                preview.set_viewport_size({'width':1440,'height':1000})
                preview.goto(base+'/browser/vnc.html?autoconnect=1&resize=scale&view_only=1&path=browser/websockify')
                expect(preview.locator('#noVNC_container canvas')).to_be_visible(timeout=20000)
                preview.screenshot(path='/tmp/browser-private.png')
                preview.close()
                assert not errors,errors
                assert not any(auth for _,auth in requests)
                browser.close()
                print('PASS: trusted Caddy HTTPS, locked inventory, invalid-password error, owner session, actual 59 records and thumbnails, three portfolio pages, four mobile widths, protected VNC WebSocket RFB handshake')
                return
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
