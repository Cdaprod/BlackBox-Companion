"""Render the actual dashboard against an isolated, authenticated bridge.

This is not production or physical-device acceptance. No routes are mocked.
"""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

import pytest
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def create_app():
    # Invoked only in the isolated server process, with an empty credential
    # environment and temporary database and source root.
    from fastapi.responses import FileResponse
    from bridge.server import app
    from bridge.companion import assets, native
    from bridge.native_agents import Discovery

    assets.register('fixture', 'desktop.mp4')
    agent = native.pair('Isolated fixture')['agent_id']
    native.discover(agent, Discovery(assets=[dict(local_identifier='phone',
        cloud_identifier='fixture-phone', revision='r1', filename='phone.mov',
        duration=3, width=160, height=90)]))

    @app.get('/')
    def dashboard():
        # The production shell is public; all data APIs require sign-in.
        return FileResponse(ROOT / 'blackbox-portable-dashboard.html')

    return app


def test_authenticated_five_workspace_rendering(tmp_path):
    root = tmp_path / 'source'
    root.mkdir()
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
        'color=c=blue:s=160x90:r=12','-t','3','-c:v','libx264','-pix_fmt','yuv420p',
        str(root / 'desktop.mp4')], check=True, timeout=30)
    password, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    import json
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = {'PATH': os.environ['PATH'], 'HOME': str(tmp_path), 'PYTHONPATH': str(ROOT),
           'INVENTORY_DB': str(tmp_path / 'catalog.sqlite3'),
           'OPERATOR_AUTH_DB': str(tmp_path / 'operator.sqlite3'),
           'OPERATOR_PASSWORD': password, 'BRIDGE_TOKEN': token, 'COOKIE_SECURE': 'false',
           'MEDIA_SOURCE_ROOTS': json.dumps({'fixture':str(root)})}
    server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'test_authenticated_ingest:create_app',
        '--factory', '--app-dir', str(ROOT / 'tests'), '--host', '127.0.0.1', '--port', str(port),
        '--lifespan', 'off'], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and server.poll() is None:
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.2):
                    break
            except OSError:
                time.sleep(.1)
        else:
            pytest.fail('Isolated bridge did not start')
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), headless=True)
            context = browser.new_context(viewport={'width':390, 'height':844})
            url = f'http://127.0.0.1:{port}'
            assert context.request.get(url + '/api/assets').status == 401
            page = context.new_page()
            page.goto(url)
            page.get_by_label('Companion password', exact=True).fill(secrets.token_urlsafe(32))
            page.get_by_role('button', name='Sign in', exact=True).click()
            expect(page.get_by_text('Incorrect Companion password', exact=False)).to_be_visible()
            page.get_by_label('Companion password', exact=True).fill(password)
            page.get_by_role('button', name='Sign in', exact=True).click()
            expect(page.get_by_role('button', name='Open media library')).to_be_visible()
            catalog = context.request.get(url + '/api/media/library/index?media_type=video').json()['items']
            assert {a['source'] for a in catalog} == {'apple_photos','fixture'}
            clips = []
            for asset in catalog:
                response = context.request.post(url + '/api/media/clips', data={
                    'asset_id':asset['asset_id'], 'revision':asset['revision'],
                    'start':0, 'end':2, 'name':'Fixture selection'})
                assert response.status == 200
                clips.append(response.json()['clip_id'])
            response = context.request.post(url + '/api/media/compositions',
                data={'name':'Mixed fixture', 'selection_ids':clips})
            assert response.status == 200
            assert len(response.json()['content']['timeline']) == 2
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.get_by_role('button', name='Open media library').click()
            page.locator('[data-view="media-first"]').click()
            expect(page.get_by_role('heading', name='What are we making?')).to_be_visible()
            for workspace in ('Assets','Library','Projects','Portfolio','Home'):
                page.locator('.mf-app-nav').get_by_role('button', name=workspace, exact=True).click()
                expect(page.locator('#view-media-first')).to_be_visible()
                expect(page.locator('.mf-app-nav').get_by_role('button', name=workspace, exact=True)).to_have_attribute('aria-current', 'page')
            assert not errors
            context.close()
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
