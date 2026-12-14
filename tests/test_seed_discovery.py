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
    assert timed['candidate_id']!=discovery['candidate_id']
    endpoint=f'/api/media/assets/{origin}/seed-discovery'
    body={'revision':'r1','candidate_id':timed['candidate_id'],'confirmed':True}
    with TestClient(app) as client:
        headers={'x-test':'owner'}
        assert client.post(endpoint,json=body).status_code==401
        assert client.post(endpoint,json={**body,'confirmed':False},headers=headers).status_code==403
        assert client.post(endpoint,json={**body,'candidate_id':discovery['candidate_id']},headers=headers).status_code==409
        response=client.post(endpoint,json=body,headers=headers)
        assert response.status_code==200,response.text
        saved=response.json()
        assert saved['saved'] and not saved['publishing_allowed'] and not saved['media_acquired']
        key=saved['relationship_id']
        assert client.post(endpoint,json=body,headers=headers).json()['relationship_id']==key
        chapters=client.get(f'/api/media/relationships/collections/{key}/chapters',headers=headers)
        assert chapters.status_code==200,chapters.text
        assert not chapters.json()['execution_authorized']
    with native.r.db() as db:
        db.execute("UPDATE media_assets SET revision='r2' WHERE id=?",(other,))
    stale=native.production.seed_discovery(origin,'r1')
    assert stale['sources']==[] and stale['state']=='no_current_neighbors'
    with TestClient(app) as client:
        assert client.post(endpoint,json=body,headers={'x-test':'owner'}).status_code==409


def test_seed_group_uses_six_distinct_recordings_in_canonical_chapters(studio):
    import json
    from bridge.native_agents import Discovery
    from bridge.progressive import IndexingPolicy
    native,composition,service,app,allowed,paths=studio
    assets=list(paths)
    agent=native.pair('Additional synthetic recordings')['agent_id']
    for i in range(4):
        record=dict(local_identifier='extra-'+str(i),revision='r1',
                    filename='extra.mov',duration=8,width=320,height=180)
        assets.append(native.discover(agent,Discovery(assets=[record]))['assets'][0]['asset_id'])
    space=json.dumps({'model':'fixture','dimensions':3},sort_keys=True)
    with native.r.db() as db:
        for i,asset in enumerate(assets):
            native.retrieval._write(db,f'{i:064x}:visual:0',asset,'r1',space,'L3','apple_photos',
                {'value':'Sampled visual frame','level':'L3','coverage':'sampled_frames',
                 'start_seconds':1,'end_seconds':1},[1.,0.,0.])
        db.execute('UPDATE retrieval_records SET synced=1 WHERE vector IS NOT NULL')
    assert native.production.hydrate_related(IndexingPolicy(enabled=True,asset_ids=assets))
    with native.r.db() as db:
        origin=json.loads(db.execute("SELECT payload FROM media_relationships WHERE id LIKE 'visual-neighbors:%'").fetchone()[0])['asset_id']
    result=native.production.seed_discovery(origin,'r1')
    assert result['source_count']==6
    saved=native.production.save_seed_discovery(origin,'r1',result['candidate_id'],confirmed=True)
    chapters=native.production.contextual_chapters(saved['relationship_id'])
    assert chapters['scene_count']==6 and chapters['planned_sources']==6
    assert not chapters['execution_authorized']
    assert not saved['media_acquired']
