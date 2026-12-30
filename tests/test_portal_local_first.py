"""Local-first portal policy: never contact the real provider in these tests."""
import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bridge'))
from inventory import Inventory, Snapshot
from portal import PortalService


def saved(tmp_path):
    db = Inventory(tmp_path / 'inventory.sqlite3')
    db.sync(Snapshot.model_validate({
        'source': 'fixture', 'observed_at': '2026-11-30T00:00:00Z',
        'collection': 'submitted', 'expected_total': 1,
        'videos': [{'id': 'one', 'filename': 'fixture.mov', 'collection': 'submitted'}]
    }))
    return db


def test_startup_and_status_are_local_only(tmp_path, monkeypatch):
    monkeypatch.setenv('PORTAL_BROWSER_ENABLED', 'true')
    monkeypatch.delenv('PORTAL_AUTO_SYNC_ENABLED', raising=False)
    monkeypatch.setenv('PORTAL_PROFILE_DIR', str(tmp_path / 'profile'))
    async def run():
        service = PortalService(saved(tmp_path))
        service.profile.mkdir()
        (service.profile / '.authenticated').touch()
        async def forbidden(*a, **k):
            pytest.fail('startup/status must not open the portal')
        service.ensure_browser = forbidden
        service.synchronize = forbidden
        await service.start()
        await asyncio.sleep(0)
        assert service.timer is None
        assert service.status()['state'] == 'authenticated'
        assert service.status()['session_state'] == 'saved_unverified'
        assert service.status()['session_saved']
        assert not service.status()['portal_connected']
        assert service.status()['last_success']
        assert service.status()['sync_policy']['mode'] == 'manual'
        assert service.store.list(query='fixture')['total'] == 1
        await service.stop()
    asyncio.run(run())


def test_schedule_persists_and_only_refreshes_account_summary(tmp_path, monkeypatch):
    monkeypatch.setenv('PORTAL_BROWSER_ENABLED', 'true')
    monkeypatch.setenv('PORTAL_AUTO_SYNC_ENABLED', 'true')
    monkeypatch.setenv('PORTAL_SYNC_INTERVAL_SECONDS', '60')
    async def run():
        db = saved(tmp_path)
        service = PortalService(db)
        assert service.sync_interval == 86400
        await service.start()
        deadline = service.status()['sync_policy']['next_sync_at']
        await service.stop()
        restarted = PortalService(db)
        await restarted.start()
        assert restarted.status()['sync_policy']['next_sync_at'] == deadline
        await restarted.stop()
        before = db.list()
        async def verify():
            restarted.observe_request(SimpleNamespace(url='https://portal.blackbox.global/dashboard'))
            return True
        async def earnings():
            return {'lifetime_usd': '10.00'}
        async def forbidden(*a):
            pytest.fail('scheduled account refresh must not enumerate collections')
        restarted.verify_locked = verify
        restarted.dashboard_earnings = earnings
        restarted.capture_collection = forbidden
        await restarted.synchronize(summary_only=True)
        assert db.list() == before
        assert db.earnings()['values']['lifetime_usd'] == '10.00'
        assert restarted.status()['sync_policy']['last_request_count'] == 1
        assert restarted.status()['sync_policy']['last_summary_success']
        assert restarted.status()['sync_policy']['next_sync_at'] > time.time()
    asyncio.run(run())


def test_manual_requests_coalesce_and_provider_restriction_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setenv('PORTAL_BROWSER_ENABLED', 'true')
    async def run():
        db = saved(tmp_path)
        service = PortalService(db)
        entered = asyncio.Event()
        release = asyncio.Event()
        async def work():
            entered.set()
            await release.wait()
        service.synchronize = work
        service.queue_sync()
        first = service.task
        service.queue_sync()
        assert service.task is first
        await entered.wait()
        service.queue_sync()
        assert service.task is first
        release.set()
        await first
        service._sync_active = True
        await service.observe_response(SimpleNamespace(
            url='https://portal.blackbox.global/api/details', status=403,
            headers={}, request=SimpleNamespace(method='GET')))
        service._sync_active = False
        restarted = PortalService(db)
        restarted.queue_sync()
        assert restarted.task is None
        assert restarted.status()['sync_policy']['suspended_reason'] == 'access_restricted'
        assert db.list()['total'] == 1
    asyncio.run(run())


