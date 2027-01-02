"""Persistent preparation through actual native and owner API contracts."""
import asyncio,base64,io,json,time
from PIL import Image
from bridge.prepared_media import PreparedMedia
from bridge.preview_cache import PreviewCache
from test_native_agents import native,reference,frames
from bridge.progressive import IndexingPolicy

def test_autonomous_prepared_cleanup_only_confirmed_superseded_revisions(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    cache=native.prepared
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    assert cache.save(agent,asset,'r1','poster',b'old')
    assert cache.save(agent,asset,'r1','frames',b'old frames')
    native.discover(agent,reference('r2'))
    assert cache.save(agent,asset,'r2','poster',b'current')
    with cache.db() as db:
        db.execute("INSERT INTO prepared(owner,asset,revision,kind,state) VALUES(?,?,?,?,?)",
                   (agent,'temporarily-missing','r1','frames','retry_pending'))
        db.execute("UPDATE prepared SET state='queued' WHERE asset=? AND revision='r1' AND kind='frames'",(asset,))
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',
                   (IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    cache.queue_posters(agent)
    with cache.db() as db:
        rows=db.execute('SELECT asset,revision,kind,state,data FROM prepared').fetchall()
    assert not any(r[:3]==(asset,'r1','poster') for r in rows)
    assert (asset,'r1','frames','queued',b'old frames') in rows
    assert (asset,'r2','poster','ready',b'current') in rows
    assert ('temporarily-missing','r1','frames','retry_pending',None) in rows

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

def test_legacy_recovery_is_bounded_revision_scoped_and_one_shot(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    with native.prepared.db() as db:
        for revision in ('r0','r1'):
            db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry) VALUES(?,?,?,'frames','blocked',3,0)",(agent,asset,revision))
    assert native.prepared.recover_legacy_frames()==1
    with native.prepared.db() as db:
        assert db.execute("SELECT revision,state,attempts FROM prepared ORDER BY revision").fetchall()==[('r0','blocked',3),('r1','retry_pending',2)]
        assert db.execute("SELECT revision,prior_attempts FROM prepared_legacy_recovery").fetchall()==[('r1',3)]
        db.execute("UPDATE prepared SET state='blocked',attempts=3,next_retry=0 WHERE revision='r1'")
    assert native.prepared.recover_legacy_frames()==0
    native.prepared=PreparedMedia(native)
    assert native.prepared.recover_legacy_frames()==0
    native.prepared.revoke(agent)
    with native.prepared.db() as db:
        assert db.execute("SELECT count(*) FROM prepared_legacy_recovery").fetchone()[0]==0


def test_legacy_recovery_excludes_retained_or_revoked_jobs(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    job=asyncio.run(native.analyze(asset,purpose='perception',browser_only=True))['key']
    native.fail(job,'cancelled','Cancelled')
    with native.prepared.db() as db:
        db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry) VALUES(?,?,?,'frames','blocked',3,0)",(agent,asset,'r1'))
    assert native.prepared.recover_legacy_frames()==0
    with native.r.db() as db:
        db.execute('DELETE FROM native_jobs WHERE key=?',(job,))
        db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
    assert native.prepared.recover_legacy_frames()==0


def test_preparation_scan_crosses_saturated_page(native,monkeypatch):
    from bridge.native_agents import Discovery
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    sample=reference().assets[0].model_dump()
    items=[dict(sample,local_identifier=f'local{i}',cloud_identifier=f'cloud{i}') for i in range(129)]
    ids=sorted(a['asset_id'] for start in range(0,len(items),100) for a in native.discover(agent,Discovery(assets=items[start:start+100]))['assets'])
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    with native.prepared.db() as db:
        db.executemany("INSERT INTO prepared(owner,asset,revision,kind,state,attempts) VALUES(?,?,?,'frames','blocked',3)",[(agent,asset,'r1') for asset in ids[:-1]])
    assert [x[0] for x in native.prepared.candidates('frames',limit=1)]==ids[-1:]


def test_preparation_does_not_exhaust_active_job(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    job=asyncio.run(native.analyze(asset,purpose='perception',browser_only=True))['key']
    with native.prepared.db() as db:
        db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry,job) VALUES(?,?,?,'frames','queued',3,0,?)",(agent,asset,'r1',job))
    assert asyncio.run(native.prepared.frame_step()) is False
    with native.prepared.db() as db:
        assert db.execute("SELECT state,attempts,job FROM prepared").fetchone()==('queued',3,job)
    native.fail(job,'error','Failed fixture')
    with native.prepared.db() as db:db.execute('UPDATE prepared SET next_retry=0')
    assert asyncio.run(native.prepared.frame_step()) is False
    with native.prepared.db() as db:
        assert db.execute("SELECT state,attempts,job FROM prepared").fetchone()==('blocked',3,job)


def test_preparation_admission_pins_owner_and_revision(native,monkeypatch):
    import pytest
    first=native.pair('First')['agent_id'];second=native.pair('Second')['agent_id']
    asset=native.discover(first,reference())['assets'][0]['asset_id']
    assert native.discover(second,reference())['assets'][0]['asset_id']==asset
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),second))
    job=asyncio.run(native.analyze(asset,purpose='perception',browser_only=True,expected_owner=first,expected_revision='r1'))['key']
    with native.r.db() as db:
        assert db.execute('SELECT agent_id FROM native_jobs WHERE key=?',(job,)).fetchone()[0]==first
    with pytest.raises(ValueError,match='another agent'):
        asyncio.run(native.analyze(asset,purpose='perception',browser_only=True,expected_owner=second,expected_revision='r1'))
    with pytest.raises(ValueError,match='revision changed'):
        asyncio.run(native.analyze(asset,purpose='perception',browser_only=True,expected_owner=first,expected_revision='r0'))


