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
