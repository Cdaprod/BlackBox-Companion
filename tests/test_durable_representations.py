import json
import os
import subprocess
import time

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.browser_previews import install as install_previews
from bridge.durable_representations import DurableRepresentations, CHUNK, identity
from test_acquisition_policy import setup
from test_native_agents import native


@pytest.fixture
def pilot(native,tmp_path):
    policy,agent,asset=setup(native)
    root=tmp_path/'durable';root.mkdir(mode=0o700)
    store=DurableRepresentations(native.r,root)
    return store,agent,asset,root


@pytest.fixture
def movie(tmp_path):
    path=tmp_path/'fixture.mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                    'testsrc2=size=160x90:rate=12','-t','10','-c:v','libx264',
                    '-pix_fmt','yuv420p','-movflags','+faststart',str(path)],check=True)
    return path.read_bytes()


def publish(store,agent,asset,data):
    assert store.nominate(asset,'r1')['state']=='pending'
    job=store.claim(agent);assert job['network_allowed'] is False
    token=job['token']
    store.prepare(agent,token)
    assert store.start(agent,token,len(data))['offset']==0
    for offset in range(0,len(data),CHUNK):
        assert store.chunk(agent,token,offset,data[offset:offset+CHUNK])==min(offset+CHUNK,len(data))
    assert store.finish(agent,token)['complete']
    store.release_buffer(agent,token)
    return token


def test_persist_restart_decode_range_and_no_source_acquisition(native,pilot,movie,monkeypatch):
    store,agent,asset,root=pilot
    publish(store,agent,asset,movie)
    restored=DurableRepresentations(native.r,root)
    assert restored.lookup(asset,'r1')[1]['size']==len(movie)
    assert restored.lookup(asset,'other') is None
    with native.r.db() as db:
        before=db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]
    monkeypatch.setenv('BLACKBOX_DURABLE_DIR',str(root))
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_previews(app,native,auth)
    with TestClient(app) as client:
        body={'asset_id':asset,'revision':'r1','start':0.,'profile':'standard'}
        assert client.post('/api/media/browser-previews',json=body).status_code==401
        response=client.post('/api/media/browser-previews',headers={'x-owner':'yes'},json=body)
        assert response.status_code==200,response.text
        state=response.json();assert state['durable_full'] and state['state']=='ready'
        assert 'cache_hit_ms' in state['timings_ms']
        url=state['url']
        assert client.get(url).status_code==401
        response=client.get(url,headers={'x-owner':'yes','range':'bytes=0-31'})
        assert response.status_code==206 and response.content==movie[:32]
        full=client.get(url,headers={'x-owner':'yes'});assert full.content==movie
        subprocess.run(['ffmpeg','-nostdin','-v','error','-i','pipe:0','-frames:v','1',
                        '-f','null','-'],input=full.content,check=True)
        client.delete('/api/media/browser-previews/'+state['session_id'],headers={'x-owner':'yes'})
        # MCP/native-style bounded representations are derived from the durable source.
        result=native.browser_previews.open(
            __import__('bridge.browser_previews',fromlist=['OpenPreview']).OpenPreview(
                asset_id=asset,revision='r1',start=2.,end=4.,profile='standard'),interactive=True)
        for _ in range(200):
            state=native.browser_previews.get(result['session_id'])
            if state.state!='preparing_proxy':break
            time.sleep(.05)
        assert state.state=='ready' and state.acquisition is None
        assert state.phase_times['source_acquisition_avoided_ms']==0
        native.browser_previews.remove(result['session_id'])
        native.retrieval.set_scope(asset,'private')
        with pytest.raises(HTTPException):
            from bridge.mcp_footage import FootageBrowser
            try:FootageBrowser(lambda:native.r).authorized(asset,'r1')
            except ValueError:raise HTTPException(403)
    native.browser_previews.cache.close()
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==before


def test_capacity_corruption_recovery_and_explicit_delete(native,pilot,movie):
    store,agent,asset,root=pilot
    store.ceiling=10
    store.nominate(asset,'r1');token=store.claim(agent)['token']
    with pytest.raises(HTTPException) as e:store.prepare(agent,token)
    assert e.value.status_code==507
    store.ceiling=20*1024**3
    store.prepare(agent,token);store.start(agent,token,len(movie));store.chunk(agent,token,0,movie[:20])
    restored=DurableRepresentations(native.r,root)
    assert not list(root.glob('.work-*'))
    assert restored.claim(agent) is None
    restored.release_buffer(agent,token)
    restored.nominate(asset,'r1');token=restored.claim(agent)['token']
    restored.prepare(agent,token);restored.start(agent,token,30);restored.chunk(agent,token,0,b'x'*30)
    with pytest.raises(HTTPException):restored.finish(agent,token)
    assert not restored.lookup(asset,'r1') and not list(root.glob('.work-*'))
    restored.release_buffer(agent,token)
    publish(restored,agent,asset,movie)
    path=restored.lookup(asset,'r1')[0]
    with path.open('r+b') as f:f.seek(20);f.write(b'broken')
    assert restored.lookup(asset,'r1') is None
    assert restored.delete(asset,'r1')['deleted']
    assert not (root/identity(asset,'r1')).exists()