def test_failed_inference_retains_validated_local_frames(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    async def failure(*args):
        raise RuntimeError('fixture inference failure')
    monkeypatch.setattr(native.perception,'encode',failure)
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        job=await native.analyze(asset,purpose='perception')
        key=job['key']
        native.claim(agent);native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(key)['state']=='error'
        assert len(native.prepared.read_frames(asset,'r1',0,10))==3
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM retrieval_records WHERE asset_id=? AND vector IS NOT NULL',(asset,)).fetchone()[0]==0
    asyncio.run(run())

def test_consented_network_samples_feed_existing_cache_without_reacquisition(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    async def failure(*args):raise RuntimeError('fixture inference failure')
    monkeypatch.setattr(native.perception,'encode',failure)
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        local=await native.analyze(asset,purpose='perception')
        native.claim(agent);native.fail_sampling(agent,local['key'],'source_network_required')
        job=await native.analyze(asset,purpose='perception',expected_owner=agent,expected_revision='r1',network_retry=True)
        key=job['key']
        assert native.claim(agent)['job'] is None
        assert native.claim(agent,key)['job']['key']==key
        native.accept(agent,key,frames())
        with native.r.db() as db:
            p=json.loads(db.execute('SELECT payload FROM native_jobs WHERE key=?',(key,)).fetchone()[0])
        for change in ({'network_retry_expires':time.time()-1},{'network_retry_expires':float('inf')},
                       {'duration':121},{'purpose':'forged'}):
            assert not native.prepared.frames(key,{**p,**change},frames())
        unsigned=json.loads(json.dumps(p));unsigned['sampling'].pop('user_network_retry')
        assert not native.prepared.frames(key,unsigned,frames())
        with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
        assert not native.prepared.frames(key,p,frames())
        with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=0 WHERE id=?',(agent,))
        assert native.prepared.frames(key,p,frames())
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(key)['state']=='error'
        assert len(native.prepared.read_frames(asset,'r1',0,10))==3
        assert not native.shared_frames, 'One-time acquisition must not create another source lease'
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==2
        native.discover(agent,reference('r2'))
        assert native.prepared.read_frames(asset,'r1',0,10)==[]
    asyncio.run(run())


def test_preparation_network_deferral_preserves_attempt_budget(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,include_screen_media=True,prepared_media=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
    key=asyncio.run(native.analyze(asset,purpose='perception',browser_only=True))['key']
    with native.r.db() as db:
        db.execute("UPDATE media_analysis SET state='error',error='Photos sampling: source_network_required; previous observations preserved' WHERE key=?",(key,))
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(agent,asset,'r1','source_network_required',3,time.time()-1))
    with native.prepared.db() as db:
        db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry,job) VALUES(?,?,?,'frames','queued',3,0,?)",(agent,asset,'r1',key))
    assert asyncio.run(native.prepared.frame_step()) is False
    with native.prepared.db() as db:
        state,attempts,job,retry=db.execute("SELECT state,attempts,job,next_retry FROM prepared").fetchone()
        assert (state,attempts,job)==('retry_pending',2,None)
        assert retry>time.time()


def test_cached_poster_vectors_are_private_timestamp_free_and_revision_bound(native,monkeypatch):
    from bridge.prepared_poster_worker import SPACE,SPACE_JSON,active_lineage
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,include_screen_media=True,prepared_media=True).model_dump_json(),))
    image=io.BytesIO();Image.new('RGB',(768,432),'blue').save(image,'JPEG')
    assert native.prepared.poster(agent,asset,'r1',image.getvalue())
    from bridge.prepared_poster_worker import ACTIVATION,SPACE_DIGEST
    worker=native.indexer.prepared_posters
    assert not worker.select()
    with native.r.db() as db:db.execute('INSERT INTO retrieval_metadata VALUES(?,?)',(ACTIVATION,SPACE_DIGEST))
    selected=worker.select()
    assert len(selected)==1
    vector=[1.0]+[0.0]*255
    execution={'engine':'mlx','mlx_version':'fixture','mlx_vlm_version':'fixture','precision':'bfloat16','device':'metal',
               'checkpoint':SPACE['revision'],'visual_token_budget':'checkpoint_default','compatibility':'canonical-space-qualified-v1'}
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/space':return SPACE
        if path=='/capabilities':return {'image_batch_max':12}
        assert path=='/images' and len(body['frames'])==1
        return {'space':SPACE,'vectors':[vector],'execution':execution}
    monkeypatch.setattr(native.perception,'call',call)
    assert worker.run(selected)
    key=selected[0][0]
    with native.r.db() as db:
        assert active_lineage(db,key)
        row=db.execute('SELECT level,payload FROM retrieval_records WHERE id=?',(key,)).fetchone()
        payload=json.loads(row[1])
        assert row[0]=='L0' and payload['coverage']=='poster_only'
        assert 'start_seconds' not in payload and 'end_seconds' not in payload
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM semantic_observations').fetchone()[0]==0
    assert native.retrieval.scope(asset)['visibility']=='private'
    matches=native.retrieval.search(SPACE_JSON,vector,'')['matches']
    assert [m['node_id'] for m in matches]==[key]
    assert not native.retrieval.search(SPACE_JSON,vector,'',audience='personal_mcp')['matches']
    worker.cursor=('','','');worker.next_attempt=0
    assert not worker.select()
    native.discover(agent,reference('r2'))
    with native.r.db() as db:
        assert not active_lineage(db,key)
        assert db.execute('SELECT state FROM prepared_poster_lineage WHERE id=?',(key,)).fetchone()[0]=='source_changed'


