"""Stock candidates remain independent of composition and media acquisition."""
import hashlib
import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bridge.native_agents import VirtualClip, install
from test_native_agents import native, reference


def test_stock_candidate_is_a_private_revision_bound_selection(native):
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    ordinary=VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Review')
    expected=hashlib.sha256(json.dumps(dict(asset_id=asset,revision='r1',start=1.,end=7.,name='Review'),sort_keys=True).encode()).hexdigest()
    assert native.clip(ordinary)['clip_id']==expected
    candidate=VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Review',
                          purpose='stock_candidate',stock_batch='Landscape batch')
    saved=native.clip(candidate)
    assert saved['clip_id']!=expected and saved['purpose']=='stock_candidate'
    assert native.clip(candidate)['clip_id']==saved['clip_id']
    assert not saved['production_approved'] and not saved['eligible_for_publication']
    with native.r.db() as db:
        payload=json.loads(db.execute('SELECT payload FROM virtual_clips WHERE id=?',(saved['clip_id'],)).fetchone()[0])
        assert payload['stock_batch']=='Landscape batch'
        assert db.execute('SELECT count(*) FROM native_jobs').fetchone()[0]==0
        db.executemany('INSERT INTO virtual_clips VALUES(?,?)',
                       [(f'ordinary-{i}',json.dumps({'name':'ordinary'})) for i in range(205)])
    app=FastAPI()
    allowed=False
    def owner(req):
        if not allowed:raise HTTPException(401)
    install(app,native,owner)
    with TestClient(app) as client:
        assert client.get('/api/media/clips?purpose=stock_candidate').status_code==401
        allowed=True
        clips=client.get('/api/media/clips?purpose=stock_candidate').json()['clips']
        assert [c['clip_id'] for c in clips]==[saved['clip_id']]
        assert client.get('/api/media/clips?purpose=invalid').status_code==422
    with pytest.raises(ValueError):
        VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Review',stock_batch='Not stock')
    native.discover(agent,reference('r2'))
    with pytest.raises(ValueError):native.clip(candidate)
