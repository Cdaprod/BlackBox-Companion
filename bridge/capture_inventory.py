"""Operator-run read-only capture of portal table pages; selectors must be verified.

Install Playwright separately, then run --help. Login happens directly in the local
browser; its private profile is never returned by HTTP/MCP or committed to Git.
"""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
try:
    from .inventory import Snapshot, Inventory
except ImportError:
    from inventory import Snapshot, Inventory


def capture(page, config):
    """Fail closed if IDs repeat, a page stalls, or expected rows are missing."""
    rows = []
    seen = set()
    if config['expected_total'] == 0:
        if not config.get('empty_state') or not page.locator(config['empty_state']).is_visible() or page.locator(config['rows']).count():
            raise ValueError('Empty collection requires a verified visible empty_state selector and no rows')
    for _ in range(config.get('max_pages', 100) if config['expected_total'] else 0):
        page.locator(config['rows']).first.wait_for(state='visible')
        current = []
        for row in page.locator(config['rows']).all():
            video_id = row.get_attribute(config['id_attribute'])
            if not video_id or video_id in seen:
                raise ValueError('Missing or repeated remote ID; check selectors/pagination')
            seen.add(video_id)
            item = {'id': video_id, 'collection': config['collection']}
            for field, selector in config['fields'].items():
                item[field] = row.locator(selector).inner_text().strip()
            if 'keywords' in item:
                item['keywords'] = [k.strip() for k in item['keywords'].split(';') if k.strip()]
            current.append(item)
        rows.extend(current)
        if len(rows) >= config['expected_total']:
            break
        next_button = page.locator(config['next'])
        if next_button.count() != 1 or not next_button.is_enabled() or next_button.get_attribute('aria-disabled') == 'true':
            raise ValueError('Pagination ended before expected total')
        old_id = current[0]['id']
        next_button.click()
        page.wait_for_function('''({selector, attr, previous}) => {
          const row = document.querySelector(selector);
          return row && row.getAttribute(attr) !== previous;
        }''', arg={'selector': config['rows'], 'attr': config['id_attribute'], 'previous': old_id})
    return Snapshot.model_validate({'source': 'operator-verified portal table capture',
        'observed_at': datetime.now(timezone.utc).isoformat(), 'collection': config['collection'],
        'expected_total': config['expected_total'], 'videos': rows})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, help='Local JSON with verified URL and table selectors (see README)')
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    target = urlparse(config['url'])
    if target.scheme != 'https' or target.hostname != 'portal.blackbox.global' or target.username or target.password:
        raise ValueError('Capture URL must be on https://portal.blackbox.global')
    # Restrict profile permissions before the browser writes cookies.
    os.umask(0o077)
    profile = Path('.blackbox/portal-profile').resolve()
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(profile), headless=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(config['url'])
            input('Log in directly in the browser, open the first unfiltered inventory page, then press Enter here: ')
            if urlparse(page.url).hostname != 'portal.blackbox.global':
                raise ValueError('Browser is no longer on the BlackBox portal')
            snapshot = capture(page, config)
            print(json.dumps(Inventory().sync(snapshot), indent=2))
        finally:
            context.close()


if __name__ == '__main__':
    main()
