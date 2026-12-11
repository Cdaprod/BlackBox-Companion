"""One private persistent Chromium context, shared by noVNC and read-only sync."""
from __future__ import annotations
import asyncio
import base64
import fcntl
import hashlib
import json
import os
import logging
import time
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote
try:
    from .inventory import Snapshot, Video
except ImportError:
    from inventory import Snapshot, Video

logger = logging.getLogger('blackbox.sync')

PORTAL = 'https://portal.blackbox.global'


def remote_url(url):
    p = urlparse(url)
    return p.scheme == 'https' and p.hostname == 'portal.blackbox.global' and not p.username and not p.password


def stable_id(row):
    for attr in ('data-id', 'data-asset-id', 'data-video-id', 'data-content-id'):
        if row['attrs'].get(attr):
            return row['attrs'][attr]
    for key, value in row['fields'].items():
        if key in ('id', 'assetid', 'videoid', 'contentid') and value.strip():
            return value.strip()
    for link in row['links']:
        parsed = urlparse(link)
        if parsed.hostname and parsed.hostname != 'portal.blackbox.global':
            continue
        query = parse_qs(parsed.query)
        for key in ('assetId', 'videoId', 'contentId', 'id'):
            if query.get(key):
                return query[key][0]
        match = re.search(r'/(?:asset|video|content)s?/(?:detail/|edit/)?([A-Za-z0-9_-]+)(?:/|$)', parsed.path, re.I)
        if match and match[1].lower() not in ('submitted', 'workspace', 'list', 'detail', 'edit'):
            return unquote(match[1])
    thumbnail = urlparse(row.get('thumbnail', ''))
    match = re.fullmatch(r'/api/[a-f0-9-]+/thumbnail/([a-f0-9-]{36})', thumbnail.path, re.I)
    if thumbnail.hostname == 'portal.blackbox.global' and match:
        return match[1]
    raise ValueError('Portal rows do not expose a verified stable asset ID; previous inventory preserved')