@pytest.mark.parametrize('remote_state', ['disconnected', 'synchronizing', 'expired', 'error'])
def test_cached_portfolio_navigation_never_requests_provider(remote_state):
    state = {'state': remote_state, 'enabled': True,
             'last_success': '2026-11-30T00:00:00Z', 'message': 'Fixture',
             'sync_policy': {'mode': 'manual'}, 'progress': {'records_discovered': 7, 'expected_count': 59}}
    html = (ROOT / 'blackbox-portable-dashboard.html').read_text()
    requests = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
        page = browser.new_page()
        def respond(route):
            url = route.request.url
            requests.append((route.request.method, url))
            if not url.startswith('https://companion.test/'):
                return route.abort()
            if '/auth/operator/check' in url:
                return route.fulfill(json={'authenticated': True})
            if '/auth/status' in url:
                return route.fulfill(json=state)
            if '/api/inventory?' in url:
                return route.fulfill(json={'total': 1, 'videos': [{
                    'id': 'one', 'filename': 'fixture.mov', 'description': 'fixture',
                    'keywords': [], 'status': 'submitted', 'observed_at': '2026-11-30',
                    'thumbnail_url': 'https://portal.blackbox.global/api/thumbnail/one'}],
                    'sync_history': [{'observed_at': '2026-11-30'}]})
            if '/api/earnings' in url:
                return route.fulfill(json={'available': False})
            if '/api/media/library/grid.js' in url:
                return route.fulfill(body=(ROOT/'bridge/library_grid.js').read_text(), content_type='application/javascript')
            if url == 'https://companion.test/':
                return route.fulfill(body=html, content_type='text/html')
            return route.fulfill(json={})
        page.route('**/*', respond)
        for _ in range(2):
            page.goto('https://companion.test/')
            page.locator('[data-primary=portfolio]').click()
            expect(page.locator('#view-portfolio')).to_be_visible()
            expect(page.locator('#inventory-status')).to_contain_text('1 submitted')
            expect(page.locator('#sync-stage')).not_to_be_visible()
        page.locator('#inventory-query').fill('fixture')
        page.locator('.mf-menu summary').click()
        page.locator('.mf-menu [data-view="account"]').click()
        expect(page.locator('#view-account')).to_be_visible()
        expect(page.locator('#portal-info')).to_contain_text('Manual')
        page.locator('[data-view="portfolio"]').first.evaluate('(button)=>button.click()')
        expect(page.locator('#view-portfolio')).to_be_visible()
        assert not [url for method, url in requests if 'portal.blackbox.global' in url]
        assert not [(method, url) for method, url in requests if method == 'POST' and ('/api/portal/sync' in url or '/auth/verify' in url)]
        browser.close()

def test_explicit_connection_prefers_saved_profile(tmp_path, monkeypatch):
    monkeypatch.setenv('PORTAL_BROWSER_ENABLED', 'true')
    async def run():
        service = PortalService(saved(tmp_path))
        service.profile = tmp_path / 'profile'
        service.profile.mkdir()
        (service.profile / '.authenticated').touch()
        urls = []
        class Page:
            async def goto(self, url, **kwargs):
                urls.append(url)
        async def ensure():
            service.page = Page()
        service.ensure_browser = ensure
        await service.open_login_page()
        assert urls == ['https://portal.blackbox.global/dashboard']
        (service.profile / '.authenticated').unlink()
        await service.open_login_page()
        assert urls[-1].endswith('/auth/login?returnUrl=%2Fdashboard')
    asyncio.run(run())


def test_saved_account_expiry_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setenv('PORTAL_BROWSER_ENABLED', 'true')
    monkeypatch.setenv('PORTAL_PROFILE_DIR', str(tmp_path / 'profile'))
    async def run():
        db = saved(tmp_path)
        service = PortalService(db)
        service.profile.mkdir()
        (service.profile / '.authenticated').touch()
        service.suspend('authentication_required')
        restarted = PortalService(db)
        await restarted.start()
        assert restarted.status()['state'] == 'expired'
        assert restarted.status()['session_state'] == 'expired'
        assert restarted.status()['last_success']
        assert restarted.task is None
        await restarted.stop()
    asyncio.run(run())
