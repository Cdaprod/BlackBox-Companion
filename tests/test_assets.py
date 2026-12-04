"""Reference boundary and concurrency checks; no production sources or model calls."""
import asyncio
import json
import os
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from bridge.assets import Runtime, install
from bridge.inventory import Inventory

@pytest.fixture
def runtime(tmp_path,monkeypatch):
    monkeypatch.setenv('MEDIA_SOURCE_ROOTS',json.dumps({'local':str(tmp_path/'media')}))
    (tmp_path/'media').mkdir()
    (tmp_path/'media'/'clip.mp4').write_bytes(b'0123456789')
    return Runtime(Inventory(str(tmp_path/'catalog.sqlite3')))

def test_reference_revision_and_source_boundary(runtime,tmp_path):
    a=runtime.register('local','clip.mp4')
    assert runtime.register('local','clip.mp4')['asset_id']==a['asset_id']
    assert a['size_bytes']==10
    (tmp_path/'secret.mp4').write_bytes(b'secret')
    with pytest.raises(ValueError): runtime.register('local','../secret.mp4')
    (tmp_path/'media'/'escape.mp4').symlink_to(tmp_path/'secret.mp4')
    with pytest.raises(ValueError): runtime.register('local','escape.mp4')
    (tmp_path/'media'/'clip.mp4').write_bytes(b'changed')
    current,_=runtime.resolve(a['asset_id'])
    assert current['revision']!=a['revision']
    (tmp_path/'media'/'clip.mp4').unlink()
    assert runtime.catalog()[0]['asset_id']==a['asset_id']
    with pytest.raises(OSError): runtime.resolve(a['asset_id'])

def test_cookie_boundary_ranges_and_no_media_copy(runtime,tmp_path):
    a=runtime.register('local','clip.mp4')
    app=FastAPI()
    def auth(req):
        from fastapi import HTTPException
        if req.headers.get('x-test-owner')!='yes': raise HTTPException(401)
    install(app,runtime,auth)
    client=TestClient(app)
    assert client.get('/api/assets').status_code==401
    headers={'x-test-owner':'yes'}
    endpoint='/api/assets/'+a['asset_id']+'/stream'
    r=client.get(endpoint,headers={**headers,'Range':'bytes=2-5'})
    assert r.status_code==206 and r.content==b'2345'
    assert r.headers['content-range']=='bytes 2-5/10'
    assert client.get(endpoint,headers={**headers,'Range':'bytes=-3'}).content==b'789'
    assert client.get(endpoint,headers={**headers,'Range':'bytes=10-'}).status_code==416
    assert client.get(endpoint,headers={**headers,'Range':'bytes=0-1,4-5'}).status_code==416
    assert runtime.metrics['source_bytes_streamed']==7
    assert sorted(p.name for p in (tmp_path/'media').iterdir())==['clip.mp4']

def test_atomic_job_coalescing_and_model_revision_identity(runtime,monkeypatch):
    a=runtime.register('local','clip.mp4')
    monkeypatch.setenv('OLLAMA_MODEL','local:test')
    monkeypatch.setattr(runtime,'ollama',lambda *args:{'models':[{'name':'local:test','digest':'one'}]})
    calls=[]
    async def fake_run(*args):
        calls.append(args[0]);await asyncio.sleep(.1)
    monkeypatch.setattr(runtime,'run',fake_run)
    async def run():
        jobs=await asyncio.gather(*(runtime.analyze(a['asset_id']) for _ in range(10)))
        await asyncio.sleep(.2)
        assert len({j['key'] for j in jobs})==1 and len(calls)==1
        assert runtime.metrics['duplicates_prevented']==9
        await runtime.close()
    asyncio.run(run())

def test_real_ffmpeg_frame_pipe_is_bounded(runtime,tmp_path):
    import shutil,subprocess
    if not shutil.which('ffmpeg'): pytest.skip('ffmpeg required')
    clip=tmp_path/'media'/'generated.mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','color=c=blue:s=3840x2160:r=1','-t','1','-c:v','libx264','-threads','1','-pix_fmt','yuv420p',str(clip)],check=True,timeout=60)
    async def read():
        frame=await runtime.pipe(['ffmpeg','-nostdin','-v','error','-threads','1','-i',str(clip),'-frames:v','1','-vf','scale=768:-2','-f','image2pipe','-c:v','mjpeg','pipe:1'],1_000_000)
        assert frame.startswith(b'\xff\xd8') and len(frame)<1_000_000
        with pytest.raises(ValueError): await runtime.pipe(['ffmpeg','-nostdin','-v','error','-i',str(clip),'-frames:v','1','-f','image2pipe','-c:v','mjpeg','pipe:1'],64)
    asyncio.run(read())
    assert sorted(p.name for p in (tmp_path/'media').iterdir())==['clip.mp4','generated.mp4']