def test_cached_poster_withdrawn_during_inference_cannot_publish(native,monkeypatch):
    from bridge.prepared_poster_worker import SPACE
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,include_screen_media=True,prepared_media=True).model_dump_json(),))
    image=io.BytesIO();Image.new('RGB',(768,432),'blue').save(image,'JPEG')
    assert native.prepared.poster(agent,asset,'r1',image.getvalue())
    from bridge.prepared_poster_worker import ACTIVATION,SPACE_DIGEST
    worker=native.indexer.prepared_posters
    assert not worker.select()
    with native.r.db() as db:db.execute('INSERT INTO retrieval_metadata VALUES(?,?)',(ACTIVATION,SPACE_DIGEST))
    selected=worker.select()
    assert len(selected)==1
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/space':return SPACE
        if path=='/capabilities':return {'image_batch_max':12}
        with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
        return {'space':SPACE,'vectors':[[1.0]+[0.0]*255],'execution':{'engine':'mlx','mlx_version':'fixture','mlx_vlm_version':'fixture','precision':'bfloat16','device':'metal','checkpoint':SPACE['revision'],'visual_token_budget':'checkpoint_default','compatibility':'canonical-space-qualified-v1'}}
    monkeypatch.setattr(native.perception,'call',call)
    assert not worker.run(selected)
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM prepared_poster_lineage').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM retrieval_records WHERE vector IS NOT NULL').fetchone()[0]==0


