"""Exercise production middleware with explicit HTTP origin in a fresh process."""
import os
import subprocess
import sys
from pathlib import Path


def test_browser_mcp_preflight(tmp_path):
    env = dict(os.environ, CORS_ORIGINS='http://192.168.0.10:50061', MCP_ALLOWED_ORIGINS='http://192.168.0.10:50061', BRIDGE_TOKEN='test-'+'x'*32, INVENTORY_DB=str(tmp_path/'inventory.sqlite3'), UPLOAD_SPOOL_DIR=str(tmp_path/'spool'))
    script = '''
from fastapi.testclient import TestClient
from server import app
client = TestClient(app)
for origin, expected in [('http://192.168.0.10:50061',200), ('http://192.168.0.10:50062',400), ('null',400)]:
    r=client.options('/mcp',headers={'Origin':origin,'Access-Control-Request-Method':'POST','Access-Control-Request-Headers':'authorization,content-type,mcp-session-id,mcp-protocol-version'})
    assert r.status_code==expected, (origin,r.status_code,r.text)
    assert r.headers.get('access-control-allow-origin')==(origin if expected==200 else None)
r=client.get('/api/health',headers={'Origin':'http://192.168.0.10:50061'})
assert 'mcp-session-id' in r.headers['access-control-expose-headers'].lower()
assert 'mcp-protocol-version' in r.headers['access-control-expose-headers'].lower()
assert 'access-control-allow-credentials' not in r.headers
'''
    subprocess.run([sys.executable,'-c',script],cwd=Path(__file__).resolve().parents[1]/'bridge',env=env,check=True)


def test_browser_mcp_negotiation(tmp_path):
    env = dict(os.environ, CORS_ORIGINS='https://companion.test',
               MCP_ALLOWED_ORIGINS='https://companion.test', MCP_ALLOWED_HOSTS='companion.test',
               BRIDGE_TOKEN='qualification-' + 'x'*32, INVENTORY_DB=str(tmp_path/'inventory.sqlite3'),
               UPLOAD_SPOOL_DIR=str(tmp_path/'spool'))
    script = '''
from contextlib import asynccontextmanager
from unittest.mock import patch
from fastapi.testclient import TestClient
from server import app
from companion import mcp, read_mcp, native
@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run(), read_mcp.session_manager.run():
        yield
app.router.lifespan_context = lifespan
headers = {'Origin':'https://companion.test', 'Authorization':'Bearer qualification-'+'x'*32,
           'Accept':'application/json, text/event-stream'}
with TestClient(app, base_url='https://companion.test') as client:
    def call(method, params, ident=1, extra=None):
        return client.post('/mcp/', headers={**headers, **(extra or {})},
                           json={'jsonrpc':'2.0','id':ident,'method':method,'params':params})
    r = call('initialize', {'protocolVersion':'2025-03-26','capabilities':{},
                           'clientInfo':{'name':'qualification','version':'1'}})
    assert r.status_code == 200, r.text
    version = {'MCP-Protocol-Version':r.json()['result']['protocolVersion']}
    r = call('tools/list', {}, 2, version)
    assert r.status_code == 200 and any(t['name']=='search_segments' for t in r.json()['result']['tools'])
    r = call('tools/call', {'name':'search_videos','arguments':{'query':'qualification'}}, 3, version)
    assert r.status_code == 200 and not r.json()['result'].get('isError'), r.text
    with patch.object(native, 'search', return_value={'matches': []}):
        r = call('tools/call', {'name':'search_segments','arguments':{'query':'qualification'}}, 4, version)
        assert r.status_code == 200 and not r.json()['result'].get('isError'), r.text
    assert call('initialize', {}, extra={'Origin':'https://untrusted.test'}).status_code == 403
    assert call('initialize', {}, extra={'Authorization':'Bearer wrong'}).status_code == 401
'''
    subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[1]/'bridge',
                   env=env, check=True)
