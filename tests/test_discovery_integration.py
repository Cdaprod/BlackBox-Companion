"""Actual Runtime/NativeAgents/SQLite and authenticated production API tests."""
import json
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_native_agents import native, reference
from bridge.native_agents import VirtualClip
from bridge.production import install
from bridge.transcription import Transcription


def seed(native):
    agent=native.pair('Synthetic discovery')['agent_id']
    sources=[]
    for i in range(2):
        body=reference()
        body.assets[0].local_identifier='discovery'+str(i)
        body.assets[0].cloud_identifier='discovery'+str(i)
        asset=native.discover(agent,body)['assets'][0]['asset_id']
        clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Selected'))
        with native.r.db() as db:
            db.execute('INSERT INTO interval_suggestions VALUES(?,?,?,?,?)',(asset,asset,'r1',clip['clip_id'],json.dumps({'asset_id':asset,'revision':'r1','start':1,'end':7,'clip_id':clip['clip_id']})))
            for stamp in [2,5]:
                native.retrieval._write(db,'concepts:'+asset+str(stamp),asset,'r1','','L3','apple_photos',{'value':'Candidate concepts','level':'L3','start_seconds':stamp,'end_seconds':stamp,'candidates':[{'label':'machinery'},{'label':'fabrication'}]},None)
        sources.append((asset,clip['clip_id']))
    return sources


def test_persisted_discovery_real_runtime_api_cache_rotation_and_invalidation(native):
    sources=seed(native)
    production=native.production
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-test')!='owner':raise HTTPException(401)
    install(app,production,auth)
    with TestClient(app) as client:
        owner={'x-test':'owner'}
        assert client.get('/api/media/discoveries').status_code==401
        assert client.post('/api/media/discoveries/reconcile').status_code==401
        first=client.post('/api/media/discoveries/reconcile',headers=owner).json()
        assert first['inserted']==1,first
        plan=first['discoveries'][0];key=plan['opportunity_id']
        assert plan['scene_intervals']==[dict(s,start_us=1000000,end_us=7000000) for s in plan['sources']]
        # Presentation intervals are derived from the same validated selections,
        # without changing the persistent opportunity identity.
        from bridge.discovery_plans import identity
        assert identity({k:v for k,v in plan.items() if k not in ('opportunity_id','assets','scene_intervals')})==key
        assert not plan['render_authorized']
        assert client.post('/api/media/discoveries/reconcile',headers=owner).json()['inserted']==0
        with native.r.db() as db:db.execute('DELETE FROM media_relationships')
        assert client.get('/api/media/discoveries',headers=owner).json()['discoveries'][0]['opportunity_id']==key
        draft=client.post('/api/media/discoveries/'+key+'/draft',headers=owner)
        assert draft.status_code==200,draft.text
        value=draft.json()
        assert value['content']['duration']==12000000
        assert value['render_authorized'] is False
        assert value['media_written'] is False
        assert client.post('/api/media/discoveries/'+key+'/draft',headers=owner).json()['revision_id']==value['revision_id']
        with native.r.db() as db:
            db.execute('DELETE FROM retrieval_records WHERE id=?',('concepts:'+sources[0][0]+'2',))
        assert client.get('/api/media/discoveries',headers=owner).json()['discoveries']==[]
        assert client.post('/api/media/discoveries/'+key+'/draft',headers=owner).status_code==409
        with native.r.db() as db:assert db.execute('SELECT count(*) FROM discovery_plans').fetchone()[0]==1


def test_current_sampled_context_scope_and_stale_rejection(native):
    asset,clip=seed(native)[0]
    def write(key,left,right,text,coverage='sampled_frames'):
        with native.r.db() as db:
            native.retrieval._write(db,key,asset,'r1','','L0','apple_photos',{'value':text,'level':'L0','start_seconds':left,'end_seconds':right,'coverage':coverage},None)
    write('context-outside',8,9,'Outside')
    write('context-overlap',0,4,'An overlapping but not fully contained description.')
    write('context-meta',2,5,'Filename metadata','metadata_only')
    p=native.production
    assert p.interval_context(asset,'r1',1,7)['scope']=='overlapping_asset_context'
    write('context-contained',2,5,'A tool is visible.')
    result=p.interval_context(asset,'r1',1,7)
    assert result['description']=='A tool is visible.'
    assert result['scope']=='sampled_interval'
    assert result['publication_keywords']==[] and result['operator_verified'] is False
    assert p.interval_context(asset,'r2',1,7) is None


def test_partial_transcript_does_not_import_words_outside_trim():
    from types import SimpleNamespace
    service=object.__new__(Transcription)
    source={'asset_id':'a','revision':'r1'}
    service.production=SimpleNamespace(composition=lambda _: {'source_stale':False,'content':{'timeline':[{'source':source,'source_interval':{'start':1000000,'end':3000000},'timeline_start':0}]}})
    transcript={'state':'completed','revision':'r1','segments':[{'start_us':0,'end_us':4000000,'text':'before inside after'}]}
    service.get=lambda _:transcript
    assert service.composition_captions('revision')['cues']==[]
    transcript['words']=[{'start_us':0,'end_us':500000,'text':'before'},{'start_us':1500000,'end_us':2000000,'text':'inside'},{'start_us':3500000,'end_us':4000000,'text':'after'}]
    cue=service.composition_captions('revision')['cues'][0]
    assert cue['text']=='inside'
    assert cue['start_us']==500000 and cue['end_us']==1000000
    assert cue['provenance']=='machine_transcript'
