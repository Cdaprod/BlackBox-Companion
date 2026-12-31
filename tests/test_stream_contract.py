"""Owner-authenticated range contract; synthetic source only."""
import ast
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.assets import RangeFileResponse, Runtime, install
from bridge.inventory import Inventory

def test_network_response_correlation_and_unsatisfied_range(tmp_path):
    from fastapi import Request
    from fastapi.responses import FileResponse
    import re
    from bridge.browser_previews import PreviewDeliveryHeaders
    app=FastAPI()
    app.add_middleware(PreviewDeliveryHeaders)
    clip=tmp_path/'clip.mp4';clip.write_bytes(b'0123456789')
    @app.get('/api/media/browser-previews/video')
    def video(req:Request):
        req.state.net_trace_id='a'*32
        return FileResponse(clip,media_type='video/mp4')
    with TestClient(app) as client:
        response=client.get('/api/media/browser-previews/video',headers={'Range':'bytes=10-'})
        assert response.status_code==416
        assert response.headers['Content-Range']=='bytes */10'
        assert response.headers['X-BlackBox-Trace-ID']=='a'*32
        assert re.fullmatch('[0-9a-f]{32}',response.headers['X-Request-ID'])
        assert response.headers['Server-Timing'].startswith('app;dur=')
        second=client.get('/api/media/browser-previews/video',headers={'Range':'bytes=0-2'})
        assert second.status_code==206 and second.content==b'012'
        assert second.headers['X-Request-ID']!=response.headers['X-Request-ID']


class StreamContractTests(unittest.TestCase):
    def test_offload_is_capability_bound_and_closes_descriptor(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'clip.mp4'
            path.write_bytes(b'0123456789')
            runtime=Runtime(Inventory(str(Path(tmp)/'catalog.sqlite3')))
            async def run():
                messages=[]
                seen=[]
                async def send(event):
                    if event['type']=='http.response.zerocopysend':
                        source=event['file']
                        self.assertFalse(source.closed)
                        self.assertEqual((event['offset'],event['count']),(2,4))
                        source.seek(event['offset'])
                        seen.append(source.read(event['count']))
                    messages.append(event)
                async def receive():
                    return {'type':'http.disconnect'}
                response=RangeFileResponse(runtime,path,path.stat(),2,4,status_code=206,
                                           headers={'Content-Length':'4'})
                scope={'type':'http','path':'/api/assets/fixture/stream','asgi':{'spec_version':'2.4'},
                       'extensions':{'http.response.zerocopysend':{}}}
                # Load the exact production middleware class without initializing
                # the real bridge inventory, portal or MCP at import time.
                server=Path(__file__).resolve().parents[1]/'bridge/server.py'
                cls=next(x for x in ast.parse(server.read_text()).body
                         if isinstance(x,ast.ClassDef) and x.name=='PrivateResponseHeaders')
                namespace={}
                exec(compile(ast.Module(body=[cls],type_ignores=[]),str(server),'exec'),namespace)
                middleware=namespace['PrivateResponseHeaders']
                await middleware(response)(scope,receive,send)
                self.assertEqual(dict(messages[0]['headers'])[b'cache-control'],b'private, no-store')
                self.assertIn(b'Cookie',dict(messages[0]['headers'])[b'vary'])
                self.assertEqual(seen,[b'2345'])
                self.assertEqual([m['type'] for m in messages],
                                 ['http.response.start','http.response.zerocopysend'])
                self.assertTrue(messages[1]['file'].closed)
                self.assertEqual(runtime.metrics['source_bytes_offloaded'],4)
                self.assertEqual(runtime.metrics['source_bytes_streamed'],0)
                # Reject a changed descriptor before emitting a success status.
                old=path.stat()
                path.write_bytes(b'new')
                messages.clear()
                response=RangeFileResponse(runtime,path,old,0,4,status_code=206)
                await response(scope,receive,send)
                self.assertEqual(messages[0]['status'],409)
                self.assertEqual(runtime.metrics['source_bytes_offloaded'],4)
            asyncio.run(run())

    def test_revision_head_if_range_and_invalid_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); media=root/'media';media.mkdir()
            clip=media/'clip.mp4';clip.write_bytes(b'0123456789')
            with patch.dict(os.environ,{'MEDIA_SOURCE_ROOTS':json.dumps({'local':str(media)})}):
                runtime=Runtime(Inventory(str(root/'catalog.sqlite3')))
                a=runtime.register('local','clip.mp4')
                app=FastAPI()
                def auth(req):
                    if req.headers.get('x-test-owner')!='yes':raise HTTPException(401)
                install(app,runtime,auth)
                with TestClient(app) as client:
                    h={'x-test-owner':'yes'}
                    base='/api/assets/'+a['asset_id']
                    self.assertEqual(client.head(base+'/stream').status_code,401)
                    info=client.get(base+'/playback',headers=h).json()
                    url=info['url'];self.assertIn('revision='+a['revision'],url)
                    head=client.head(url,headers={**h,'Range':'bytes=2-4'})
                    self.assertEqual((head.status_code,head.content,head.headers['content-length']),(200,b'','10'))
                    self.assertEqual(runtime.metrics['source_bytes_streamed'],0)
                    etag=head.headers['etag']
                    r=client.get(url,headers={**h,'Range':'bytes=2-4','If-Range':etag})
                    self.assertEqual((r.status_code,r.content,r.headers['content-range']),(206,b'234','bytes 2-4/10'))
                    r=client.get(url,headers={**h,'Range':'bytes=2-4','If-Range':'"old"'})
                    self.assertEqual((r.status_code,r.content),(200,b'0123456789'))
                    for bad in ('bytes=+1-2','bytes=-0','bytes=10-','bytes=2-1','bytes=0-1,3-4'):
                        r=client.get(url,headers={**h,'Range':bad})
                        self.assertEqual(r.status_code,416)
                        self.assertEqual(r.headers['content-range'],'bytes */10')
                    self.assertEqual(client.get(url,headers={**h,'Range':'bytes=-3'}).content,b'789')
                    clip.write_bytes(b'new revision')
                    self.assertEqual(client.get(url,headers=h).status_code,409)
                    self.assertEqual(client.head(url,headers=h).status_code,409)
                    self.assertEqual(sorted(p.name for p in media.iterdir()),['clip.mp4'])

if __name__=='__main__':unittest.main()
