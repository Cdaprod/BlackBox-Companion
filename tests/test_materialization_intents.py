"""Isolated MATERIALIZE-01 intent and original publication qualification."""
import hashlib
import io
import json
import time

import pytest
from fastapi import HTTPException

from bridge.materialization_intents import IntentBatch, MaterializationIntents
from bridge.original_materialization import OriginalMaterialization, CHUNK
from bridge.desktop_representations import DesktopStore
from test_durable_representations import native, pilot, movie


def test_explicit_intents_are_revision_bound_and_do_not_acquire(native, pilot):
    store, owner, asset, _ = pilot
    service = MaterializationIntents(native)
    def record(action, revision='r1'):
        return service.record(IntentBatch(action=action, assets=[{'asset_id':asset,'revision':revision}]))
    assert record('query')['accepted'] == 1
    assert record('play')['accepted'] == 1
    assert record('query')['accepted'] == 1
    assert record('fetch','old')['accepted'] == 0
    with native.r.db() as db:
        assert tuple(db.execute('SELECT action,priority FROM materialization_intents').fetchone()) == ('play',40)
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM durable_pilot').fetchone()[0] == 0
    native.retrieval.set_scope(asset,'private')
    assert record('select')['accepted'] == 0


def test_existing_playback_still_queues_original_without_resetting_ledger(native, pilot, movie, monkeypatch):
    from test_durable_representations import publish
    store, owner, asset, _ = pilot
    publish(store,owner,asset,movie)
    for key in ('BLACKBOX_ORIGINAL_MATERIALIZATION','BLACKBOX_DESKTOP_PREFER','BLACKBOX_LOCAL_QUEUE_CONSUMER'):
        monkeypatch.setenv(key,'1')
    monkeypatch.setenv('BLACKBOX_LOCAL_MATERIALIZATION','0')
    intents=MaterializationIntents(native)
    intents.record(IntentBatch(action='select',assets=[{'asset_id':asset,'revision':'r1'}]))
    original=store.original=OriginalMaterialization(store)
    class Remote:
        def capacity(self):return {'used_bytes':0,'available_bytes':10*1024**3}
    monkeypatch.setattr(DesktopStore,'configured',classmethod(lambda cls:Remote()))
    with native.r.db() as db:
        db.execute('UPDATE durable_local_control SET enabled=0 WHERE id=1')
        db.execute("UPDATE durable_pilot SET state='failed',kind='local_queue' WHERE asset=? AND revision='r1'",(asset,))
    original.dispatch()
    job=store.claim(owner,scan_local=False)
    assert job and not job['network_allowed'] and original.needed(owner,job['token'])['required']
    original.dispatch()
    assert store.grant(owner,job['token']) == (asset,'r1')
    assert store.lookup(asset,'r1')
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0


def test_original_resume_and_direct_cas_publication(native, pilot, movie, monkeypatch):
    store, owner, asset, root = pilot
    for key in ('BLACKBOX_ORIGINAL_MATERIALIZATION','BLACKBOX_DESKTOP_PREFER'):
        monkeypatch.setenv(key,'1')
    intents=MaterializationIntents(native)
    intents.record(IntentBatch(action='query',assets=[{'asset_id':asset,'revision':'r1'}]))
    original=store.original=OriginalMaterialization(store)
    store.nominate(asset,'r1')
    token=store.claim(owner,scan_local=False)['token']
    assert original.needed(owner,token)['required']
    assert original.start(owner,token,len(movie))['offset']==0
    first=min(CHUNK,len(movie))
    original.chunk(owner,token,0,movie[:first])
    restarted=OriginalMaterialization(store)
    assert restarted.resume(owner,token)['state']=='resume'
    assert restarted.start(owner,token,len(movie))['offset']==first
    with pytest.raises(HTTPException):
        restarted.chunk(owner,token,0,b'bad')
    for offset in range(first,len(movie),CHUNK):
        restarted.chunk(owner,token,offset,movie[offset:offset+CHUNK])
    result=restarted.finish(owner,token)
    assert result=={'staged':True,'playback_ready':True}
    digest=hashlib.sha256(movie).hexdigest()

    class Response(io.BytesIO):
        status=206
        headers={'ETag':'"'+digest+'"','X-BlackBox-Store-ID':'test-desktop-store',
                 'Content-Range':f'bytes 0-{len(movie)-1}/{len(movie)}'}
        def __init__(self):super().__init__(movie)

    class Remote:
        identity='test-desktop-store'
        data=bytearray()
        receipt=None
        def capacity(self):return {'used_bytes':0,'available_bytes':10*1024**3}
        def _json(self,path,method='GET',data=None,**kw):
            if method=='PUT':self.data.extend(data)
            return {'store_id':self.identity,'offset':len(self.data)}
        def _request(self,path,method='GET',data=None,**kw):
            if path.startswith('/originals/'):return Response()
            if method=='GET':return None
            self.receipt=json.loads(data)
            receipt={**self.receipt,'asset_id':asset,'revision':'r1','store_id':self.identity}
            digest=hashlib.sha256(json.dumps(receipt,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()
            return io.BytesIO(json.dumps({'receipt':receipt,'receipt_sha256':digest}).encode())
        def open_original_range(self,*args):return Response()
    remote=Remote()
    monkeypatch.setattr(DesktopStore,'configured',classmethod(lambda cls:remote))
    restarted.publish_one()
    assert bytes(remote.data)==movie
    assert remote.receipt['playback']['kind']=='original'
    assert remote.receipt['original']['digest']==digest
    assert restarted.resume(owner,token)['state']=='complete'
    assert store.lookup(asset,'r1')[1]['encoder']=='source-compatible-v1'
    assert not restarted.path(token).exists()
    with native.r.db() as db:
        assert db.execute('SELECT state FROM original_publications').fetchone()[0]=='published'
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