def test_poster_adapts_to_verified_capacity_and_actual_failed_cohort(native,monkeypatch):
    from bridge.native_agents import Discovery
    from bridge.prepared_poster_worker import SPACE,ACTIVATION,SPACE_DIGEST
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    refs=[dict(local_identifier=f'local{i}',cloud_identifier=f'cloud{i}',revision='r1',filename=f'clip{i}.mov',duration=10,width=1920,height=1080) for i in range(40)]
    assets=native.discover(agent,Discovery(assets=refs))['assets']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,include_screen_media=True,prepared_media=True).model_dump_json(),))
        db.execute('INSERT INTO retrieval_metadata VALUES(?,?)',(ACTIVATION,SPACE_DIGEST))
    image=io.BytesIO();Image.new('RGB',(768,432),'blue').save(image,'JPEG')
    for asset in assets:assert native.prepared.poster(agent,asset['asset_id'],'r1',image.getvalue())
    worker=native.indexer.prepared_posters
    calls=[];maximum=[12];fail=[False]
    execution={'engine':'mlx','mlx_version':'fixture','mlx_vlm_version':'fixture','precision':'bfloat16','device':'metal','checkpoint':SPACE['revision'],'visual_token_budget':'checkpoint_default','compatibility':'canonical-space-qualified-v1'}
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/space':return SPACE
        if path=='/capabilities':return {'image_batch_max':maximum[0]}
        count=len(body['frames']);calls.append(count)
        if fail[0]:raise RuntimeError('Synthetic inference failure')
        return {'space':SPACE,'vectors':[[1.0]+[0.0]*255 for _ in range(count)],'execution':execution}
    monkeypatch.setattr(native.perception,'call',call)
    for _ in range(3):
        worker.next_attempt=0
        assert worker.run(worker.select())
    assert worker.limit==12
    worker.next_attempt=0
    assert worker.run(worker.select())
    assert calls==[6,6,6,12]
    worker.next_attempt=0
    maximum[0]=4;fail[0]=True
    assert not worker.run(worker.select())
    assert calls[-1]==4 and worker.limit==2
    assert worker.metrics['retry_delay_seconds']==15
    assert worker.metrics['published']==30
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM prepared_poster_lineage').fetchone()[0]==30
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0


