"""Qualification of private proxy reuse. All media and ledgers are temporary fixtures."""
import json
import subprocess
import time
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bridge.browser_previews import BrowserPreviews, OpenPreview, install
from bridge.media_representations import PreviewCache, representation_key
from bridge.qoe import aggregate, reduce_events
from bridge.qoe_routes import server_stages
from test_native_agents import native
from test_acquisition_policy import setup, configure


def test_persistent_cache_restart_integrity_and_atomic_failure(tmp_path, monkeypatch):
    directory=tmp_path/'proxies'
    key=representation_key('a'*64,'r1',0,10,'standard')
    cache=PreviewCache(directory=directory,ttl=86400,budget=65536)
    assert cache.put(key,b'proxy contents'*30,10,10,regeneration_ms=20,source_availability='acquired')
    assert cache.bytes<=cache.budget
    cache.close()
    restored=PreviewCache(directory=directory,ttl=86400,budget=65536)
    try:
        assert restored.acquire(key)
        assert restored.read_range(key,0,5)[0]==b'proxy'
        restored.release(key)
        assert restored.entries[key]['source_availability']=='acquired'
    finally:
        restored.close()
    other=representation_key('b'*64,'r1',0,10,'standard')
    cache=PreviewCache(directory=directory,ttl=86400,budget=65536)
    with monkeypatch.context() as patch:
        def interrupted(*args):raise OSError('simulated interrupted publication')
        patch.setattr('bridge.media_representations.os.replace',interrupted)
        assert not cache.put(other,b'unpublished'*30,10,10)
    assert not list(directory.glob('.writing-*'))
    cache.close()
    file=next(directory.glob('*.proxy'))
    with file.open('r+b') as stream:
        stream.seek(-1,2);stream.write(b'!')
    restored=PreviewCache(directory=directory,ttl=86400,budget=65536)
    try:
        assert restored.acquire(key) is None
        assert not list(directory.glob('*.proxy'))
    finally:
        restored.close()


def test_retention_uses_frequency_recency_and_source_cost():
    now=[0.]
    cache=PreviewCache(budget=12,ttl=100,clock=lambda:now[0])
    try:
        assert cache.put(('acquired',),b'aaaaaa',1,1,regeneration_ms=10,source_availability='acquired')
        assert cache.put(('local',),b'bbbbbb',1,1,regeneration_ms=10,source_availability='local')
        for _ in range(4):
            assert cache.acquire(('acquired',))
            cache.release(('acquired',))
        now[0]=10
        assert cache.put(('new',),b'cccccc',1,1,regeneration_ms=1)
        assert ('local',) not in cache.entries and ('acquired',) in cache.entries
        now[0]=101
        assert cache.acquire(('acquired',)) is None
    finally:
        cache.close()