class PortalService:
    def __init__(self, store):
        self.store = store
        self.enabled = os.getenv('PORTAL_BROWSER_ENABLED', 'false').lower() == 'true'
        self.profile = Path(os.getenv('PORTAL_PROFILE_DIR', '.blackbox/portal-profile'))
        self.config_path = Path(os.getenv('PORTAL_CONFIG', '.blackbox/portal-config.json'))
        self.context = None
        self.playwright = None
        self.page = None
        self.lock = asyncio.Lock()
        self.state = 'disconnected'
        self.message = 'Connect BlackBox to commission the inventory adapter'
        self.last_success = None
        self.task = None
        self.timer = None
        self.monitor = None
        self.login_task = None
        self.profile_guard = None
        self.last_authenticated = False
        self.error_kind = None
        self.login_page_ready = False
        self.progress = {}
        self.network_diagnostics = []
        self.rate_limit_until = 0
        self.next_detail_at = 0
        self.auto_sync = os.getenv('PORTAL_AUTO_SYNC_ENABLED', 'false').lower() == 'true'
        try:
            self.sync_interval = max(86400, int(os.getenv('PORTAL_SYNC_INTERVAL_SECONDS', '86400')))
        except ValueError:
            self.sync_interval = 86400
            self.auto_sync = False
        self._policy = None
        self._sync_active = False
        self._blocked_reason = None
        self._request_count = 0

    def policy(self):
        if self._policy is None:
            self._policy = self.store.portal_sync_state()
        return self._policy

    def save_policy(self, **updates):
        state = {**self.policy(), **updates}
        self.store.save_portal_sync_state(state)
        self._policy = state

    def suspend(self, reason, delay=0):
        self._blocked_reason = reason
        self.save_policy(suspended_reason=reason, retry_after=max(
            float(self.policy().get('retry_after', 0)), time.time()+delay if delay else 0))

    def require_remote_allowed(self):
        if self._blocked_reason:
            raise ValueError('BlackBox access paused: ' + self._blocked_reason)

    def observe_request(self, request):
        if self._sync_active and remote_url(request.url):
            self._request_count += 1

    def cooldown_active(self):
        return float(self.policy().get('retry_after', 0)) > time.time()

    async def close_browser(self):
        if self.context:
            await self.context.close()
            self.context = None
        self.page = None
        if self.playwright:
            await self.playwright.stop()
            self.playwright = None
        if self.profile_guard:
            self.profile_guard.close()
            self.profile_guard = None

    def report(self, stage, **details):
        self.progress.update(stage=stage, **details)
        self.progress['duration_seconds'] = round(time.monotonic() - self.started, 1) if hasattr(self, 'started') else 0
        logger.info('sync_progress %s', json.dumps(self.progress))

    def status(self):
        if not self.last_success:
            history = self.store.list(limit=1)['sync_history']
            if history:
                self.last_success = history[0]['synced_at']
        policy = self.policy()
        saved_session = self.enabled and (self.profile / '.authenticated').exists() and policy.get('suspended_reason') != 'disconnected'
        session_state = ('expired' if policy.get('suspended_reason') == 'authentication_required' else
                         'restricted' if policy.get('suspended_reason') == 'access_restricted' else
                         'verified' if self.last_authenticated and self.state not in ('expired', 'disconnected', 'awaiting_login') else
                         'saved_unverified' if saved_session else 'not_connected')
        progress = dict(self.progress)
        if self.state == 'synchronizing' and hasattr(self, 'started'):
            progress['duration_seconds'] = round(time.monotonic() - self.started, 1)
            if progress.get('waiting_reason'):
                progress['retry_after_seconds'] = max(0, round(max(self.rate_limit_until, self.next_detail_at)-time.monotonic()))
        return {'state': self.state, 'message': self.message, 'enabled': self.enabled,
                'portal_connected': session_state == 'verified', 'session_state': session_state, 'session_saved': saved_session,
                'last_success': self.last_success, 'browser_url': '/browser/vnc.html?autoconnect=1&resize=scale&path=browser/websockify',
                'session_private': True, 'production_inventory': True, 'error_kind': self.error_kind,
                'login_page_ready': self.login_page_ready, 'progress': progress,
                'sync_policy': {'mode': 'scheduled_account_summary' if self.auto_sync else 'manual',
                    'interval_seconds': self.sync_interval, 'next_sync_at': policy.get('next_sync_at') if self.auto_sync else None,
                    'suspended_reason': policy.get('suspended_reason'), 'retry_after': policy.get('retry_after'),
                    'last_request_count': policy.get('last_request_count'), 'last_summary_success': policy.get('last_summary_success'),
                    'current_request_count': self._request_count if self._sync_active else None}}

    def set_state(self, state, message, error_kind=None):
        self.state, self.message = state, message
        self.error_kind = error_kind if state == 'error' else None

    async def start(self):
        if not self.enabled:
            return
        # Restore the last known connection state locally, not by a remote request.
        reason = self.policy().get('suspended_reason')
        if (self.profile / '.authenticated').exists() and reason != 'disconnected':
            if reason == 'authentication_required':
                self.set_state('expired', 'BlackBox requested a new sign-in; saved portfolio remains available')
            elif reason == 'access_restricted':
                self.set_state('error', 'BlackBox access is paused; saved portfolio remains available', 'synchronization')
            else:
                self.set_state('authenticated', 'Saved BlackBox session; verified only when you request remote access')
        if self.auto_sync:
            if not self.policy().get('next_sync_at'):
                self.save_policy(next_sync_at=time.time()+self.sync_interval)
            self.timer = asyncio.create_task(self.schedule())
        self.monitor = asyncio.create_task(self.watch_authentication())

    async def stop(self):
        for task in (self.task, self.timer, self.monitor, self.login_task):
            if task:
                task.cancel()
        for task in (self.task, self.timer, self.monitor, self.login_task):
            if task:
                try: await task
                except asyncio.CancelledError: pass
        await self.close_browser()

    def acquire_profile(self):
        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.profile_guard = self.profile_guard or (self.profile / '.companion-session.lock').open('a+b')
        try:
            fcntl.flock(self.profile_guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another Companion instance is already using this private browser profile') from None
        # Browser locks contain a container hostname. A recreated container cannot
        # reuse those stale links, even though its cookies and databases are valid.
        # Never remove a live local Chromium lock or any session database.
        marker = ('--user-data-dir=' + str(self.profile)).encode()
        for file in Path('/proc').glob('[0-9]*/cmdline'):
            try:
                if marker in file.read_bytes():
                    raise ValueError('The private browser is already running; wait for it to close')
            except OSError:
                pass
        for name in ('SingletonLock', 'SingletonSocket', 'SingletonCookie'):
            link = self.profile / name
            if link.is_symlink(): link.unlink()

    async def ensure_browser(self):
        if not self.enabled:
            raise ValueError('Persistent portal browser is disabled; enable the commissioning Docker deployment')
        if self.context:
            return
        from playwright.async_api import async_playwright
        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.acquire_profile()
        self.playwright = await async_playwright().start()
        options = {'headless': False, 'chromium_sandbox': True, 'viewport': {'width': 1280, 'height': 900},
                   'args': ['--disable-dev-shm-usage', '--no-first-run', '--disable-save-password-bubble',
                            '--disable-gpu', '--hide-crash-restore-bubble', '--window-size=1280,900', '--start-maximized']}
        executable = os.getenv('CHROMIUM_EXECUTABLE')
        if executable:
            options['executable_path'] = executable
        self.context = await self.playwright.chromium.launch_persistent_context(str(self.profile), **options)
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        self.page.set_default_timeout(20000)
        self.page.on('request', self.observe_request)
        self.page.on('response', self.observe_response)

    async def observe_response(self, response):
        # Retain transport diagnostics only: never headers, cookies, query strings,
        # or response bodies (the portal's inventory payload is opaque).
        if not remote_url(response.url):
            return
        retry_after = response.headers.get('retry-after', '')
        if response.status == 429:
            try:
                delay = max(1, int(retry_after))
            except ValueError:
                try: delay = max(1, int(parsedate_to_datetime(retry_after).timestamp()-time.time()))
                except (ValueError, TypeError, OverflowError): delay = 3600
            self.rate_limit_until = max(self.rate_limit_until, time.monotonic() + delay)
            self.suspend('rate_limited', delay)
            logger.warning('portal_rate_limit retry_after_seconds=%s', delay)
        elif self._sync_active and response.status in (401, 403) and (
                urlparse(response.url).path.startswith('/api/') or response.request.is_navigation_request()):
            self.suspend('authentication_required' if response.status == 401 else 'access_restricted')
        if not urlparse(response.url).path.startswith('/api/'):
            return
        self.network_diagnostics.append({'retry_after': retry_after if retry_after.isdigit() else None, 'path': urlparse(response.url).path,
            'status': response.status, 'method': response.request.method})
        self.network_diagnostics = self.network_diagnostics[-30:]

    async def discover_resources(self):
        """Read contributor-resource links in a separate tab; never changes portal data."""
        async with self.lock:
            await self.ensure_browser()
            if not self.last_authenticated:
                raise ValueError('An authenticated BlackBox session is required')
            page=await self.context.new_page()
            try:
                await page.goto(PORTAL+'/my-blackbox/workspace',wait_until='domcontentloaded')
                await page.get_by_text('WORKSPACE',exact=False).first.wait_for(timeout=20000)
                links=await page.locator('a[href]').evaluate_all('(els)=>els.map(e=>({title:e.innerText.trim(),url:e.href}))')
                resources=[]
                for link in links:
                    if not (re.search(r'guide|faq|release|terms|template|forms',link['title'],re.I) or re.search(r'\.(?:pdf|xlsx?|csv)(?:$|\?)',link['url'],re.I)):continue
                    parsed=urlparse(link['url'])
                    # Query/fragment may contain account credentials or expiring signatures.
                    resources.append({'title':link['title'][:300],
                        'url':parsed._replace(query='',fragment='').geturl(),
                        'verification':'link_observed_not_document_verified',
                        'requires_private_resolution':bool(parsed.query or parsed.fragment)})
                return {'observed_at':datetime.now(timezone.utc).isoformat(),'source':PORTAL+'/my-blackbox/workspace','resources':resources}
            finally:
                await page.close()

    async def is_authenticated(self):
        if not remote_url(self.page.url):
            return False
        if re.search(r'/auth/|/login', urlparse(self.page.url).path, re.I):
            return False
        # Visible positive account markers required; a non-login URL alone proves nothing.
        text = await self.page.locator('body').inner_text()
        if re.search(r'verify (?:that )?you are human|access denied|too many requests|unusual activity|request blocked', text, re.I):
            self.suspend('access_restricted')
            return False
        return bool(re.search(r'total revenue to date|inventory and status of my own assets|submitted\s+content', text, re.I))

    async def verify_locked(self):
        self.require_remote_allowed()
        await self.ensure_browser()
        await self.page.goto(PORTAL + '/dashboard', wait_until='domcontentloaded')
        self.require_remote_allowed()
        try:
            await self.page.get_by_text(re.compile(r'total revenue to date|submitted\s+content|Username', re.I)).first.wait_for(timeout=15000)
        except Exception:
            pass
        if not await self.is_authenticated():
            if self._blocked_reason:
                self.require_remote_allowed()
            known = self.last_authenticated or (self.profile / '.authenticated').exists()
            self.last_authenticated = False
            if known or self._sync_active:
                self.suspend('authentication_required')
            self.set_state('expired' if known or self._sync_active else 'awaiting_login',
                           'Sign in directly to BlackBox in the embedded browser, then Verify session')
            return False
        self.require_remote_allowed()
        self.last_authenticated = True
        (self.profile / '.authenticated').touch(mode=0o600)
        self.set_state('authenticated', 'BlackBox session verified; inventory can be synchronized')
        return True

    async def login(self):
        if not self.enabled:
            raise ValueError('Private account browser is not available')
        if self.cooldown_active() or self._sync_active or (self.task and not self.task.done()) or (self.login_task and not self.login_task.done()):
            return self.status()
        self._blocked_reason = None
        self.login_page_ready = False
        self.set_state('awaiting_login', 'Opening BlackBox securely. Complete login in the private browser.')
        self.login_task = asyncio.create_task(self.open_login_page())
        return self.status()

    async def open_login_page(self):
        try:
            async with self.lock:
                await self.ensure_browser()
                self.set_state('awaiting_login', 'Opening your saved BlackBox session')
                # An explicit connection request tries the saved profile first. The provider
                # may redirect to its own login page if the session is no longer valid.
                route = '/dashboard' if (self.profile / '.authenticated').exists() else '/auth/login?returnUrl=%2Fdashboard'
                await self.page.goto(PORTAL + route, wait_until='commit', timeout=15000)
        except Exception:
            if self.page and remote_url(self.page.url):
                self.set_state('awaiting_login', 'BlackBox is taking longer to load. Complete login in the private browser when it appears.')
            else:
                self.set_state('error', 'BlackBox could not be opened. Please reconnect; your saved portfolio is preserved.', 'connection')

    async def verify(self):
        if self.cooldown_active() or self._sync_active or self.lock.locked() or (self.task and not self.task.done()):
            return self.status()
        self._blocked_reason = None
        async with self.lock:
            if await self.verify_locked():
                self.save_policy(suspended_reason=None, retry_after=0, next_sync_at=time.time()+self.sync_interval)
                if self.status()['last_success']:
                    await self.close_browser()
        return self.status()

    async def disconnect(self):
        if self._sync_active or (self.task and not self.task.done()):
            return self.status()
        async with self.lock:
            # Clear the saved session even if its browser was closed after the last sync.
            if not self.context and (self.profile / '.authenticated').exists() and self.enabled:
                await self.ensure_browser()
            if self.context:
                await self.context.clear_cookies()
                # Clear portal-local session tokens as well as cookies through a fresh profile context.
                if remote_url(self.page.url):
                    await self.page.evaluate('localStorage.clear(); sessionStorage.clear()')
                # Clear portal-origin storage without navigating to the remote site.
                session = await self.context.new_cdp_session(self.page)
                try:
                    await session.send('Storage.clearDataForOrigin', {'origin': PORTAL, 'storageTypes': 'local_storage'})
                finally:
                    await session.detach()
                await self.close_browser()
            (self.profile / '.authenticated').unlink(missing_ok=True)
            self.last_authenticated = False
            self.save_policy(suspended_reason='disconnected')
            self.set_state('disconnected', 'BlackBox session disconnected; last successful inventory retained')
        return self.status()

    async def watch_authentication(self):
        while True:
            await asyncio.sleep(3)
            if self.state != 'awaiting_login' or self.cooldown_active() or self._blocked_reason or self.lock.locked() or not self.page:
                continue
            try:
                # Observe the existing page; never navigate away while a person is typing.
                if remote_url(self.page.url) and re.search(r'/auth/|/login', urlparse(self.page.url).path, re.I):
                    self.login_page_ready = await self.page.locator('input[type=password]').count() > 0
                if await self.is_authenticated() and not self._blocked_reason:
                    self.last_authenticated = True
                    (self.profile / '.authenticated').touch(mode=0o600)
                    self.save_policy(suspended_reason=None, retry_after=0, next_sync_at=time.time()+self.sync_interval)
                    self.set_state('authenticated', 'Account connected; saved portfolio available')
                    if not self.status()['last_success']:
                        self.queue_sync()
                    else:
                        async with self.lock:
                            await self.close_browser()
            except Exception:
                pass

    async def schedule(self):
        while True:
            await asyncio.sleep(60)
            policy = self.policy()
            if (self.auto_sync and not policy.get('suspended_reason') and not self.cooldown_active()
                    and time.time() >= policy.get('next_sync_at', float('inf'))
                    and (self.profile / '.authenticated').exists()
                    and self.state not in ('awaiting_login', 'expired')
                    and not self.lock.locked() and not (self.task and not self.task.done())):
                await self.synchronize(summary_only=True)

    async def navigate_collection(self, collection, config):
        self.require_remote_allowed()
        url = config.get('url')
        if url:
            if not remote_url(url):
                raise ValueError('Configured inventory URL must remain on the BlackBox portal')
            await self.page.goto(url, wait_until='domcontentloaded')
        else:
            # Wait for the actual portal navigation to render before inspecting tabs.
            menu = self.page.locator('a[href="/my-blackbox"]')
            await menu.first.wait_for(state='visible')
            await menu.first.click()
            route = '/my-blackbox/submitted-content' if collection == 'submitted' else '/my-blackbox/workspace'
            await self.page.locator('a[href="' + route + '"]').click()
            await self.page.wait_for_url(lambda url: urlparse(url).path.startswith(route))
        await self.page.locator(config.get('table', 'table')).first.wait_for()
        first = self.page.get_by_role('button', name='1', exact=True)
        if await first.count() and await first.first.is_enabled():
            await first.first.click()

    async def capture_details(self, table, row_index, filename):
        self.require_remote_allowed()
        if not await table.locator('tbody tr').nth(row_index).get_by_text('View', exact=True).count():
            return {}
        self.require_remote_allowed()
        delay = self.next_detail_at-time.monotonic()
        if delay > 0:
            self.report('extract_metadata', waiting_reason='Waiting before the next metadata request', retry_after_seconds=round(delay))
            await asyncio.sleep(delay)
        self.require_remote_allowed()
        self.report('extract_metadata', waiting_reason=None, retry_after_seconds=None)
        details = await self.capture_details_once(table, row_index, filename)
        self.require_remote_allowed()
        self.next_detail_at = time.monotonic()+6
        return details

    async def capture_details_once(self, table, row_index, filename):
        row = table.locator('tbody tr').nth(row_index)
        view = row.get_by_text('View', exact=True)
        if not await view.count():
            return {}
        self.require_remote_allowed()
        await view.click()
        self.require_remote_allowed()
        detail = self.page.locator('app-footage-details')
        await detail.wait_for(state='visible')
        try:
            await self.page.wait_for_function("(name) => document.querySelector('app-footage-details input[name=originalFileName]')?.value === name", arg=filename)
            more = detail.get_by_text('Click to see metadata details.', exact=True)
            if not await detail.locator('textarea[name=keywords]').count():
                await more.wait_for(state='visible')
                self.require_remote_allowed()
                await more.click()
            await detail.locator('textarea[name=keywords]').wait_for(state='visible')
            return await detail.evaluate(r"""el => ({
                fields:Object.fromEntries([...el.querySelectorAll('input:not([type=password]),textarea,select')].filter(x=>x.name).map(x=>[x.name, x.tagName==='SELECT'?{value:x.value,label:x.selectedOptions[0]?.textContent.trim()||''}:x.value])),
                releases:[...el.querySelectorAll('.more-details .form-group')].filter(x=>/Release\(s\):/.test(x.textContent)).map(x=>x.innerText.trim()),
                revenue_sharers:[...el.querySelectorAll('.more-details .form-group')].filter(x=>/Revenue Sharers:/.test(x.textContent)).map(x=>x.innerText.trim())
            })""")
        except Exception:
            logger.error('detail_capture_failed fields=%s text=%s', await detail.locator('input,textarea,select').evaluate_all('(els)=>els.map(e=>e.name)'), (await detail.inner_text())[:400])
            raise
        finally:
            close = detail.get_by_role('button', name='Close', exact=True)
            if not self._blocked_reason:
                if await close.count(): await close.click()
                await detail.wait_for(state='hidden')

    async def capture_collection(self, collection, config):
        await self.navigate_collection(collection, config)
        await self.page.wait_for_function("(collection) => /Showing\\s+[\\d,]+\\s*[-–]\\s*[\\d,]+\\s+of\\s+[\\d,]+\\s+entries/i.test(document.body.innerText) || (collection === 'workspace' && /No available footage/i.test(document.body.innerText))", arg=collection)
        text = await self.page.locator('body').inner_text()
        if collection == 'workspace' and re.search(r'WORKSPACE\s*0\b', text, re.I) and re.search(r'No available footage', text, re.I):
            return Snapshot(source='authenticated BlackBox portal capture', observed_at=datetime.now(timezone.utc), collection=collection, expected_total=0, videos=[])
        match = re.search(r'Showing\s+[\d,]+\s*[-–]\s*[\d,]+\s+of\s+([\d,]+)\s+entries', text, re.I)
        if not match:
            raise ValueError('Cannot verify the portal collection total; cached inventory preserved')
        total = int(match[1].replace(',', ''))
        videos, seen = [], set()
        self.report('extract_metadata', expected_count=total, collection=collection, page=1)
        table = self.page.locator(config.get('table', 'table')).filter(has_text=re.compile(r'File\s*Name', re.I)).first
        if total == 0:
            if not re.search(r'no (?:matching )?(?:records|data)|no .*found', text, re.I):
                raise ValueError('Empty collection lacks a visible empty-state confirmation')
        for page_index in range(1000 if total else 0):
            self.require_remote_allowed()
            raw = await table.evaluate('''table => {
              const norm = s => s.toLowerCase().replace(/[^a-z0-9]/g,'');
              const headers = [...table.querySelectorAll('thead th')].map(x=>norm(x.innerText));
              if (!headers.length) return [];
              return [...table.querySelectorAll('tbody tr')].filter(r=>r.querySelectorAll('td').length>=headers.length).map(r=>({
                attrs:Object.fromEntries([...r.attributes].filter(a=>a.name.startsWith('data-')).map(a=>[a.name,a.value])),
                fields:Object.fromEntries([...r.querySelectorAll('td')].map((c,i)=>[headers[i],c.innerText.trim()])),
                thumbnail:r.querySelector('img')?.src || '',
                links:[...r.querySelectorAll('a[href]')].map(a=>a.href)
              }));
            }''')
            if not raw:
                raise ValueError('Inventory table schema unavailable')
            if page_index == 0:
                self.report('extract_metadata', expected_pages=(total+len(raw)-1)//len(raw))
            for row_index, row in enumerate(raw):
                self.require_remote_allowed()
                asset_id = stable_id(row)
                image = table.locator('tbody tr').nth(row_index).locator('img').first
                if await image.count() and await image.is_visible():
                    try:
                        data = await image.screenshot(type='jpeg', quality=65, timeout=5000)
                        row['thumbnail'] = 'data:image/jpeg;base64,' + base64.b64encode(data).decode()
                    except Exception:
                        pass
                if asset_id in seen:
                    raise ValueError('Repeated asset ID or page; cached inventory preserved')
                seen.add(asset_id)
                f = row['fields']
                keywords = [x.strip() for x in re.split(r'[;,]', f.get('keywords', '')) if x.strip()]
                filename = f.get('filename') or f.get('file')
                if not filename:
                    raise ValueError('Inventory row has no filename')
                fingerprint = hashlib.sha256(json.dumps(f, sort_keys=True).encode()).hexdigest()
                details = self.store.cached_details(asset_id, fingerprint)
                if details is None:
                    details = await self.capture_details(table, row_index, filename)
                    details['observed_at'] = datetime.now(timezone.utc).isoformat()
                    if details.get('fields'): self.store.cache_details(asset_id, fingerprint, details)
                detail_fields = details.get('fields', {})
                if detail_fields.get('keywords'):
                    keywords = [x.strip() for x in re.split(r'[;,]', detail_fields['keywords']) if x.strip()]
                videos.append(Video(id=asset_id, filename=filename, collection=collection,
                    title=f.get('title', ''), description=f.get('description', ''),
                    keywords=keywords,
                    status=f.get('status', ''), batch=f.get('batchname', ''), thumbnail_url=row['thumbnail'], metadata={**f, '_detail_links': row['links'], 'details': details}))
                self.report('extract_metadata', page=page_index+1, records_discovered=len(videos))
            self.report('extract_metadata', pages_retrieved=page_index+1, page=page_index+1, records_discovered=len(videos), expected_pages=self.progress.get('expected_pages'))
            if len(videos) >= total:
                break
            previous = await table.inner_text()
            # ng-zorro renders next as a labelled list item containing an icon.
            next_button = self.page.locator(config['next']) if config.get('next') else self.page.locator('li.ant-pagination-next[title="Next Page"]').first
            if not await next_button.count():
                next_button = self.page.get_by_role('button', name=re.compile(r'^(?:Next|›|>|»)$', re.I))
            if not await next_button.count():
                next_button = self.page.get_by_role('link', name=re.compile(r'^(?:Next|›|>|»)$', re.I))
            if not await next_button.count():
                raise ValueError('Next-page control unavailable before the expected inventory total')
            label = ' '.join([await next_button.first.inner_text(), await next_button.first.get_attribute('aria-label') or '', await next_button.first.get_attribute('title') or '']).strip()
            if not re.fullmatch(r'(?:Next(?:\s+page)?|[›>»])(?:\s+(?:Next(?:\s+page)?|[›>»]))?', label, re.I):
                raise ValueError('Pagination control is not visibly labeled Next; refusing an unknown action')
            self.require_remote_allowed()
            await next_button.first.click()
            await self.page.wait_for_function('(old) => [...document.querySelectorAll("table")].some(t => /File\\s*Name/i.test(t.innerText) && t.innerText !== old)', arg=previous)
            await self.page.wait_for_timeout(300)
        return Snapshot(source='authenticated BlackBox portal capture', observed_at=datetime.now(timezone.utc),
                        collection=collection, expected_total=total, videos=videos)

    async def dashboard_earnings(self):
        # Values only when visibly associated with a named account total. Per-asset earnings
        # are retained in row metadata when present; never distribute account revenue to assets.
        await self.page.wait_for_function("() => /Total revenue to date\\s*\\$\\s*[\\d,]+\\.\\d{2}/i.test(document.body.innerText)")
        text = await self.page.locator('body').inner_text()
        earnings = {}
        for key, label in [('lifetime_usd', 'Total revenue to date'), ('month_usd', 'Revenue this month'),
                           ('referral_lifetime_usd', 'Referral revenue to date')]:
            match = re.search(re.escape(label) + r'\s*\$\s*([\d,]+\.\d{2})', text, re.I)
            if match: earnings[key] = match[1].replace(',', '')
        return earnings or None

    async def synchronize(self, summary_only=False):
        if not self.enabled or self._sync_active or self.lock.locked() or self.cooldown_active():
            return self.status()
        if summary_only and (not self.auto_sync or self.policy().get('suspended_reason')):
            return self.status()
        if self.policy().get('suspended_reason') in ('authentication_required', 'access_restricted', 'disconnected'):
            return self.status()
        self._blocked_reason = None
        self._sync_active = True
        self._request_count = 0
        self.started = time.monotonic()
        self.progress = {'pages_retrieved': 0, 'records_discovered': 0, 'expected_count': None}
        try:
            async with self.lock:
                self.save_policy(next_sync_at=time.time()+self.sync_interval, suspended_reason=None, retry_after=0)
                self.report('verify_session')
                if not await self.verify_locked():
                    return self.status()
                self.set_state('synchronizing', 'Refreshing account totals' if summary_only else 'Reading portal pages; previous inventory remains available')
                self.report('retrieve_earnings')
                earnings = await self.dashboard_earnings()
                self.require_remote_allowed()
                if summary_only:
                    stamp = datetime.now(timezone.utc).isoformat()
                    if not earnings:
                        raise ValueError('No verified account totals; saved data preserved')
                    self.store.update_portal_earnings(earnings, stamp)
                    self.save_policy(last_summary_success=stamp)
                    self.report('complete')
                    self.set_state('authenticated', 'Account totals refreshed; saved portfolio unchanged')
                    return self.status()
                config = json.loads(self.config_path.read_text()) if self.config_path.exists() else {}
                captures = []
                # Capture every collection before committing either, preserving data on auth/network failure.
                for collection in ('submitted', 'workspace'):
                    self.report('discover_content', collection=collection, page=None)
                    self.require_remote_allowed()
                    await self.page.goto(PORTAL + '/dashboard', wait_until='domcontentloaded')
                    self.require_remote_allowed()
                    captures.append(await self.capture_collection(collection, config.get(collection, {})))
                captures[0].earnings = earnings
                self.report('reconcile_inventory')
                self.require_remote_allowed()
                self.store.sync_batch(captures)
                self.report('complete')
                self.last_success = datetime.now(timezone.utc).isoformat()
                self.set_state('authenticated', 'Inventory synchronized successfully, including every captured page')
        except Exception as exc:
            logger.exception('sync_failed stage=%s exception=%s', self.progress.get('stage'), type(exc).__name__)
            if not self.policy().get('suspended_reason'):
                self.suspend('synchronization_failed')
            failed_stage = self.progress.get('stage')
            reason = str(exc) if isinstance(exc, ValueError) else ('BlackBox did not finish loading in time' if type(exc).__name__ == 'TimeoutError' else type(exc).__name__)
            self.report('failed', failed_stage=failed_stage, failure_reason=reason)
            if self.page and re.search(r'/auth/|/login', urlparse(self.page.url).path, re.I):
                self.set_state('expired', 'BlackBox session expired; sign in again. Previous inventory retained')
            else:
                self.set_state('error', 'Import stopped during ' + str(failed_stage).replace('_', ' ') + ': ' + reason + '. Your saved portfolio is preserved. Try again to resume a fresh import.', 'synchronization')
        finally:
            try:
                await self.close_browser()
            finally:
                self._sync_active = False
                self.save_policy(last_request_count=self._request_count)
        return self.status()

    def queue_sync(self):
        if (not self.enabled or self._sync_active or self.lock.locked() or (self.task and not self.task.done())
                or (self.login_task and not self.login_task.done())):
            return self.status()
        if self.cooldown_active() or self.policy().get('suspended_reason') in ('authentication_required', 'access_restricted', 'disconnected'):
            self.set_state('error', 'BlackBox synchronization paused; check Account settings before retrying.', 'synchronization')
            return self.status()
        self.set_state('synchronizing', 'Inventory synchronization queued')
        self.task = asyncio.create_task(self.synchronize())
        return self.status()
