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

def test_representation_availability_is_operation_specific(runtime):
    from bridge.apple_representations import choose_representation
    a=runtime.register('local','clip.mp4')
    fast=runtime.record_representation(a['asset_id'],'fast','preview-rev','verified',['play','sample_frames'],{'delivery_requested':'fastFormat','width':640})
    runtime.record_representation(a['asset_id'],'original','original-rev','disconnected',[],{})
    reps=runtime.get(a['asset_id'])['representations']
    assert choose_representation(reps,'analyze')['revision']=='preview-rev'
    assert choose_representation(reps,'preview')['kind']=='fast'
    with pytest.raises(ValueError):choose_representation(reps,'publish')
    with pytest.raises(ValueError):runtime.record_representation(a['asset_id'],'medium','r','verified',['play'],{'url':'secret'})


def test_experimental_icloud_range_no_original_fallback(monkeypatch):
    from bridge.apple_representations import ExperimentalICloudResolver
    class Asset:
        id='test-cloud-id'
        versions={'thumb':{'url':'https://media.icloud-content.com/reduced?token=private','width':640,'height':360},'original':{'url':'https://media.icloud-content.com/original'}}
    class Response:
        status_code=206
        headers={'Content-Range':'bytes 0-0/1234'}
        closed=False
        def __enter__(self):return self
        def __exit__(self,*args):self.closed=True
        def iter_content(self,chunk_size):yield b'x'
    class Session:
        response=Response()
        def get(self,url,**kwargs):
            assert '/reduced' in url and kwargs['stream'] and not kwargs['allow_redirects']
            assert kwargs['headers']['Range']=='bytes=0-0'
            return self.response
    with pytest.raises(ValueError):ExperimentalICloudResolver(Session())
    monkeypatch.setenv('EXPERIMENTAL_ICLOUD_WEB','true')
    session=Session();resolver=ExperimentalICloudResolver(session)
    assert resolver.resolve_preview(Asset())['range_probe_bytes']==1 and session.response.closed
    session.response.status_code=200
    with pytest.raises(ValueError):resolver.resolve_preview(Asset())
    assert session.response.closed
    with pytest.raises(ValueError):resolver.resolve_preview(Asset(),'medium')


def test_render_source_resolves_exact_registered_revision_without_copy(runtime,tmp_path):
    import shutil,subprocess
    from bridge.render_executor import probe
    if not shutil.which('ffmpeg'):pytest.skip('ffmpeg required')
    path=tmp_path/'media'/'generated.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=blue:s=160x90:r=30:d=1','-c:v','libx264','-threads','1',str(path)],check=True,timeout=30)
    asset=runtime.register('local',path.name)
    source={key:asset[key] for key in ('asset_id','revision')}
    assert runtime.resolve_render_source(source,lambda a,r:True)==path.resolve()
    assert probe(path)['streams'][0]['width']==160
    assert sorted(p.name for p in path.parent.iterdir())==['clip.mp4','generated.mp4']
    assert runtime.get(asset['asset_id'])['revision']==source['revision']
    for denied in (False,1,{'allowed':False}):
        with pytest.raises(PermissionError):runtime.resolve_render_source(source,lambda a,r:denied)
    with pytest.raises(ValueError):runtime.resolve_render_source(dict(source,locator=str(path)),lambda a,r:True)
    path.write_bytes(b'changed')
    with pytest.raises(ValueError):runtime.resolve_render_source(source,lambda a,r:True)
    assert runtime.get(asset['asset_id'])['revision']==source['revision']


def test_render_source_rechecks_source_grant_and_blocks_native_fallback(runtime,tmp_path,monkeypatch):
    asset=runtime.register('local','clip.mp4')
    source={key:asset[key] for key in ('asset_id','revision')}
    calls=iter([True,False])
    with pytest.raises(PermissionError):runtime.resolve_render_source(source,lambda a,r:next(calls))
    with runtime.db() as db:
        db.execute("UPDATE media_assets SET source='apple_photos' WHERE id=?",(asset['asset_id'],))
    def forbidden(*args):pytest.fail('Native source must not reach filesystem resolution')
    monkeypatch.setattr(runtime,'path',forbidden)
    with pytest.raises(ValueError):runtime.resolve_render_source(source,lambda a,r:True)


def test_render_source_rejects_file_change_during_final_grant(runtime,tmp_path):
    asset=runtime.register('local','clip.mp4')
    source={key:asset[key] for key in ('asset_id','revision')}
    calls=[]
    def authorize(a,r):
        calls.append((a,r))
        if len(calls)==2:(tmp_path/'media'/'clip.mp4').write_bytes(b'changed during grant')
        return True
    with pytest.raises(ValueError):runtime.resolve_render_source(source,authorize)
    assert runtime.get(asset['asset_id'])['revision']==source['revision']


def test_render_source_lease_validates_open_descriptor_and_closes(runtime,tmp_path,monkeypatch):
    path=tmp_path/'media'/'clip.mp4'
    asset=runtime.register('local',path.name)
    source={key:asset[key] for key in ('asset_id','revision')}
    with runtime.open_render_source(source,lambda a,r:True) as stream:
        assert stream.read()==b'0123456789'
        assert not stream.closed
    assert stream.closed
    original=runtime.resolve_render_source
    def replace_after_resolution(*args):
        resolved=original(*args)
        replacement=path.with_suffix('.new')
        replacement.write_bytes(b'not the registered source')
        replacement.replace(path)
        return resolved
    monkeypatch.setattr(runtime,'resolve_render_source',replace_after_resolution)
    with pytest.raises(ValueError):
        with runtime.open_render_source(source,lambda a,r:True):pytest.fail('Replacement was opened')


def test_render_source_lease_revalidates_and_releases_on_failure(runtime,tmp_path):
    path=tmp_path/'media'/'clip.mp4'
    asset=runtime.register('local',path.name)
    source={key:asset[key] for key in ('asset_id','revision')}
    grant={'allowed':True}
    with pytest.raises(PermissionError):
        with runtime.open_render_source(source,lambda a,r:grant['allowed']) as stream:
            grant['allowed']=False
    assert stream.closed
    with pytest.raises(ValueError):
        with runtime.open_render_source(source,lambda a,r:True) as stream:
            path.write_bytes(b'modified while leased')
    assert stream.closed
    assert runtime.get(asset['asset_id'])['revision']==source['revision']
    asset=runtime.register('local',path.name)
    source['revision']=asset['revision']
    with pytest.raises(RuntimeError,match='consumer failure'):
        with runtime.open_render_source(source,lambda a,r:True) as stream:
            raise RuntimeError('consumer failure')
    assert stream.closed