def test_grant_owner_revision_and_pilot_bound(native,pilot):
    store,agent,asset,root=pilot
    store.nominate(asset,'r1');token=store.claim(agent)['token']
    with pytest.raises(HTTPException):store.start('other-agent',token,100)
    with native.r.db() as db:db.execute('UPDATE media_assets SET revision=? WHERE id=?',('r2',asset))
    with pytest.raises(HTTPException):store.start(agent,token,100)
    assert store.lookup(asset,'r1') is None


def test_forward_only_after_pilot_and_discovery_watermark(native,pilot,movie):
    from bridge.browser_previews import BrowserPreviews
    store,agent,asset,root=pilot
    native.browser_previews=BrowserPreviews(native.r,native)
    new='b'*64
    with native.r.db() as db:
        db.execute("""INSERT INTO media_assets(id,source,locator,filename,revision,size)
                      VALUES(?,'apple_photos','new-local','new.mov','r1',1)""",(new,))
        original=db.execute('SELECT payload FROM native_assets WHERE asset_id=? AND agent_id=?',(asset,agent)).fetchone()[0]
        meta=json.loads(original);meta['local_identifier']='new-local'
        db.execute('INSERT INTO native_assets VALUES(?,?,?,?)',(new,agent,'new-local',json.dumps(meta)))
        payload={'asset_id':new,'revision':'r1','duration':10.,'local_identifier':'new-local',
                 'purpose':'perception','sampling':{'network_access':False}}
        db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',('new-job',new,'r1','completed',time.time(),None,None))
        db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',('new-job',agent,json.dumps(payload),time.time()+180))
    assert store.indexed_source(agent,'new-job')==(new,'r1',10.)
    assert store.claim_indexed(agent,new,'r1','new-job') is None
    publish(store,agent,asset,movie)
    token=store.claim_indexed(agent,new,'r1','new-job')
    assert token and store.grant(agent,token)==(new,'r1')
    with native.r.db() as db:
        db.execute("UPDATE media_analysis SET state='cancelled' WHERE key='new-job'")
    with pytest.raises(HTTPException):store.grant(agent,token)
    native.browser_previews.cache.close()

def test_existing_indexed_source_reuse_requires_local_policy_and_access(native,pilot,monkeypatch):
    from bridge.browser_previews import BrowserPreviews
    store,agent,asset,_=pilot
    native.browser_previews=BrowserPreviews(native.r,native)
    with native.r.db() as db:
        local=db.execute("SELECT local_id FROM native_assets WHERE asset_id=? AND agent_id=?",(asset,agent)).fetchone()[0]
        payload={'asset_id':asset,'revision':'r1','duration':10.,'local_identifier':local,
                 'purpose':'perception','sampling':{'network_access':False}}
        db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',('existing-job',asset,'r1','completed',time.time(),None,None))
        db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',('existing-job',agent,json.dumps(payload),time.time()+180))
    monkeypatch.setenv('BLACKBOX_LOCAL_MATERIALIZATION','1')
    with native.r.db() as db:db.execute('UPDATE durable_local_control SET enabled=1 WHERE id=1')
    native.retrieval.set_scope(asset,'private')
    assert store.claim_indexed(agent,asset,'r1','existing-job') is None
    native.retrieval.set_scope(asset,'personal')
    token=store.claim_indexed(agent,asset,'r1','existing-job')
    assert token and store.grant(agent,token)==(asset,'r1')
    assert store.claim_indexed(agent,asset,'r1','existing-job') is None
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
    native.browser_previews.cache.close()


def test_local_pilot_is_bounded_and_never_uses_indexed_cloud_grants(native,pilot):
    store,agent,asset,_=pilot
    with native.r.db() as db:
        db.execute('INSERT INTO source_local_observations VALUES(?,?,?,?)',(agent,asset,'r1',time.time()))
    with pytest.raises(HTTPException):store.enqueue_local_pilot(4)
    assert store.enqueue_local_pilot(3)['queued']==1
    assert store.enqueue_local_pilot(3)['queued']==0
    assert store.claim_indexed(agent,asset,'r1','unrelated-job') is None
    job=store.claim(agent)
    assert job['network_allowed'] is False
    assert store.claim(agent) is None
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
        assert db.execute("SELECT kind FROM durable_pilot WHERE asset=?",(asset,)).fetchone()[0]=='local'