def test_poster_attempts_count_claims_not_cached_negative_results(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
    def status():
        with native.prepared.db() as db:
            return db.execute("SELECT state,attempts FROM prepared WHERE kind='poster'").fetchone()
    native.prepared.queue_posters(agent)
    assert status()==('retry_pending',0)
    items=native.thumbnails.claim(agent)['items']
    assert len(items)==1
    native.prepared.poster_claimed(agent,items)
    native.prepared.poster_claimed(agent,items)
    assert status()==('queued',1)
    item={**items[0],'jpeg':None}
    native.thumbnails.complete(agent,[item],lambda owner,pending:True,native.prepared.poster,native.prepared.poster_unavailable)
    assert status()==('retry_pending',1)
    for _ in range(4):
        with native.prepared.db() as db:db.execute('UPDATE prepared SET next_retry=0')
        native.prepared.queue_posters(agent)
        assert status()==('retry_pending',1)
    native.thumbnails.misses.clear()
    with native.prepared.db() as db:db.execute('UPDATE prepared SET next_retry=0')
    native.prepared.queue_posters(agent)
    items=native.thumbnails.claim(agent)['items']
    assert len(items)==1
    native.prepared.poster_claimed(agent,items)
    assert status()==('queued',2)


def test_legacy_recovery_allows_missing_poster_when_sampled_evidence_exists(native,monkeypatch):
    from bridge.native_agents import Discovery
    from bridge import native_intelligence_inspection as inspection
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,Discovery(assets=[
        dict(local_identifier='loc',cloud_identifier='cloud',revision='r1',
             filename='sampled.mov',duration=12,width=1920,height=1080)
    ]))['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(
            IndexingPolicy(enabled=True,prepared_media=True,include_screen_media=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
    with native.prepared.db() as db:
        db.execute("""INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry)
            VALUES(?,?,'r1','poster','blocked',3,0)""",(agent,asset))
    # Existing sampled/semantic evidence is not a current L0 poster.
    flags={'poster':False,'description':True,'sampled':True,'summary':True}
    monkeypatch.setattr(inspection,'current_video_coverages',
        lambda db,owner,refs:{asset:dict(flags)})
    assert native.prepared.recover_legacy_poster(agent,limit=1)==1
    assert len(native.thumbnails.claim(agent)['items'])==1
    with native.prepared.db() as db:
        row=db.execute("""SELECT state,attempts FROM prepared
            WHERE owner=? AND asset=? AND kind='poster'""",(agent,asset)).fetchone()
        assert row==('retry_pending',2)
        assert db.execute('SELECT count(*) FROM prepared_poster_legacy_recovery').fetchone()[0]==1
    native.thumbnails.requests.clear()
    assert native.prepared.recover_legacy_poster(agent,limit=1)==0
    # A source with a verified active poster is never another recovery candidate.
    flags['poster']=True
    with native.prepared.db() as db:
        db.execute('DELETE FROM prepared_poster_legacy_recovery')
        db.execute("""UPDATE prepared SET state='blocked',attempts=3,next_retry=0
            WHERE owner=? AND asset=? AND kind='poster'""",(agent,asset))
    native.prepared.cursor.clear()
    assert native.prepared.recover_legacy_poster(agent,limit=1)==0


def test_legacy_poster_recovery_is_once_per_revision_and_rate_bounded(native,monkeypatch):
    from bridge.native_agents import Discovery
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    refs=[dict(local_identifier=f'local{i}',cloud_identifier=f'cloud{i}',revision='r1',filename=f'clip{i}.mov',duration=10,width=1920,height=1080) for i in range(4)]
    assets=sorted(a['asset_id'] for a in native.discover(agent,Discovery(assets=refs))['assets'])
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,include_screen_media=True,prepared_media=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
        db.execute("INSERT INTO indexing_progress(asset_id,revision,state,attempts,next_attempt,updated) VALUES(?,?,'stopped',0,0,0)",(assets[3],'r1'))
        # An orphan vector must not suppress recovery of a genuinely uncovered video.
        from bridge.prepared_poster_worker import SPACE_JSON
        native.retrieval._write(db,'orphan-poster',assets[0],'r1',SPACE_JSON,'L0','apple_photos',
            {'level':'L0','predicate':'poster_image_embedding','coverage':'poster_only','value':'Orphan'},[1.]+[0.]*255)
    with native.prepared.db() as db:
        for i,asset in enumerate(assets):
            db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry,job) VALUES(?,?,?,'poster','blocked',3,0,?)",(agent,asset,'r1','actual-lease' if i==2 else None))
    assert native.prepared.recover_legacy_poster(agent,limit=1)==1
    assert native.prepared.recover_legacy_poster(agent,limit=1)==0
    with native.prepared.db() as db:
        assert db.execute('SELECT asset,prior_attempts FROM prepared_poster_legacy_recovery').fetchall()==[(assets[0],3)]
        db.execute("UPDATE prepared SET state='blocked',attempts=3 WHERE asset=?",(assets[0],))
        db.execute('UPDATE prepared_poster_legacy_recovery SET recovered=0')
    native.thumbnails.requests.clear()
    native.prepared.cursor.clear()
    assert native.prepared.recover_legacy_poster(agent,limit=1)==1
    with native.prepared.db() as db:
        assert db.execute('SELECT asset FROM prepared_poster_legacy_recovery ORDER BY asset').fetchall()==[(assets[0],),(assets[1],)]
        db.execute('UPDATE prepared_poster_legacy_recovery SET recovered=0')
    native.thumbnails.requests.clear()
    native.prepared.cursor.clear()
    assert native.prepared.recover_legacy_poster(agent,limit=1)==0
    with native.prepared.db() as db:
        assert db.execute("SELECT state FROM prepared WHERE asset=?",(assets[2],)).fetchone()[0]=='blocked'
        assert db.execute("SELECT state FROM prepared WHERE asset=?",(assets[3],)).fetchone()[0]=='blocked'


def test_cached_limited_poster_does_not_consume_retry_budget(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,include_screen_media=True,prepared_media=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
    monkeypatch.setattr(native.thumbnails,'request',lambda **kw:{'state':'ready','width':160,'height':90,'jpeg':'cached'})
    for _ in range(4):
        native.prepared.cursor.clear()
        native.prepared.queue_posters(agent)
        with native.prepared.db() as db:
            assert db.execute("SELECT state,attempts FROM prepared WHERE asset=?",(asset,)).fetchone()==('retry_pending',0)
            db.execute('UPDATE prepared SET next_retry=0')


def test_poster_description_is_private_exact_and_timestamp_free(native,monkeypatch):
    import hashlib
    from bridge import prepared_poster_worker as poster,prepared_poster_description as desc,frame_caption_admission as caption
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    image=io.BytesIO();Image.new('RGB',(768,432),'blue').save(image,'JPEG')
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,semantic_enrichment=True,prepared_media=True,include_screen_media=True).model_dump_json(),))
    assert native.prepared.poster(agent,asset,'r1',image.getvalue())
    raw=native.prepared.lookup(asset,'r1','poster',agent);sha=hashlib.sha256(raw).hexdigest()
    report={'checkpoint':caption.PRODUCER.rsplit(':',1)[1],'sample_count':24,'valid':24,'matched_top1':24,'mean_paired_cosine':.8,'mean_shuffled_cosine':.1}
    q=caption.qualification_digest(report)
    with native.r.db() as db:
        local=db.execute('SELECT local_id FROM native_assets WHERE asset_id=?',(asset,)).fetchone()[0]
        parent=poster.identity(agent,asset,'r1',local,sha)
        native.retrieval._write(db,parent,asset,'r1',poster.SPACE_JSON,'L0','apple_photos',{'level':'L0','predicate':'poster_image_embedding','coverage':'poster_only','value':'Poster','representation_revision':'prepared-sha256:'+sha,'evidence_ids':['sha256:'+sha]},[1.]+[0.]*255)
        db.execute('INSERT INTO prepared_poster_lineage VALUES(?,?,?,?,?,?,?,?)',(parent,agent,asset,'r1',local,sha,'active',time.time()))
        db.execute('INSERT INTO retrieval_metadata VALUES(?,?)',(caption.ACTIVATION_KEY,q))
    worker=native.indexer.prepared_poster_descriptions
    assert worker.select()==([],[])
    caps={'contract':'independent-frame-caption-v1','producer':caption.PRODUCER,'prompt_digest':caption.PROMPT_DIGEST,'qualification':report,'qualification_digest':q}
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/capabilities':return {'captioning':caps}
        assert path=='/captions'
        return {**caps,'frame_sha256':[hashlib.sha256(base64.b64decode(f)).hexdigest() for f in body['frames']],'captions':['A blue rectangle fills the image']*len(body['frames'])}
    monkeypatch.setattr(native.perception,'call',call)
    monkeypatch.setattr(native,'vision',lambda *a,**kw:{'models':[]})
    monkeypatch.setattr(native,'embedding_space',lambda:(caption.SPACE['model'],caption.SPACE['digest']))
    monkeypatch.setattr(native.r,'ollama',lambda path,body:{'embeddings':[[1.]+[0.]*383 for _ in body['input']]})
    worker.activate(True,q)
    selection=worker.select()
    assert len(selection[0])==1
    from urllib.error import HTTPError
    good_call=native.perception.call
    def unavailable(message):
        def call(path,body=None):
            if path=='/captions':raise HTTPError('http://encoder/captions',503,'unavailable',{},io.BytesIO(json.dumps({'error':message}).encode()))
            return good_call(path,body)
        return call
    monkeypatch.setattr(native.perception,'call',unavailable('Local encoder busy'))
    assert not worker.run(selection)
    assert worker.metrics['errors']==0 and worker.metrics['host_deferrals']==1
    worker.next_attempt=0
    monkeypatch.setattr(native.perception,'call',unavailable('Local encoder unavailable'))
    assert not worker.run(selection)
    assert worker.metrics['errors']==1 and worker.metrics['host_failure_streak']==1
    assert worker.metrics['last_error']=={'phase':'host_inference','type':'HTTPError','status':503}
    worker.next_attempt=0
    monkeypatch.setattr(native.perception,'call',good_call)
    # The host may return a valid caption for the wrong derivative.
    good_call=native.perception.call
    def wrong_digest(path,body=None):
        reply=good_call(path,body)
        if path=='/captions':reply['frame_sha256']=['0'*64]
        return reply
    monkeypatch.setattr(native.perception,'call',wrong_digest)
    assert not worker.run(selection)
    with native.r.db() as db:assert db.execute('SELECT count(*) FROM prepared_poster_description_lineage').fetchone()[0]==0
    monkeypatch.setattr(native.perception,'call',good_call)
    worker.next_attempt=0
    assert worker.run(selection),worker.metrics
    key=selection[0][0][0]
    with native.r.db() as db:
        assert desc.active_lineage(db,key)
        from bridge.native_intelligence_inspection import current_video_coverage
        statements=[]
        db.set_trace_callback(statements.append)
        assert current_video_coverage(db,agent,asset,'r1')['description']
        db.set_trace_callback(None)
        assert not any(s.startswith('-- SELECT') for s in statements), 'Coverage must not issue nested per-description SQL'
        db.execute("UPDATE prepared_poster_description_lineage SET payload_digest='invalid' WHERE id=?",(key,))
        assert not current_video_coverage(db,agent,asset,'r1')['description']
        assert not desc.active_lineage(db,key)
        raw=db.execute('SELECT payload FROM retrieval_records WHERE id=?',(key,)).fetchone()[0]
        db.execute('UPDATE prepared_poster_description_lineage SET payload_digest=? WHERE id=?',(caption.digest(json.loads(raw)),key))
        assert current_video_coverage(db,agent,asset,'r1')['description']
        payload=json.loads(db.execute('SELECT payload FROM retrieval_records WHERE id=?',(key,)).fetchone()[0])
        assert payload['predicate']=='visible_poster_description'
        assert 'start_seconds' not in payload and 'end_seconds' not in payload
        assert db.execute('SELECT count(*) FROM semantic_observations').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
    assert [m['node_id'] for m in native.retrieval.search('',[],'blue')['matches']]==[key]
    native.retrieval.set_scope(asset,'personal')
    assert not native.retrieval.search('',[],'blue',audience='personal_mcp')['matches']
    with native.r.db() as db:
        db.execute("UPDATE media_agents SET revoked=1 WHERE id=?",(agent,))
        assert not desc.active_lineage(db,key)
    assert not native.retrieval.search('',[],'blue')['matches']
    with native.r.db() as db:db.execute("UPDATE media_agents SET revoked=0 WHERE id=?",(agent,))
    worker.next_attempt=0;worker.cursor=''
    assert not worker.select()[0]
    native.discover(agent,reference('r2'))
    with native.r.db() as db:
        assert not desc.active_lineage(db,key)
        assert db.execute('SELECT state FROM prepared_poster_description_lineage WHERE id=?',(key,)).fetchone()[0]=='source_changed'


