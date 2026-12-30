import json
import sqlite3
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.inventory import Inventory
from bridge.qoe import Event, QoEStore, aggregate, distribution, reduce_events, score, transition_allowed
from bridge.qoe_routes import install, server_stages

SESSION='a'*32
ASSET='b'*64
def event(seq,kind,**extra):
    return Event(session_id=SESSION,trace_id=SESSION,span_id='c'*16,sequence=seq,
        platform='web',asset_id=ASSET,kind=kind,monotonic_ms=seq*100,**extra)
def test_order_duplicates_privacy_and_presentation(tmp_path):
    store=QoEStore(Inventory(tmp_path/'inventory.sqlite3'))
    events=[event(0,'state',state='REQUESTED'),event(1,'state',state='PLAYING'),
            event(2,'first_frame',elapsed_ms=250,measurement='presented'),
            event(3,'state',state='BUFFERING'),event(4,'state',state='PLAYING'),
            event(5,'state',state='ENDED')]
    store.persist(list(reversed(events)))
    store.persist(events)
    s=store.session(SESSION)
    assert s['ttff_ms']==250 and s['buffer_count']==1 and s['buffer_ms']==100 and s['completed']
    with sqlite3.connect(tmp_path/'inventory.sqlite3') as db:
        payload=''.join(r[0] for r in db.execute('SELECT payload FROM qoe_events'))
        assert db.execute('SELECT count(*) FROM qoe_events').fetchone()[0]==6
    assert ASSET not in payload and SESSION not in payload
    assert store.summary()['summary']['ttff_ms']['n']==1

def test_denials_and_fallback_do_not_inflate_success():
    rows=[reduce_events([event(0,'terminal',outcome='denied').model_dump()]),
          reduce_events([event(0,'first_frame',elapsed_ms=100,measurement='ready').model_dump(),
                         event(1,'terminal',outcome='success').model_dump()])]
    s=aggregate(rows)
    assert s['owner_intent_success']==0 and s['eligible_startup_success']==0
    assert s['ttff_ms']['n']==0 and s['startup_ms']['n']==1
    assert score(s)['visual'] is None
    assert not transition_allowed('ENDED','PLAYING')
    assert transition_allowed('CACHE_LOOKUP','PLAYING')
    assert distribution([1,2,3,4])['p95']==4

def test_expiry_and_server_stages(tmp_path):
    store=QoEStore(Inventory(tmp_path/'db'))
    store.persist([event(0,'state',state='REQUESTED')])
    server_stages(store,SESSION,ASSET,{'native_source_ms':42,'proxy_encoding_ms':15})
    store.queue.join()
    assert store.session(SESSION)['stages_ms']['photokit_resolution']==42
    store.reconcile(age_seconds=-1)
    assert store.session(SESSION)['outcome']=='failure'

def test_authenticated_routes_and_validation(tmp_path):
    store=QoEStore(Inventory(tmp_path/'db'))
    class Runtime:
        def get(self,asset):
            if asset!=ASSET:raise ValueError()
            return {'revision':'r'}
    def auth(req):
        if req.headers.get('authorization')!='Bearer test':raise HTTPException(401)
    app=FastAPI();install(app,auth,Runtime(),None,store);client=TestClient(app)
    body={'events':[event(0,'state',state='REQUESTED').model_dump()]}
    assert client.post('/api/qoe/events',json=body).status_code==401
    headers={'authorization':'Bearer test'}
    assert client.post('/api/qoe/events',json=body,headers=headers).json()['accepted']
    store.queue.join()
    assert client.get('/api/qoe/sessions/'+SESSION,headers=headers).status_code==200
    body['events'][0]['asset_id']='d'*64
    assert client.post('/api/qoe/events',json=body,headers=headers).status_code==403
    body['events'][0]['asset_id']=ASSET;body['events'][0]['secret']='forbidden'
    assert client.post('/api/qoe/events',json=body,headers=headers).status_code==422
    assert client.get('/api/qoe/summary?group=bad',headers=headers).status_code==422

def test_queue_overflow_and_bad_events_are_nonfatal(tmp_path):
    store=QoEStore(Inventory(tmp_path/'db'),capacity=1)
    bad=event(0,'stage',stage='unbounded')
    assert not store.submit([bad])
    assert not store.submit([event(0,'frames',total_frames=1,dropped_frames=2)])
    assert store.dropped==2


def test_readiness_does_not_replace_decoded_frame_evidence():
    row=reduce_events([event(0,'first_frame',elapsed_ms=50,measurement='ready').model_dump(),
                       event(1,'first_frame',elapsed_ms=80,measurement='decoded').model_dump()])
    assert row['readiness_observed'] and row['ttff_ms']==80 and row['started']