def test_mcp_can_read_complete_durable_without_prior_window(native,pilot,movie,monkeypatch):
    import asyncio
    from bridge.mcp_footage import FootageBrowser,MAX_BYTES,CHUNK as MCP_CHUNK
    store,agent,asset,root=pilot
    publish(store,agent,asset,movie)
    native.retrieval.set_scope(asset,'personal')
    monkeypatch.setattr(native.r,'native',native,raising=False)
    monkeypatch.setenv('BLACKBOX_DURABLE_DIR',str(root))
    app=FastAPI()
    install_previews(app,native,lambda req: None)
    browser=FootageBrowser(lambda:native.r)
    def forbidden(*args,**kwargs):raise AssertionError('No source acquisition or encoding allowed')
    monkeypatch.setattr(native.browser_previews.encoder,'encode',forbidden)
    with native.r.db() as db:
        before=db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]
    result=asyncio.run(browser.open(asset,'r1',0,'standard',cache_only=True))
    assert result['state']=='ready' and result['cache_state']=='durable'
    key=result['session_id'];parts=[]
    for offset in range(0,len(movie),MCP_CHUNK):
        info,data=browser.chunk(key,offset);parts.append(data)
    assert b''.join(parts)==movie
    native.retrieval.set_scope(asset,'private')
    with pytest.raises(ValueError):browser.chunk(key,0)
    browser.close(key);native.browser_previews.cache.close()
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==before


def test_full_durable_http_range_and_head(native,pilot,movie,monkeypatch):
    store,agent,asset,root=pilot
    publish(store,agent,asset,movie)
    monkeypatch.setenv('BLACKBOX_DURABLE_DIR',str(root))
    app=FastAPI()
    install_previews(app,native,lambda req: None)
    with TestClient(app) as client:
        url=f'/api/media/durable/{asset}/video?revision=r1'
        response=client.get(url,headers={'Range':'bytes=0-15'})
        assert response.status_code==206 and response.content==movie[:16]
        assert response.headers['content-range']==f'bytes 0-15/{len(movie)}'
        head=client.head(url)
        assert head.status_code==200 and int(head.headers['content-length'])==len(movie)
        assert not head.content
        assert client.get(url.replace('r1','stale')).status_code==404
    native.browser_previews.cache.close()


def test_durable_prefix_background_reuses_source_without_acquisition(native,pilot,movie,monkeypatch):
    import bridge.browser_previews as previews
    store,agent,asset,root=pilot
    monkeypatch.setattr(native.r,'native',native,raising=False)
    native.retrieval.set_scope(asset,'personal')
    broker=previews.BrowserPreviews(native.r,native)
    native.browser_previews=broker;broker.durable=store
    monkeypatch.setattr(previews,'PROXY_WINDOW',5)
    calls=[]
    def encode(fd,profile,start,duration,cancel,timing=None,*,background=False):
        calls.append((type(fd) is int,profile,start,duration,background))
        return movie
    monkeypatch.setattr(broker.encoder,'encode',encode)
    publish(store,agent,asset,movie)
    key=previews.representation_key(asset,'r1',0,5,'standard')
    for _ in range(200):
        hit=broker.cache.acquire(key)
        if hit:break
        time.sleep(.01)
    assert hit
    broker.cache.release(key)
    assert calls==[(True,'standard',0,5,True)]
    for _ in range(200):
        if broker.indexed_preview_slot.acquire(blocking=False):
            broker.indexed_preview_slot.release();break
        time.sleep(.01)
    assert broker.schedule_durable_prefix(asset,'r1')
    for _ in range(200):
        if broker.indexed_preview_slot.acquire(blocking=False):
            broker.indexed_preview_slot.release();break
        time.sleep(.01)
    assert len(calls)==1
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
    broker.cache.close()


def test_full_range_native_export_is_normalized_before_publication(native,pilot,tmp_path):
    from bridge.durable_representations import inspect_video
    store,agent,asset,root=pilot
    source=tmp_path/'full-range.mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                    'testsrc2=size=160x90:rate=12','-t','10',
                    '-vf','scale=in_range=tv:out_range=pc,format=yuvj420p',
                    '-c:v','libx264','-color_range','pc','-movflags','+faststart',str(source)],check=True)
    info=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(source)]))
    assert info['streams'][0]['pix_fmt']=='yuvj420p'
    with pytest.raises(ValueError):inspect_video(source,10.)
    token=publish(store,agent,asset,source.read_bytes())
    path,meta=store.lookup(asset,'r1')
    assert inspect_video(path,10.)==pytest.approx(10.,abs=.5)
    assert meta['size']==path.stat().st_size
    assert not list(root.glob('.work-*'))
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0