def test_poster_descriptions_grow_to_physical_batch_without_duplicate_publication(native,monkeypatch):
    import hashlib
    from bridge import prepared_poster_worker as poster,prepared_poster_description as desc,frame_caption_admission as caption
    from bridge.native_agents import Discovery
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    base=reference().assets[0].model_dump()
    refs=Discovery(assets=[{**base,'local_identifier':f'local{i}','cloud_identifier':f'cloud{i}'} for i in range(39)])
    assets=native.discover(agent,refs)['assets']
    image=io.BytesIO();Image.new('RGB',(768,432),'blue').save(image,'JPEG')
    report={'checkpoint':caption.PRODUCER.rsplit(':',1)[1],'sample_count':24,'valid':24,'matched_top1':24,'mean_paired_cosine':.8,'mean_shuffled_cosine':.1}
    q=caption.qualification_digest(report)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,semantic_enrichment=True,prepared_media=True,include_screen_media=True).model_dump_json(),))
        db.execute('INSERT INTO retrieval_metadata VALUES(?,?)',(caption.ACTIVATION_KEY,q))
        db.execute('INSERT INTO retrieval_metadata VALUES(?,?)',(desc.ACTIVATION,q))
    for asset in assets:
        asset=asset['asset_id']
        assert native.prepared.poster(agent,asset,'r1',image.getvalue())
        sha=hashlib.sha256(native.prepared.lookup(asset,'r1','poster',agent)).hexdigest()
        with native.r.db() as db:
            local=db.execute('SELECT local_id FROM native_assets WHERE asset_id=?',(asset,)).fetchone()[0]
            parent=poster.identity(agent,asset,'r1',local,sha)
            native.retrieval._write(db,parent,asset,'r1',poster.SPACE_JSON,'L0','apple_photos',{'level':'L0','predicate':'poster_image_embedding','coverage':'poster_only','value':'Poster','representation_revision':'prepared-sha256:'+sha,'evidence_ids':['sha256:'+sha]},[1.]+[0.]*255)
            db.execute('INSERT INTO prepared_poster_lineage VALUES(?,?,?,?,?,?,?,?)',(parent,agent,asset,'r1',local,sha,'active',time.time()))
    calls=[]
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        assert path=='/captions'
        calls.append(len(body['frames']))
        return {'contract':'independent-frame-caption-v1','producer':caption.PRODUCER,'prompt_digest':caption.PROMPT_DIGEST,'qualification':report,'qualification_digest':q,
                'frame_sha256':[hashlib.sha256(base64.b64decode(f)).hexdigest() for f in body['frames']],
                'captions':['A blue rectangle fills the image']*len(body['frames'])}
    monkeypatch.setattr(native.perception,'call',call)
    monkeypatch.setattr(native,'vision',lambda *a,**kw:{'models':[]})
    monkeypatch.setattr(native,'embedding_space',lambda:(caption.SPACE['model'],caption.SPACE['digest']))
    monkeypatch.setattr(native.r,'ollama',lambda path,body:{'embeddings':[[1.]+[0.]*383 for _ in body['input']]})
    worker=native.indexer.prepared_poster_descriptions
    for count in (3,3,3,6,6,6,12):
        worker.next_attempt=0
        selection=worker.select()
        assert len(selection[0])==count
        assert worker.run(selection),worker.metrics
    assert calls==[3,3,3,6,6,6,12]
    assert worker.batch_limit==12 and worker.metrics['published']==39
    worker.next_attempt=0
    assert not worker.run((selection[0]+selection[0][:1],selection[1]+selection[1][:1]))
    assert len(calls)==7
    worker.next_attempt=0;worker.cursor=''
    assert worker.select()==([],[])
    with native.r.db() as db:
        keys=[r[0] for r in db.execute('SELECT id FROM prepared_poster_description_lineage')]
        assert len(keys)==39 and all(desc.active_lineage(db,key) for key in keys)
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0


