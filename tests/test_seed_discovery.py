"""Source-anchored candidate search remains authenticated and read-only."""
from fastapi.testclient import TestClient
from test_render_executor import studio


def test_seed_discovery_requires_owner_and_current_source_evidence(studio):
    native,composition,service,app,allowed,paths=studio
    seed=next(iter(paths))
    endpoint=f'/api/media/assets/{seed}/seed-discovery'
    with TestClient(app) as client:
        assert client.get(endpoint,params={'revision':'r1'}).status_code==401
        headers={'x-test':'owner'}
        result=client.get(endpoint,params={'revision':'r1'},headers=headers)
        assert result.status_code==200,result.text
        data=result.json()
        assert data['seed_asset_id']==seed and data['seed_revision']=='r1'
        assert data['state']=='pending' and data['sources']==[]
        assert data['scene_intervals']==[] and not data['render_authorized']
        assert not data['media_acquired'] and not data['event_verified']
        assert client.get(endpoint,headers=headers).status_code==422
        assert client.get(endpoint,params={'revision':'r1','limit':7},headers=headers).status_code==422
        assert client.get('/api/media/assets/invalid/seed-discovery',
                          params={'revision':'r1'},headers=headers).status_code==422


def test_seed_vector_matches_remain_source_bound_and_timed_only_by_evidence(studio):
    import json
    from bridge.progressive import IndexingPolicy
    native,composition,service,app,allowed,paths=studio
    assets=sorted(paths)
    space=json.dumps({'model':'fixture','dimensions':3},sort_keys=True)
    ids=('a'*64,'b'*64)
    with native.r.db() as db:
        for asset,key in zip(assets,ids):
            native.retrieval._write(db,key+':visual:0',asset,'r1',space,'L3','apple_photos',
                {'value':'Sampled visual frame','level':'L3','coverage':'sampled_frames'},[1.,0.,0.])
        db.execute('UPDATE retrieval_records SET synced=1 WHERE vector IS NOT NULL')
    assert native.production.hydrate_related(IndexingPolicy(enabled=True,asset_ids=assets))
    with native.r.db() as db:
        row=db.execute("SELECT payload FROM media_relationships WHERE id LIKE 'visual-neighbors:%'").fetchone()
        relation=json.loads(row[0]);origin=relation['asset_id']
        other=relation['neighbors'][0]['asset_id']
    discovery=native.production.seed_discovery(origin,'r1')
    assert discovery['state']=='membership_only'
    assert {item['asset_id'] for item in discovery['sources']}==set(assets)
    assert not discovery['scene_intervals'] and not discovery['render_authorized']
    with native.r.db() as db:
        db.execute("""UPDATE retrieval_records
            SET payload=json_set(payload,'$.start_seconds',1,'$.end_seconds',1)
            WHERE id IN (?,?)""",(ids[0]+':visual:0',ids[1]+':visual:0'))
    timed=native.production.seed_discovery(origin,'r1')
    assert timed['state']=='reviewable'
    assert len(timed['scene_intervals'])==2
    assert {item['interval_basis'] for item in timed['scene_intervals']}=={'sampled_frame_review_context'}
    assert not timed['render_authorized'] and not timed['event_verified']
    with native.r.db() as db:
        db.execute("UPDATE media_assets SET revision='r2' WHERE id=?",(other,))
    stale=native.production.seed_discovery(origin,'r1')
    assert stale['sources']==[] and stale['state']=='no_current_neighbors'
