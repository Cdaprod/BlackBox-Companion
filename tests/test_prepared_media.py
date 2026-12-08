"""Persistent preparation through actual native and owner API contracts."""
import asyncio,base64,io,json,time
from PIL import Image
from bridge.prepared_media import PreparedMedia
from bridge.preview_cache import PreviewCache
from test_native_agents import native,reference,frames
from bridge.progressive import IndexingPolicy

def test_background_poster_and_frame_persistence(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    native.perception.previews.prepared=native.prepared
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,include_screen_media=True,prepared_media=True).model_dump_json(),))
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
    native.prepared.queue_posters(agent)
    jobs=native.thumbnails.claim(agent)['items']
    assert len(jobs)==1 and jobs[0]['asset_id']==asset
    image=io.BytesIO();Image.new('RGB',(768,432),'blue').save(image,'JPEG')
    response=native.thumbnails.complete(agent,[dict(key=jobs[0]['key'],asset_id=asset,revision='r1',jpeg=base64.b64encode(image.getvalue()).decode())],lambda owner,p:True,native.prepared.poster)
    assert response['stored_on_disk']
    assert native.prepared.summary()['posters_ready']==1
    async def run():
        assert await native.prepared.frame_step()
        job=native.claim(agent)['job']
        assert job['sampling']['browser_only']
        native.accept(agent,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(job['key'])['state']=='completed'
    asyncio.run(run())
    # Drop all in-memory previews and create a fresh store instance.
    native.prepared=PreparedMedia(native)
    native.perception.previews=PreviewCache()
    native.perception.previews.prepared=native.prepared
    assert len(native.perception.previews.get(asset,'r1',0,10))==3
    assert native.prepared.lookup(asset,'r1','poster')
    assert native.prepared.summary()['both_ready']==1
    assert not native.prepared.candidates('poster',agent)
    native.discover(agent,reference('r2'))
    assert native.prepared.lookup(asset,'r1','poster') is None
    assert native.prepared.read_frames(asset,'r1',0,10)==[]
    assert native.prepared.summary()['both_ready']==0
    native.prepared.revoke(agent)
    assert native.prepared.summary()['bytes']==0

def test_prepared_capacity_and_low_resolution_are_not_complete(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','1000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    image=io.BytesIO();Image.new('RGB',(64,32),'red').save(image,'JPEG')
    assert not native.prepared.poster(agent,asset,'r1',image.getvalue())
    assert native.prepared.state(asset,'r1','poster')=='retry_pending'
    assert not native.prepared.save(agent,asset,'r1','poster',b'x'*1001)
    assert native.prepared.state(asset,'r1','poster')=='capacity'
    assert native.prepared.summary()['posters_ready']==0


def test_semantic_samples_prepare_frames_without_second_acquisition(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    native.perception.previews.prepared=native.prepared
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    async def run():
        job=await native.analyze(asset)
        key=job['key']
        native.claim(agent);native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(key)['result']['presentation_preparation']=='frames_ready_from_shared_samples'
        assert len(native.prepared.read_frames(asset,'r1',0,10))==3
        assert not await native.prepared.frame_step()
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==1
            payload=json.loads(db.execute('SELECT payload FROM native_jobs WHERE key=?',(key,)).fetchone()[0])
        def forbidden(*args,**kwargs):raise AssertionError('Ready derivatives must not be recompressed')
        monkeypatch.setattr(native.prepared,'jpeg',forbidden)
        assert native.prepared.frames(key,payload,frames())
        native.discover(agent,reference('r2'))
        assert not native.prepared.frames(key,payload,frames())
        assert native.prepared.read_frames(asset,'r1',0,10)==[]
    asyncio.run(run())


def test_presentation_storage_failure_does_not_prevent_semantic_vectors(native,monkeypatch):
    import sqlite3
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    def failed(*args,**kwargs):raise sqlite3.OperationalError('fixture cache unavailable')
    monkeypatch.setattr(native.prepared,'frames',failed)
    async def run():
        job=await native.analyze(asset)
        key=job['key']
        native.claim(agent);native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        result=native.r.job(key)
        assert result['state']=='completed'
        assert result['result']['presentation_preparation']=='deferred'
        assert result['result']['retrieval']['state']=='indexed'
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM retrieval_records WHERE asset_id=? AND vector IS NOT NULL',(asset,)).fetchone()[0]>0
    asyncio.run(run())

def test_preparation_backpressure_does_not_consume_attempt(native,monkeypatch):
    from bridge.native_agents import Discovery
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    sample=reference().assets[0].model_dump()
    items=[dict(sample,local_identifier=f'local{i}',cloud_identifier=f'cloud{i}') for i in range(4)]
    ids=[a['asset_id'] for a in native.discover(agent,Discovery(assets=items))['assets']]
    target=ids[-1]
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True,asset_ids=[target]).model_dump_json(),))
    async def run():
        for asset in ids[:3]:
            await native.analyze(asset,purpose='perception',browser_only=True)
        await native.prepared.frame_step()
        with native.prepared.db() as db:
            row=db.execute("SELECT state,attempts,job,next_retry FROM prepared WHERE owner=? AND asset=? AND kind='frames'",(agent,target)).fetchone()
        assert row and row[0]=='retry_pending' and row[1]==0 and row[2] is None
        assert row[3]>time.time()
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==3
    asyncio.run(run())


def test_duplicate_preparation_mark_does_not_consume_attempt(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    job=asyncio.run(native.analyze(asset,purpose='perception',browser_only=True))['key']
    native.prepared.mark(agent,asset,'r1','frames',job)
    native.prepared.mark(agent,asset,'r1','frames',job)
    with native.prepared.db() as db:
        assert db.execute("SELECT attempts FROM prepared WHERE owner=? AND asset=? AND kind='frames'",(agent,asset)).fetchone()[0]==1