def test_normalization_failure_preserves_input_and_removes_owned_scratch(tmp_path,monkeypatch):
    import bridge.durable_representations as durable
    source=tmp_path/'full-range.mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                    'testsrc2=size=160x90:rate=12','-t','1',
                    '-vf','scale=in_range=tv:out_range=pc,format=yuvj420p',
                    '-c:v','libx264','-color_range','pc','-movflags','+faststart',str(source)],check=True)
    original=source.read_bytes()
    run=durable.subprocess.run
    def fail_encode(argv,**kwargs):
        if argv[0]=='ffmpeg':raise subprocess.CalledProcessError(1,argv)
        return run(argv,**kwargs)
    monkeypatch.setattr(durable.subprocess,'run',fail_encode)
    with pytest.raises(ValueError):durable.normalize_full_range(source,1.)
    assert source.read_bytes()==original
    assert not (tmp_path/'.normalized.mp4').exists()


def test_queue_consumer_does_not_enable_automatic_scan(native,pilot,monkeypatch):
    store,agent,asset,root=pilot
    monkeypatch.delenv('BLACKBOX_LOCAL_MATERIALIZATION',raising=False)
    monkeypatch.delenv('BLACKBOX_LOCAL_QUEUE_CONSUMER',raising=False)
    native.retrieval.set_scope(asset,'personal')
    with native.r.db() as db:
        db.execute("INSERT INTO durable_pilot(asset,revision,state,agent,kind) VALUES(?,?,'pending',?,'local_queue')",
                   (asset,'r1',agent))
    assert store.claim(agent) is None
    monkeypatch.setenv('BLACKBOX_LOCAL_QUEUE_CONSUMER','1')
    job=store.claim(agent)
    assert job and job['network_allowed'] is False
    assert store.queue_next_local(agent)==0
    with native.r.db() as db:
        assert db.execute('SELECT enabled FROM durable_local_control WHERE id=1').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM durable_local_scan').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0


def test_cloud_outcome_requires_matching_active_local_queue(native,pilot,monkeypatch):
    store,agent,asset,root=pilot
    native.retrieval.set_scope(asset,'personal')
    with native.r.db() as db:
        db.execute("INSERT INTO durable_pilot(asset,revision,state,agent,kind) VALUES(?,?,'pending',?,'local_queue')",
                   (asset,'r1',agent))
    monkeypatch.setenv('BLACKBOX_LOCAL_QUEUE_CONSUMER','1')
    job=store.claim(agent)
    token=job['token']
    store.abort('other-agent',token,cloud_only=True)
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM durable_local_outcomes').fetchone()[0]==0
    store.abort(agent,token,cloud_only=True)
    with native.r.db() as db:
        row=db.execute('SELECT agent,asset,revision,reason FROM durable_local_outcomes WHERE token=?',(token,)).fetchone()
        assert tuple(row)==(agent,asset,'r1','cloud_only')
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0



def test_abort_accepts_empty_native_body_without_claiming_cloud(native,pilot,monkeypatch):
    from bridge.durable_representations import install
    store,agent,asset,root=pilot
    native.retrieval.set_scope(asset,'personal')
    monkeypatch.setenv('BLACKBOX_DURABLE_DIR',str(root))
    monkeypatch.setenv('BLACKBOX_LOCAL_QUEUE_CONSUMER','1')
    monkeypatch.setattr(native,'authenticate',lambda req:agent)
    app=FastAPI()
    install(app,native,lambda req:None)
    with native.r.db() as db:
        db.execute("INSERT INTO durable_pilot(asset,revision,state,agent,kind) VALUES(?,?,'pending',?,'local_queue')",
                   (asset,'r1',agent))
    job=native.durable.claim(agent)
    with TestClient(app) as client:
        route='/api/media/agent/durable/'+job['token']+'/abort'
        assert client.post(route,json={'reason':'invented'}).status_code==422
        assert client.post(route,json={}).status_code==200
    with native.r.db() as db:
        assert db.execute("SELECT state FROM durable_pilot WHERE token=?",(job['token'],)).fetchone()[0]=='failed'
        assert db.execute("SELECT count(*) FROM durable_local_outcomes").fetchone()[0]==0