def test_indexed_proxy_shares_active_grant_and_plays_at_hourly_limit(native,tmp_path):
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native,auth)
    policy,owner,asset=setup(native)
    configure(policy,max_per_hour=1)
    previews=native.browser_previews
    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        grant=policy.reserve(db,owner,asset,'r1','visual')
        assert grant
        key='index-fixture'
        payload={'asset_id':asset,'revision':'r1','duration':10.,'purpose':'perception',
                 'sampling':{'network_access':True},'acquisition':grant}
        db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',
                   (key,asset,'r1','running',time.time(),None,None))
        db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',
                   (key,owner,json.dumps(payload),time.time()+180))
    previews.claim(owner)
    opened=previews.open(OpenPreview(asset_id=asset,revision='r1',start=0.,profile='standard'),interactive=True)
    session=opened['session_id']
    assert previews.claim(owner)['job']['session_id']==session
    assert previews.network_required(owner,session)['state']=='waiting_indexed'
    assert previews.get(session).state=='waiting_indexed'
    other=previews.open(OpenPreview(asset_id=asset,revision='r1',start=0.,profile='standard'),interactive=True)['session_id']
    assert previews.get(other).state=='waiting_shared'
    assert previews.indexed_offer(owner,key)
    assert not previews.indexed_offer('another-owner',key)
    source=tmp_path/'synthetic.mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                    'testsrc2=size=160x90:rate=12','-t','10','-c:v','libx264',
                    '-pix_fmt','yuv420p',str(source)],check=True)
    assert previews.publish_indexed(owner,key,source.read_bytes())
    assert previews.get(other).state=='ready'
    assert previews.get(session).state=='ready'
    previews.remove(other)
    assert previews.get(session).acquisition is None
    assert previews.get(session).phase_times['source_acquisition_avoided_ms']==0
    previews.remove(session)
    policy.finish(owner,grant['id'],1234,'completed')
    with native.r.db() as db:
        assert policy.interactive_capacity(db)['reason']=='hourly_limit'
        before=db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]
    previews.cache.close()
    # Simulate bridge restart; the catalog and derived cache survive it.
    app=FastAPI()
    install(app,native,auth)
    reopened=native.browser_previews
    headers={'x-owner':'yes'}
    with TestClient(app) as client:
        body={'asset_id':asset,'revision':'r1','start':0.,'profile':'standard','cache_only':True}
        assert client.post('/api/media/browser-previews',json=body).status_code==401
        response=client.post('/api/media/browser-previews',headers=headers,json=body)
        assert response.status_code==200,response.text
        sid=response.json()['session_id']
        url='/api/media/browser-previews/'+sid+'/video'
        assert client.get(url,headers={**headers,'range':'bytes=0-31'}).status_code==206
        media=client.get(url,headers=headers)
        assert media.status_code==200
        subprocess.run(['ffmpeg','-nostdin','-v','error','-i','pipe:0','-f','null','-'],
                       input=media.content,check=True,stdout=subprocess.DEVNULL)
        assert client.get(url).status_code==401
        assert client.delete('/api/media/browser-previews/'+sid,headers=headers).status_code==200
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==before
    native.retrieval.set_scope(asset,'private')
    with pytest.raises(ValueError): 
        from bridge.mcp_footage import FootageBrowser
        FootageBrowser(lambda:native.r).authorized(asset,'r1')
    reopened.cache.close()


def test_indexed_publication_rejects_revoked_and_bad_input(native,monkeypatch):
    policy,owner,asset=setup(native)
    configure(policy)
    previews=BrowserPreviews(native.r,native)
    assert not previews.publish_indexed(owner,'missing',b'bad')
    assert not previews.indexed_offer(owner,'missing')
    assert previews.cache.bytes==0
    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        grant=policy.reserve(db,owner,asset,'r1','visual')
        assert grant
        key='revoked-index'
        payload={'asset_id':asset,'revision':'r1','duration':10.,'purpose':'perception',
                 'sampling':{'network_access':True},'acquisition':grant}
        db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',
                   (key,asset,'r1','running',time.time(),None,None))
        db.execute('INSERT INTO native_jobs VALUES(?,?,?,?)',
                   (key,owner,json.dumps(payload),time.time()+180))
    assert previews.indexed_offer(owner,key)
    def revoke_during_encode(*args,**kwargs):
        native.retrieval.set_scope(asset,'private')
        return b'encoded derivative'*4
    monkeypatch.setattr(previews.encoder,'encode',revoke_during_encode)
    assert not previews.publish_indexed(owner,key,bytes.fromhex('0000001866747970')+b'source'*8)
    assert not previews.indexed_offer(owner,key)
    assert previews.cache.bytes==0
    previews.cache.close()


def test_qoe_separates_original_bytes_and_proxy_transport():
    class Sink:
        def submit(self,events):self.events=events
    sink=Sink()
    server_stages(sink,'a'*32,'b'*64,{'cloud_acquisition_ms':100,'source_acquired_bytes':5000},
                  'standard','miss','cloud')
    assert any(e.source_bytes==5000 for e in sink.events)
    events=[e.model_dump() for e in sink.events]
    events.append({'sequence':90000,'kind':'transfer','bytes':1000})
    result=aggregate([reduce_events(events)])
    assert result['source_acquired_bytes']['p50']==5000
    assert result['transfer_bytes']['p50']==1000
    server_stages(sink,'a'*32,'b'*64,{},'standard','server','unknown')
    assert any(e.stage=='source_acquisition_avoided' for e in sink.events)