def test_limited_poster_is_admitted_without_upscaling_or_overwriting(native,monkeypatch):
    from bridge.prepared_poster_worker import valid_jpeg
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
    def jpeg(size,color):
        b=io.BytesIO();Image.new('RGB',size,color).save(b,'JPEG');return b.getvalue()
    assert not native.prepared.poster(agent,asset,'r1',jpeg((160,90),'red'))
    assert native.prepared.poster(agent,asset,'r1',jpeg((320,180),'blue'))
    raw=native.prepared.lookup(asset,'r1','poster',agent)
    assert valid_jpeg(raw)
    with Image.open(io.BytesIO(raw)) as im:assert im.size==(320,180)
    assert native.prepared.poster(agent,asset,'r1',jpeg((768,432),'green'))
    assert native.prepared.lookup(asset,'r1','poster',agent)==raw


def test_legacy_poster_recovery_admits_bounded_batch(native,monkeypatch):
    from bridge.native_agents import Discovery
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    assets=native.discover(agent,Discovery(assets=[dict(local_identifier=f'p{i}',cloud_identifier=f'c{i}',revision='r1',filename=f'p{i}.mov',duration=10,width=1920,height=1080) for i in range(10)]))['assets']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,prepared_media=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
    with native.prepared.db() as db:
        for asset in assets:db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry) VALUES(?,?,?,'poster','blocked',3,0)",(agent,asset['asset_id'],'r1'))
    assert native.prepared.recover_legacy_poster(agent)==8
    assert len(native.thumbnails.claim(agent)['items'])==8
    assert native.prepared.recover_legacy_poster(agent)==0
    native.thumbnails.requests.clear()
    assert native.prepared.recover_legacy_poster(agent)==0
    with native.prepared.db() as db:
        assert db.execute('SELECT count(*) FROM prepared_poster_legacy_recovery').fetchone()[0]==8
        assert db.execute("SELECT count(*) FROM prepared WHERE state='blocked'").fetchone()[0]==2


