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

    def report(self, stage, **details):
        self.progress.update(stage=stage, **details)
        self.progress['duration_seconds'] = round(time.monotonic() - self.started, 1) if hasattr(self, 'started') else 0
        logger.info('sync_progress %s', json.dumps(self.progress))

    def status(self):
        if not self.last_success:
            history = self.store.list(limit=1)['sync_history']
            if history:
                self.last_success = history[0]['synced_at']
        progress = dict(self.progress)
        if self.state == 'synchronizing' and hasattr(self, 'started'):
            progress['duration_seconds'] = round(time.monotonic() - self.started, 1)
            if progress.get('waiting_reason'):
                progress['retry_after_seconds'] = max(0, round(max(self.rate_limit_until, self.next_detail_at)-time.monotonic()))
        return {'state': self.state, 'message': self.message, 'enabled': self.enabled,
                'portal_connected': self.last_authenticated and self.state not in ('disconnected', 'expired', 'awaiting_login'),
                'last_success': self.last_success, 'browser_url': '/browser/vnc.html?autoconnect=1&resize=scale&path=browser/websockify',
                'session_private': True, 'production_inventory': True, 'error_kind': self.error_kind,
                'login_page_ready': self.login_page_ready, 'progress': progress}

    def set_state(self, state, message, error_kind=None):
        self.state, self.message = state, message
        self.error_kind = error_kind if state == 'error' else None

    async def start(self):
        if not self.enabled:
            return
        # Restore session automatically; task failure never prevents serving cached inventory.
        self.task = asyncio.create_task(self.restore())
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
        if self.context:
            await self.context.close()
        if self.playwright:
            await self.playwright.stop()
        if self.profile_guard:
            self.profile_guard.close()
            self.profile_guard = None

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
        self.page.on('response', self.observe_response)

    async def observe_response(self, response):
        # Retain transport diagnostics only: never headers, cookies, query strings,
        # or response bodies (the portal's inventory payload is opaque).
        if not remote_url(response.url) or not urlparse(response.url).path.startswith('/api/'):
            return
        retry_after = response.headers.get('retry-after', '')
        if response.status == 429:
            try: delay = max(1, int(retry_after))
            except ValueError: delay = 60
            self.rate_limit_until = max(self.rate_limit_until, time.monotonic() + delay)
            logger.warning('portal_rate_limit retry_after_seconds=%s', delay)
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
        return bool(re.search(r'total revenue to date|inventory and status of my own assets|submitted\s+content', text, re.I))

    async def verify_locked(self):
        await self.ensure_browser()
        await self.page.goto(PORTAL + '/dashboard', wait_until='domcontentloaded')
        try:
            await self.page.get_by_text(re.compile(r'total revenue to date|submitted\s+content|Username', re.I)).first.wait_for(timeout=15000)
        except Exception:
            pass
        if not await self.is_authenticated():
            self.set_state('expired' if self.last_authenticated or (self.profile / '.authenticated').exists() else 'awaiting_login',
                           'Sign in directly to BlackBox in the embedded browser, then Verify session')
            return False
        self.last_authenticated = True
        (self.profile / '.authenticated').touch(mode=0o600)
        self.set_state('authenticated', 'BlackBox session verified; inventory can be synchronized')
        return True

    async def restore(self):
        try:
            async with self.lock:
                valid = await self.verify_locked()
            if valid:
                await self.synchronize()
        except Exception as exc:
            if self.login_task and not self.login_task.done(): return
            self.set_state('error', 'BlackBox did not respond during connection recovery. Connect your account to retry; cached inventory is preserved.', 'connection')

    async def login(self):
        if not self.enabled:
            raise ValueError('Private account browser is not available')
        if self.login_task and not self.login_task.done():
            return self.status()
        self.login_page_ready = False
        self.set_state('awaiting_login', 'Opening BlackBox securely. Complete login in the private browser.')
        self.login_task = asyncio.create_task(self.open_login_page())
        return self.status()

    async def open_login_page(self):
        try:
            async with self.lock:
                await self.ensure_browser()
                self.set_state('awaiting_login', 'Complete BlackBox login in the private browser')
                await self.page.goto(PORTAL + '/auth/login?returnUrl=%2Fdashboard', wait_until='commit', timeout=15000)
        except Exception:
            if self.page and remote_url(self.page.url):
                self.set_state('awaiting_login', 'BlackBox is taking longer to load. Complete login in the private browser when it appears.')
            else:
                self.set_state('error', 'BlackBox could not be opened. Please reconnect; your saved portfolio is preserved.', 'connection')

    async def verify(self):
        async with self.lock:
            await self.verify_locked()
        return self.status()

    async def disconnect(self):
        async with self.lock:
            if self.context:
                await self.context.clear_cookies()
                # Clear portal-local session tokens as well as cookies through a fresh profile context.
                if remote_url(self.page.url):
                    await self.page.evaluate('localStorage.clear(); sessionStorage.clear()')
                await self.context.close()
                self.context = None
            (self.profile / '.authenticated').unlink(missing_ok=True)
            self.last_authenticated = False
            self.set_state('disconnected', 'BlackBox session disconnected; last successful inventory retained')
        return self.status()

    async def watch_authentication(self):
        while True:
            await asyncio.sleep(3)
            if self.state not in ('awaiting_login', 'expired') or self.lock.locked() or not self.page:
                continue
            try:
                # Observe the existing page; never navigate away while a person is typing.
                if remote_url(self.page.url) and re.search(r'/auth/|/login', urlparse(self.page.url).path, re.I):
                    self.login_page_ready = await self.page.locator('input[type=password]').count() > 0
                if await self.is_authenticated():
                    self.last_authenticated = True
                    (self.profile / '.authenticated').touch(mode=0o600)
                    self.set_state('authenticated', 'Account connected. Importing your portfolio…')
                    self.queue_sync()
            except Exception:
                pass

    async def schedule(self):
        interval = max(60, int(os.getenv('PORTAL_SYNC_INTERVAL_SECONDS', '3600')))
        while True:
            await asyncio.sleep(interval)
            if self.state == 'authenticated' and not self.lock.locked():
                await self.synchronize()

    async def navigate_collection(self, collection, config):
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
        if not await table.locator('tbody tr').nth(row_index).get_by_text('View', exact=True).count():
            return {}
        for attempt in range(3):
            delay = max(self.rate_limit_until, self.next_detail_at)-time.monotonic()
            if delay > 0:
                reason = 'BlackBox rate limit; waiting to retry' if self.rate_limit_until > time.monotonic() else 'Waiting before the next metadata request'
                self.report('extract_metadata', waiting_reason=reason, retry_after_seconds=round(delay))
                await asyncio.sleep(delay)
            self.report('extract_metadata', waiting_reason=None, retry_after_seconds=None)
            try:
                details = await self.capture_details_once(table, row_index, filename)
                self.next_detail_at = time.monotonic()+6
                return details
            except Exception:
                if self.rate_limit_until <= time.monotonic() or attempt == 2: raise
                self.next_detail_at = self.rate_limit_until
        raise ValueError('BlackBox metadata could not be retrieved after rate-limit recovery')

    async def capture_details_once(self, table, row_index, filename):
        row = table.locator('tbody tr').nth(row_index)
        view = row.get_by_text('View', exact=True)
        if not await view.count():
            return {}
        await view.click()
        detail = self.page.locator('app-footage-details')
        await detail.wait_for(state='visible')
        try:
            await self.page.wait_for_function("(name) => document.querySelector('app-footage-details input[name=originalFileName]')?.value === name", arg=filename)
            more = detail.get_by_text('Click to see metadata details.', exact=True)
            if not await detail.locator('textarea[name=keywords]').count():
                await more.wait_for(state='visible')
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

    async def synchronize(self):
        if self.lock.locked():
            return self.status()
        self.started = time.monotonic()
        self.progress = {'pages_retrieved': 0, 'records_discovered': 0, 'expected_count': None}
        try:
            async with self.lock:
                self.report('verify_session')
                if not await self.verify_locked():
                    return self.status()
                self.set_state('synchronizing', 'Reading all portal pages; previous inventory remains available')
                self.report('retrieve_earnings')
                earnings = await self.dashboard_earnings()
                config = json.loads(self.config_path.read_text()) if self.config_path.exists() else {}
                captures = []
                # Capture every collection before committing either, preserving data on auth/network failure.
                for collection in ('submitted', 'workspace'):
                    self.report('discover_content', collection=collection, page=None)
                    await self.page.goto(PORTAL + '/dashboard', wait_until='domcontentloaded')
                    captures.append(await self.capture_collection(collection, config.get(collection, {})))
                captures[0].earnings = earnings
                self.report('reconcile_inventory')
                self.store.sync_batch(captures)
                self.report('complete')
                self.last_success = datetime.now(timezone.utc).isoformat()
                self.set_state('authenticated', 'Inventory synchronized successfully, including every captured page')
        except Exception as exc:
            logger.exception('sync_failed stage=%s exception=%s', self.progress.get('stage'), type(exc).__name__)
            failed_stage = self.progress.get('stage')
            reason = str(exc) if isinstance(exc, ValueError) else ('BlackBox did not finish loading in time' if type(exc).__name__ == 'TimeoutError' else type(exc).__name__)
            self.report('failed', failed_stage=failed_stage, failure_reason=reason)
            if self.page and re.search(r'/auth/|/login', urlparse(self.page.url).path, re.I):
                self.set_state('expired', 'BlackBox session expired; sign in again. Previous inventory retained')
            else:
                self.set_state('error', 'Import stopped during ' + str(failed_stage).replace('_', ' ') + ': ' + reason + '. Your saved portfolio is preserved. Try again to resume a fresh import.', 'synchronization')
        return self.status()

    def queue_sync(self):
        if self.task and not self.task.done():
            return self.status()
        self.set_state('synchronizing', 'Inventory synchronization queued')
        self.task = asyncio.create_task(self.synchronize())
        return self.status()
