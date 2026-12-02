import os
"""Commissioning tests use temporary stores and synthetic browsers, never production profiles."""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bridge'))
from fastapi.testclient import TestClient
from inventory import Inventory, Snapshot
from portal import PortalService, stable_id
import companion
import server


def sample(collection, id='1', expected=1):
    return Snapshot.model_validate({'source':'synthetic regression fixture','observed_at':'2026-11-30T00:00:00Z',
        'collection':collection,'expected_total':expected,'videos':[{'id':id,'filename':'test.mov','collection':collection}]})


def test_operator_cookie_csrf_mcp_boundary(tmp_path, monkeypatch):
    db=Inventory(tmp_path/'test.sqlite3')
    monkeypatch.setattr(companion,'store',db)
    monkeypatch.setattr(companion,'portal',PortalService(db))
    monkeypatch.setattr(server,'TOKEN','x'*32)
    monkeypatch.setenv('OPERATOR_PASSWORD','p'*32)
    monkeypatch.setenv('COMPANION_ORIGIN','https://companion.test')
    client = TestClient(server.app,base_url='https://companion.test')
    assert client.get('/auth/status').status_code==401
    assert client.post('/auth/operator/login',json={'password':'p'*32},headers={'Origin':'https://evil.test'}).status_code==403
    r=client.post('/auth/operator/login',json={'password':'p'*32},headers={'Origin':'https://companion.test'})
    assert r.status_code==200
    assert all(x in r.headers['set-cookie'] for x in ('HttpOnly','Secure','SameSite=strict'))
    assert client.get('/auth/operator/check').status_code==200
    assert client.get('/auth/status').json()['state']=='disconnected'
    assert client.post('/api/inventory/sync',json=sample('submitted').model_dump(mode='json'),headers={'Origin':'https://evil.test'}).status_code==403
    assert client.post('/mcp/',json={'jsonrpc':'2.0','id':1,'method':'tools/list'}).status_code==401
    assert client.post('/auth/operator/logout').status_code==200
    assert client.get('/auth/operator/check').status_code==401


def test_failed_second_collection_preserves_both(tmp_path):
    db=Inventory(tmp_path/'test.sqlite3')
    db.sync_batch([sample('submitted'),sample('workspace',id='2')])
    try:
        db.sync_batch([sample('submitted',id='3'),sample('workspace',id='4',expected=2)])
        assert False, 'Incomplete batch must be rejected'
    except ValueError: pass
    assert {v['id'] for v in db.list()['videos']}=={'1','2'}
    # Also exercise rollback after the first collection has been written inside the transaction.
    stale=sample('workspace',id='4')
    stale.observed_at=__import__('datetime').datetime(2020,1,1,tzinfo=__import__('datetime').timezone.utc)
    try:
        db.sync_batch([sample('submitted',id='3'),stale])
        assert False
    except ValueError: pass
    assert {v['id'] for v in db.list()['videos']}=={'1','2'}


def test_sync_state_and_failure_recovery(tmp_path):
    async def run():
        db=Inventory(tmp_path/'test.sqlite3')
        db.sync(sample('submitted'))
        svc=PortalService(db)
        class Page:
            url='https://portal.blackbox.global/dashboard'
            async def goto(self,*a,**k): pass
        svc.page=Page()
        async def verify():
            svc.set_state('authenticated','verified')
            return True
        async def earnings(): return {'lifetime_usd':'2808.56'}
        async def capture(collection, config):
            assert svc.state=='synchronizing'
            if collection=='workspace': raise ValueError('Incomplete capture')
            return sample('submitted',id='new')
        svc.verify_locked=verify
        svc.dashboard_earnings=earnings
        svc.capture_collection=capture
        await svc.synchronize()
        assert svc.state=='error'
        assert db.list()['videos'][0]['id']=='1'
        async def expired():
            svc.set_state('expired','Sign in again')
            return False
        svc.verify_locked=expired
        await svc.synchronize()
        assert svc.state=='expired'
        assert db.list()['total']==1
    asyncio.run(run())


def test_production_rejects_snapshot_injection(tmp_path,monkeypatch):
    db=Inventory(tmp_path/'production-test.sqlite3')
    svc=PortalService(db)
    svc.enabled=True
    # Disable automatic startup browser for this HTTP-only boundary test.
    async def noop(): pass
    svc.start=noop
    monkeypatch.setattr(companion,'store',db)
    monkeypatch.setattr(companion,'portal',svc)
    monkeypatch.setattr(server,'TOKEN','x'*32)
    client = TestClient(server.app)
    assert client.post('/api/inventory/sync',headers={'Authorization':'Bearer '+'x'*32},
                       json=sample('submitted').model_dump(mode='json')).status_code==403
    async def inject():
        try: await companion.sync_inventory(sample('submitted'))
        except ValueError: return
        assert False
    asyncio.run(inject())
    assert db.list()['total']==0