def test_poster_recovery_rate_uses_completed_outcomes_and_caps_work():
    from bridge.prepared_media import poster_recovery_rate
    assert poster_recovery_rate([])==8
    assert poster_recovery_rate(['ready']*3+['blocked']*61)==4
    assert poster_recovery_rate(['ready']*13+['blocked']*51)==12
    assert poster_recovery_rate(['ready']*40+['blocked']*24)==16
    assert poster_recovery_rate(['ready']*40+['blocked']*16+['queued']*8)==4
    assert poster_recovery_rate(['ready']*3+['pending']*4)==8


def test_adaptive_poster_budget_is_based_on_retained_owner_outcomes(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    with native.prepared.db() as db:
        for i in range(64):
            asset='fixture'+str(i)
            db.execute("INSERT INTO prepared(owner,asset,revision,kind,state) VALUES(?,?,?,'poster',?)",
                (agent,asset,'r1','ready' if i<13 else 'blocked'))
            db.execute('INSERT INTO prepared_poster_legacy_recovery VALUES(?,?,?,?,?)',(agent,asset,'r1',3,time.time()))
    assert native.prepared.poster_recovery_budget(agent)==12
    assert native.prepared.poster_recovery_budget('unrelated-owner')==8


def test_visible_blocked_poster_gets_one_local_only_recheck(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',
                   (IndexingPolicy(enabled=True,prepared_media=True,include_screen_media=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
    with native.prepared.db() as db:
        db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,attempts,next_retry) VALUES(?,?,'r1','poster','blocked',3,0)",(agent,asset))
    assert native.prepared.request_visible_poster(agent,asset,'r1','local1')=='queued'
    assert native.prepared.request_visible_poster(agent,asset,'r1','local1')=='queued'
    job=native.thumbnails.claim(agent)['items'][0]
    native.thumbnails.complete(agent,[{**job,'jpeg':None}],lambda *args:True)
    assert native.prepared.request_visible_poster(agent,asset,'r1','local1')=='not_local'
    native.thumbnails.misses.clear()
    assert native.prepared.request_visible_poster(agent,asset,'r1','local1')=='blocked'
    with native.prepared.db() as db:
        assert db.execute("SELECT state,attempts FROM prepared WHERE owner=? AND asset=? AND revision='r1' AND kind='poster'",(agent,asset)).fetchone()==('blocked',3)
        assert db.execute('SELECT count(*) FROM prepared_poster_legacy_recovery WHERE owner=? AND asset=?',(agent,asset)).fetchone()[0]==1