def test_portal_adapter_six_pages_and_earnings(tmp_path):
    async def run():
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            browser=await p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
            page=await browser.new_page()
            svc=PortalService(Inventory(tmp_path/'test.sqlite3'))
            svc.page=page
            async def no_navigation(*args): pass
            svc.navigate_collection=no_navigation
            await page.set_content('''<p>Total revenue to date $2,808.56</p><p>Showing 1-10 of 59 entries</p>
            <table><thead><tr><th>File Name</th><th>Description</th><th>Status</th></tr></thead><tbody></tbody></table>
            <button>Next</button><script>let n=0;function render(){document.querySelector('tbody').innerHTML=
            Array.from({length:Math.min(10,59-n*10)},(_,i)=>`<tr data-asset-id="${n*10+i}"><td>clip-${n*10+i}.mov</td><td>Nature</td><td>Submitted</td></tr>`).join('')};document.querySelector('button').onclick=()=>{n++;render()};render();</script>''')
            assert (await svc.dashboard_earnings())['lifetime_usd']=='2808.56'
            snap=await svc.capture_collection('submitted',{})
            assert len(snap.videos)==59 and snap.videos[-1].id=='58'
            await page.set_content('<p>Showing 0-0 of 0 entries</p><p>No data found</p><table><thead><tr><th>File Name</th></tr></thead><tbody></tbody></table>')
            assert (await svc.capture_collection('workspace',{})).expected_total==0
            await browser.close()
    asyncio.run(run())


def test_phone_enrollment_is_single_use_and_password_is_hashed(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setattr(server,'TOKEN','x'*32)
    monkeypatch.setenv('OPERATOR_PASSWORD','p'*32)
    monkeypatch.setenv('COMPANION_ORIGIN','https://companion.test')
    client=TestClient(server.app,base_url='https://companion.test')
    assert client.post('/auth/operator/invitations').status_code==401
    invite=client.post('/auth/operator/invitations',headers={'Authorization':'Bearer '+'x'*32}).json()
    assert client.post('/auth/operator/login',json={'password':'p'*32}).status_code==200
    old_cookie=client.cookies.get('blackbox_operator')
    password='a new phone password for Companion'
    r=client.post('/auth/operator/enroll',json={'token':invite['token'],'password':password})
    assert r.status_code==200
    assert client.get('/api/inventory').status_code==200
    stale_client=TestClient(server.app,base_url='https://companion.test',cookies={'blackbox_operator':old_cookie})
    assert stale_client.get('/auth/operator/check').status_code==401
    assert client.post('/auth/operator/enroll',json={'token':invite['token'],'password':password}).status_code==401
    assert client.post('/auth/operator/logout').status_code==200
    assert client.post('/auth/operator/login',json={'password':password}).status_code==200
    assert client.post('/auth/operator/login',json={'password':'p'*32}).status_code==401
    data=(tmp_path/'operator.sqlite3').read_bytes()
    assert password.encode() not in data and invite['token'].encode() not in data
    invite=client.post('/auth/operator/invitations').json()
    with sqlite3.connect(tmp_path/'operator.sqlite3') as db: db.execute('UPDATE invitations SET expires=0')
    assert client.post('/auth/operator/enroll',json={'token':invite['token'],'password':password}).status_code==401


def test_blackbox_login_is_detected_without_manual_verification(tmp_path):
    async def run():
        service=PortalService(Inventory(tmp_path/'test.sqlite3'))
        service.profile=tmp_path/'private-profile';service.profile.mkdir()
        service.page=type('Page',(),{'url':'https://portal.blackbox.global/dashboard'})();service.state='awaiting_login'
        queued=[]
        async def authenticated():return True
        service.is_authenticated=authenticated
        service.queue_sync=lambda:queued.append(True)
        task=asyncio.create_task(service.watch_authentication())
        try:
            await asyncio.sleep(3.1)
            assert queued and service.state=='authenticated'
            assert (service.profile/'.authenticated').exists()
        finally:
            task.cancel()
            try:await task
            except asyncio.CancelledError:pass
    asyncio.run(run())


def test_connect_returns_while_browser_restore_is_busy(tmp_path):
    async def run():
        service=PortalService(Inventory(tmp_path/'test.sqlite3'));service.enabled=True
        navigating=asyncio.Event()
        class Page:
            url='https://portal.blackbox.global/auth/login'
            async def goto(self,*args,**kwargs):navigating.set()
        async def browser():service.page=Page()
        service.ensure_browser=browser
        async with service.lock:
            result=await asyncio.wait_for(service.login(),timeout=1)
            assert result['state']=='awaiting_login' and not navigating.is_set()
        await asyncio.wait_for(navigating.wait(),timeout=1)
        await service.login_task
        assert service.state=='awaiting_login'
    asyncio.run(run())


def test_stale_container_browser_locks_preserve_session_data(tmp_path):
    first=PortalService(Inventory(tmp_path/'inventory.sqlite3'))
    first.profile=tmp_path/'private-profile';first.profile.mkdir()
    cookies=first.profile/'Cookies';cookies.write_bytes(b'preserve-session-database')
    for name in ('SingletonLock','SingletonSocket','SingletonCookie'):
        (first.profile/name).symlink_to('old-container-123')
    first.acquire_profile()
    assert cookies.read_bytes()==b'preserve-session-database'
    assert not any((first.profile/n).is_symlink() for n in ('SingletonLock','SingletonSocket','SingletonCookie'))
    other=PortalService(first.store);other.profile=first.profile
    try:
        other.acquire_profile()
        assert False,'A live profile owner must not be displaced'
    except ValueError:pass
    finally:
        if other.profile_guard:other.profile_guard.close();other.profile_guard=None
        first.profile_guard.close();first.profile_guard=None
    other.acquire_profile();other.profile_guard.close()
