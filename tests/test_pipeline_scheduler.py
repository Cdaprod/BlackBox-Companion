"""Bounded independent source and inference lanes, no actual Photos access."""
import asyncio
from dataclasses import replace
from test_native_agents import native,reference,frames
from bridge.native_agents import Discovery
from bridge.progressive import IndexingPolicy

def test_base_frontier_reservation_does_not_block_event_loop(native,monkeypatch):
    import threading
    entered=threading.Event()
    release=threading.Event()
    def reserve(*args):
        entered.set()
        assert release.wait(2)
        return None
    monkeypatch.setattr(native.indexer,'reserve_base_candidate',reserve)
    async def run():
        task=asyncio.create_task(native.indexer.base_step(IndexingPolicy(enabled=True),frontier_only=True))
        try:
            assert await asyncio.to_thread(entered.wait,1)
            assert not task.done()
            release.set()
            assert await task is False
        finally:
            release.set()
    asyncio.run(run())


def test_base_frontier_rejects_policy_change_during_selection(native,monkeypatch):
    import threading
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
    entered=threading.Event()
    release=threading.Event()
    def select(*args):
        entered.set()
        assert release.wait(2)
        return asset,'r1',policy.model_dump_json()
    monkeypatch.setattr(native.indexer,'reserve_base_candidate',select)
    async def run():
        task=asyncio.create_task(native.indexer.base_step(policy))
        try:
            assert await asyncio.to_thread(entered.wait,1)
            with native.r.db() as db:
                db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=False).model_dump_json(),))
            release.set()
            assert await task is False
            with native.r.db() as db:
                assert not db.execute('SELECT 1 FROM indexing_progress WHERE asset_id=?',(asset,)).fetchone()
        finally:
            release.set()
    asyncio.run(run())


def test_base_reservation_preserves_concurrent_stop_and_defers_writer_lock(native,monkeypatch):
    import time
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        db.execute("INSERT INTO indexing_progress VALUES(?,?, 'stopped',1,0,NULL,NULL,0)",(asset,'r1'))
    monkeypatch.setattr(native.indexer,'reserve_base_candidate',
        lambda *args:(asset,'r1',policy.model_dump_json()))
    async def run():
        assert await native.indexer.base_step(policy) is False
        with native.r.db() as db:
            assert tuple(db.execute('SELECT state,attempts FROM indexing_progress').fetchone())==('stopped',1)
            db.execute("UPDATE indexing_progress SET state='retry_pending'")
        with native.r.db() as writer:
            writer.execute('BEGIN IMMEDIATE')
            start=time.monotonic()
            assert await native.indexer.base_step(policy) is False
            assert time.monotonic()-start<2
            assert tuple(writer.execute('SELECT state,attempts FROM indexing_progress').fetchone())==('retry_pending',1)
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM native_jobs').fetchone()[0]==0
    asyncio.run(run())


def test_pipeline_overlaps_distinct_lanes_and_preserves_cancellation(native,monkeypatch):
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    agent=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(3):
        ref=reference().model_dump();ref['assets'][0]['local_identifier']=f'local{i}';ref['assets'][0]['cloud_identifier']=f'cloud{i}'
        ids.append(native.discover(agent,Discovery.model_validate(ref))['assets'][0]['asset_id'])
    entered=asyncio.Event();release=asyncio.Event()
    async def hold(key,p,body):
        try:
            entered.set()
            await release.wait()
        finally:native.active_batches.pop(key,None)
    monkeypatch.setattr(native,'infer',hold)
    async def run():
        first=await native.analyze(ids[0])
        same=await native.analyze(ids[1])
        other=await native.analyze(ids[2],purpose='perception',browser_only=True)
        assert native.claim(agent)['job']['key']==first['key']
        assert native.claim(agent)['job'] is None
        native.accept(agent,first['key'],frames())
        await entered.wait()
        assert native.claim(agent)['job']['key']==other['key']
        assert native.claim(agent)['job'] is None
        native.accept(agent,other['key'],frames())
        assert sorted(native.active_batches.values())==['preparation','semantic']
        native.fail(first['key'],'cancelled','test cancellation')
        assert native.claim(agent)['job'] is None
        release.set()
        await asyncio.gather(*native.r.tasks)
        native.fail(other['key'],'completed','fixture completion')
        assert native.claim(agent)['job']['key']==same['key']
        assert not native.inflight
    asyncio.run(run())

def test_pipeline_prefetches_other_lanes_during_analysis(native,monkeypatch):
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    calls=[]
    async def ready():return True
    async def prep():calls.append('preparation');return True
    async def enrich(policy):calls.append('semantic');return False
    async def base(policy):calls.append('visual');return True
    monkeypatch.setattr(native.indexer,'refresh_configuration',ready)
    monkeypatch.setattr(native.prepared,'frame_step',prep)
    monkeypatch.setattr(native.indexer,'enrich',enrich)
    monkeypatch.setattr(native.indexer,'base_step',base)
    native.active_batches['fixture']='visual'
    async def run():
        await native.indexer.pipeline_step(IndexingPolicy(enabled=True,prepared_media=True,semantic_enrichment=True))
        assert 'preparation' in calls
        assert 'visual' not in calls
    asyncio.run(run())

def test_shared_acquisition_matches_source_and_revision(native,monkeypatch):
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    seen=[];release=asyncio.Event()
    async def hold(key,p,body):
        try:
            seen.append((key,body.sampling_seconds,len(body.frames)))
            await release.wait()
        finally:
            body.frames.clear()
            native.active_batches.pop(key,None)
    monkeypatch.setattr(native,'infer',hold)
    async def run():
        first=await native.analyze(asset)
        second=await native.analyze(asset,purpose='perception',browser_only=True)
        native.claim(agent)
        native.accept(agent,first['key'],frames())
        assert native.reuse_ready()
        assert native.shared_metrics['reuses']==1
        assert not native.reuse_ready()
        await asyncio.sleep(0)
        assert len(seen)==2 and seen[1][1]==0 and seen[1][2]==3
        release.set()
        await asyncio.gather(*native.r.tasks)
        native.discover(agent,reference('r2'))
        new=await native.analyze(asset,purpose='perception',browser_only=True)
        assert new['key']!=second['key']
        assert not native.reuse_ready()
    asyncio.run(run())

def test_l2_sampled_change_vector_keeps_coverage_limit(native,monkeypatch):
    import json
    monkeypatch.setenv('MEDIA_SAMPLED_EVENTS','1')
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    original=native.r.ollama
    def model(endpoint,body=None,**kwargs):
        result=original(endpoint,body,**kwargs)
        if endpoint=='/api/chat':
            value=json.loads(result['message']['content'])
            value['sampled_change']='Tool appears at different positions in the samples'
            result['message']['content']=json.dumps(value)
        return result
    monkeypatch.setattr(native.r,'ollama',model)
    async def run():
        job=await native.analyze(asset)
        native.claim(agent)
        native.accept(agent,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        result=native.r.job(job['key'])['result']
        assert result['retrieval']['state']=='indexed'
        l2=[o for o in result['observations'] if o['level']=='L2']
        assert len(l2)==1 and l2[0]['coverage']=='sampled_frames'
        assert l2[0]['predicate']=='sampled_visual_change'
        with native.r.db() as db:
            assert db.execute("select count(*) from retrieval_records where level='L2' and vector is not null").fetchone()[0]==1
        assert native.indexer.status()['hydration_lifecycle']['layer_coverage']['layers']['L2']['assets']==1
    asyncio.run(run())

def test_cross_asset_vector_repair_no_source_acquisition(native,monkeypatch):
    import json
    agent=native.pair('Mac')['agent_id']
    ids=[]
    async def run():
        for i in range(2):
            ref=reference().model_dump()
            ref['assets'][0]['local_identifier']=f'local{i}'
            ref['assets'][0]['cloud_identifier']=f'cloud{i}'
            asset=native.discover(agent,Discovery.model_validate(ref))['assets'][0]['asset_id']
            ids.append(asset)
            job=await native.analyze(asset);native.claim(agent)
            native.accept(agent,job['key'],frames())
            await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            db.execute("UPDATE retrieval_records SET vector=NULL WHERE level='L0'")
        calls=[];original=native.r.ollama
        def model(endpoint,body=None,**kwargs):
            if endpoint=='/api/embed':calls.append(body['input'])
            return original(endpoint,body,**kwargs)
        monkeypatch.setattr(native.r,'ollama',model)
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True,include_screen_media=True)
        assert native.repair_vectors(policy)==2
        assert len(calls)==1 and len(calls[0])==2
        assert native.repair_vectors(policy)==0
        with native.r.db() as db:
            assert db.execute("select count(*) from vector_repair where state='completed'").fetchone()[0]==2
        native.discover(agent,reference('r2'))
    asyncio.run(run())

def test_semantic_frame_repair_completes_missing_evidence(native,monkeypatch):
    import json,time
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    original=native.r.ollama
    partial=True
    def model(endpoint,body=None,**kwargs):
        result=original(endpoint,body,**kwargs)
        if endpoint=='/api/chat' and partial:
            value=json.loads(result['message']['content'])
            value['frames']=[]
            result['message']['content']=json.dumps(value)
        return result
    monkeypatch.setattr(native.r,'ollama',model)
    async def run():
        nonlocal partial
        first=await native.analyze(asset,depth_window=(0,10))
        native.claim(agent);native.accept(agent,first['key'],frames())
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(first['key'])['result']['frame_observation_count']==0
        with native.r.db() as db:
            db.execute("UPDATE media_agents SET last_seen=?",(time.time(),))
            db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','review_required',1,?,0)",(asset,'r1',first['key']))
        partial=False
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True,include_screen_media=True)
        assert await native.indexer.repair_frame_descriptions(policy)
        job=native.claim(agent)['job']
        assert job['sampling']['frame_repair']=='v1' and job['key']!=first['key']
        native.accept(agent,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        assert not await native.indexer.repair_frame_descriptions(policy)
        with native.r.db() as db:
            assert db.execute("select state from semantic_frame_repairs").fetchone()[0]=='completed'
            native.indexer.depth.reconcile(db)
            assert db.execute("select state from temporal_depth_jobs").fetchone()[0]=='completed'
        assert native.r.job(first['key'])['result']['frame_observation_count']==0
    asyncio.run(run())

def test_maintenance_gate_preserves_queued_analysis(native):
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    async def run():
        job=await native.analyze(asset)
        native.maintenance=True
        assert native.claim(agent)['job'] is None
        assert not native.reuse_ready()
        assert native.r.job(job['key'])['state']=='queued'
        native.maintenance=False
        assert native.claim(agent)['job']['key']==job['key']
    asyncio.run(run())

def test_cross_asset_visual_coalescing_preserves_mapping(native,monkeypatch):
    from bridge.retrieval import ResourcePolicy
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    native.perception.batch_capable=True
    agent=native.pair('Mac')['agent_id'];ids=[]
    space={'model':'fixture','dimensions':2}
    calls=[]
    def call(path,body=None):
        if path=='/space':return space
        assert path=='/images'
        calls.append(body['frames'])
        return {'space':space,'vectors':[[i+1,1] for i in range(len(body['frames']))],'batch':{'images':len(body['frames']),'forward_passes':1,'pressure':'normal'}}
    monkeypatch.setattr(native.perception,'call',call)
    async def run():
        for i in range(2):
            ref=reference().model_dump()
            ref['assets'][0]['local_identifier']=f'local-batch{i}'
            ref['assets'][0]['cloud_identifier']=f'cloud-batch{i}'
            ids.append(native.discover(agent,Discovery.model_validate(ref))['assets'][0]['asset_id'])
        a=await native.analyze(ids[0],purpose='perception')
        b=await native.analyze(ids[1],purpose='perception')
        with native.r.db() as db:
            db.execute('UPDATE media_agents SET last_seen=?',(__import__('time').time(),))
            db.execute("UPDATE media_analysis SET state='running' WHERE key IN (?,?)",(a['key'],b['key']))
        one=asyncio.create_task(native.perception.encode_frames(a['key'],space,['a','b','c']))
        await asyncio.sleep(0)
        two=asyncio.create_task(native.perception.encode_frames(b['key'],space,['d','e','f']))
        x,y=await asyncio.gather(one,two)
        assert calls==[['a','b','c','d','e','f']]
        assert x['vectors']==[[1,1],[2,1],[3,1]]
        assert y['vectors']==[[4,1],[5,1],[6,1]]
        assert native.perception.batch_metrics['coalesced_requests']==1
        assert x['batch_receipt']==y['batch_receipt']
        with native.r.db() as db:
            assert [tuple(r) for r in db.execute('select images,jobs,forward_passes from visual_batch_receipts')]==[(6,2,1)]
    asyncio.run(run())

def test_host_pressure_admission_preserves_queued_work(native,monkeypatch):
    import time
    monkeypatch.setenv('MEDIA_ADAPTIVE_ADMISSION','1')
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    perception=native.perception
    async def run():
        job=await native.analyze(asset)
        perception.host_health_at=time.monotonic()
        perception.host_health={'state':'ready','memory_pressure':'critical'}
        assert perception.admission_limit()==0
        assert native.claim(agent)['job'] is None
        assert not native.reuse_ready()
        assert native.r.job(job['key'])['state']=='queued'
        perception.host_health['memory_pressure']='warning'
        assert perception.admission_limit()==1
        perception.host_health['memory_pressure']='normal'
        assert perception.admission_limit()==2
        with native.retrieval.governor.interactive():
            assert perception.admission_limit()==1
        perception.last_batch_ms=91000
        assert perception.admission_limit()==1
        perception.last_batch_ms=20000
        assert native.claim(agent)['job']['key']==job['key']
    asyncio.run(run())

def test_manifest_persistent_current_revision_and_scope(native):
    import time
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,include_screen_media=True,semantic_enrichment=True,temporal_depth=True)
    indexer=native.indexer
    first=indexer.manifest_page(policy,limit=1)[0]
    assert first['asset_id']==asset and first['revision']=='r1'
    assert first['technical']['resolution']=='available'
    assert first['layers']['L0']['vectors']==0
    assert first['temporal']['understanding']['unregistered']==1
    assert first['audio_transcript']=='separate_authorization_required'
    assert first['continuous_motion']=='not_verified'
    assert indexer.manifest_page(policy,limit=1)==[]
    with native.r.db() as db:
        assert db.execute('select cycles from manifest_cursor').fetchone()[0]==1
        assert db.execute('select count(*) from intelligence_manifest').fetchone()[0]==1
    native.discover(agent,reference('r2'))
    assert indexer.manifest_page(policy,asset)[0]['revision']=='r2'
    with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
    assert indexer.manifest_page(policy,asset)==[]

def test_temporal_admission_independent_of_baselines(native):
    import time
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    async def run():
        assert await native.indexer.depth.step(IndexingPolicy(enabled=True,temporal_depth=True),'understanding')
        job=native.claim(agent)['job']
        assert job['asset_id']==asset and job['sampling']['temporal_depth']=='window-v1'
    asyncio.run(run())

def test_motion_probe_does_not_claim_continuous_or_unmeasured_motion(native):
    import time
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    policy=IndexingPolicy(enabled=True,temporal_depth=True)
    async def run():
        assert await native.indexer.motion_step(policy)
        job=native.claim(agent)['job']
        assert job['sampling']['motion_probe']=='v1'
        body=frames()
        for f,t in zip(body.frames,job['sampling']['fractions']):
            f.requested_seconds=f.actual_seconds=t*10
        native.accept(agent,job['key'],body)
        await asyncio.gather(*native.r.tasks)
        report=native.r.job(job['key'])['result']
        assert report['assessment']=='sampled_motion_proxy'
        assert report['measured_pairs']==0
        assert not await native.indexer.motion_step(policy)
        assert native.indexer.manifest_page(policy,asset)[0]['sampled_motion_probe']=='insufficient_evidence'
    asyncio.run(run())

def test_independent_semantics_opt_in(native,monkeypatch):
    import time
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    async def run():
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True)
        assert await native.indexer.enrich(policy)
        job=native.claim(agent)['job']
        assert job['asset_id']==asset and job['purpose']=='understanding'
    asyncio.run(run())

def test_manifest_repair_admits_only_missing_completed_baseline(native,monkeypatch):
    import time,json
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    indexer=native.indexer
    policy=IndexingPolicy(enabled=True,include_screen_media=True)
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        db.execute("INSERT INTO indexing_progress VALUES(?,?,'indexed',1,0,?,NULL,?)",(asset,'r1','prior-visual',time.time()))
    assert indexer.manifest_page(policy)[0]['layers']['L3_visual']['vectors']==0
    with native.r.db() as db:
        assert db.execute("SELECT state FROM manifest_repairs").fetchone()[0]=='pending'
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        assert await indexer.repair_manifest_visual(policy)
        job=native.claim(agent)['job']
        assert job['sampling']['visual_repair']=='v1'
        assert job['asset_id']==asset and job['revision']=='r1'
        native.fail(job['key'],'cancelled','fixture operator stop')
        assert not await indexer.repair_manifest_visual(policy)
        with native.r.db() as db:
            assert db.execute("SELECT state FROM manifest_repairs").fetchone()[0]=='stopped'
    asyncio.run(run())
    indexer.manifest_page(policy,asset)
    with native.r.db() as db:
        assert db.execute("SELECT state FROM manifest_repairs").fetchone()[0]=='stopped'

def test_lane_counters_are_independent(native):
    indexer=native.indexer
    assert [indexer.lane_turn('semantic') for _ in range(5)]==list(range(5))
    assert indexer.lane_turn('preparation')==0
    assert indexer.lane_turn('visual')==0
    assert indexer.lane_turn('preparation')==1
    assert indexer.lane_turn('semantic')==5

def test_visual_rendezvous_skips_occupied_nonvisual_slot(native,monkeypatch):
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    native.perception.batch_capable=True
    agent=native.pair('Mac')['agent_id']
    space={'model':'fixture','dimensions':2}
    calls=[]
    def call(path,body=None):
        if path=='/space':return space
        assert path=='/images'
        calls.append(body['frames'])
        return {'space':space,'vectors':[[1,1] for _ in body['frames']]}
    monkeypatch.setattr(native.perception,'call',call)
    async def run():
        ids=[]
        for i in range(2):
            ref=reference().model_dump();ref['assets'][0]['local_identifier']=f'occupied{i}';ref['assets'][0]['cloud_identifier']=f'occupied{i}'
            ids.append(native.discover(agent,Discovery.model_validate(ref))['assets'][0]['asset_id'])
        visual=await native.analyze(ids[0],purpose='perception')
        semantic=await native.analyze(ids[1],purpose='understanding')
        partner=await native.analyze(ids[1],purpose='perception')
        with native.r.db() as db:
            db.execute('UPDATE media_agents SET last_seen=?',(__import__('time').time(),))
            db.execute("UPDATE media_analysis SET state='running' WHERE key IN (?,?)",(visual['key'],semantic['key']))
        assert native.perception.compatible_partner(visual['key'],space,3)
        assert not native.perception.partner_slot_available(visual['key'],space)
        result=await asyncio.wait_for(native.perception.encode_frames(visual['key'],space,['a','b','c']),timeout=1)
        assert calls==[['a','b','c']] and len(result['vectors'])==3
        assert native.perception.batch_waiter is None
        assert native.r.job(partner['key'])['state']=='queued'
    asyncio.run(run())

def test_video_sequence_is_independent_revision_bound_evidence(native,monkeypatch):
    import time,json
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    space={'model':'fixture','dimensions':2,'modality':'shared_text_visual'}
    expected={**space,'modality':'sampled_video_sequence','prompt_version':'ordered-three-frame-video-v1'}
    monkeypatch.setenv('MEDIA_VIDEO_SEQUENCES','1')
    def call(path,body=None):
        if path=='/space':return space
        assert path=='/video-sequence'
        return {'space':expected,'vectors':[[1.,0.]],'coverage':'ordered_sampled_frames','timestamps':body['timestamps'],'elapsed_ms':10}
    monkeypatch.setattr(native.perception,'call',call)
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    policy=IndexingPolicy(enabled=True,temporal_depth=True)
    async def run():
        assert not await native.indexer.video_sequence_step(policy)
        native.perception.video_capable=True
        assert await native.indexer.video_sequence_step(policy)
        job=native.claim(agent)['job']
        assert job['sampling']['video_sequence']=='v1'
        body=frames()
        for f,t in zip(body.frames,job['sampling']['fractions']):f.requested_seconds=f.actual_seconds=t*10
        native.accept(agent,job['key'],body)
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(job['key'])['state']=='completed'
        with native.r.db() as db:
            row=db.execute("SELECT space,level,payload FROM retrieval_records WHERE id=?",(job['key']+':sequence',)).fetchone()
            assert json.loads(row[0])==expected and row[1]=='L1'
            assert json.loads(row[2])['coverage']=='ordered_sampled_frames'
        assert not await native.indexer.video_sequence_step(policy)
        manifest=native.indexer.manifest_page(policy,asset)[0]
        assert manifest['video_sequence']['vectors']==1 and manifest['video_sequence']['state']=='completed'
        assert manifest['layers']['L1']['vectors']==0
        assert manifest['layers']['L3_visual']['vectors']==0
        assert manifest['audio_transcript']=='separate_authorization_required'
    asyncio.run(run())

def test_sequence_search_exact_space_and_authorized_current_revision(native,monkeypatch):
    import json,time
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    query_space={'model':'fixture','dimensions':2,'modality':'shared_text_visual','prompt_version':'search-query-v1-media-unprefixed'}
    sequence_space={**query_space,'modality':'sampled_video_sequence','prompt_version':'ordered-three-frame-video-v1'}
    serialized=json.dumps(sequence_space,sort_keys=True)
    payload={'predicate':'sampled_video_sequence_embedding','value':'Ordered samples','level':'L1','start_seconds':1,'end_seconds':3,'coverage':'ordered_sampled_frames'}
    with native.r.db() as db:
        native.retrieval._write(db,'sequence-fixture',asset,'r1',serialized,'L1','apple_photos',payload,[1.,0.])
        native.retrieval._write(db,'wrong-space-fixture',asset,'r1',json.dumps(query_space,sort_keys=True),'L1','apple_photos',payload,[1.,0.])
    monkeypatch.setenv('MEDIA_VIDEO_SEQUENCES','1')
    native.perception.video_capable=True
    monkeypatch.setattr(native.perception,'call',lambda *a,**k:{'space':query_space,'vectors':[[1.,0.]]})
    def search(space,vector,query,limit,filters,audience):
        assert space==serialized and vector==[1.,0.]
        assert filters=={'provider':'apple_photos','level':'L1','media_type':'video','orientation':'landscape'}
        assert audience=='operator' and query==''
        return {'matches':[{'node_id':key,'asset_id':asset,'revision':'r1','observation':payload}
            for key in ('sequence-fixture','wrong-space-fixture')]}
    monkeypatch.setattr(native.retrieval,'search',search)
    result=native.perception.search_sequences('sampled scene','landscape')
    assert [m['node_id'] for m in result['matches']]==['sequence-fixture']
    assert result['relevance_validated'] is False
    with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
    assert native.perception.search_sequences('sampled scene','landscape')['matches']==[]

def test_card_projection_distinguishes_sequence_and_frame_vectors(native):
    import json
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    sequence={'predicate':'sampled_video_sequence_embedding','value':'Encoded evidence','level':'L1','coverage':'ordered_sampled_frames'}
    space=json.dumps({'model':'fixture','dimensions':2,'modality':'sampled_video_sequence'},sort_keys=True)
    with native.r.db() as db:
        native.retrieval._write(db,'test:sequence',asset,'r1',space,'L1','apple_photos',sequence,[1.,0.])
    card=native.perception.enrich_cards([native.r.get(asset)])[0]
    evidence=card['context']['intelligence']
    assert evidence['layers']['video_sequence']['vectors']==1
    assert evidence['layers']['L1']['vectors']==0
    assert evidence['layers']['L3_visual']['vectors']==0
    assert evidence['sequence_state']=='available'
    assert evidence['continuous_motion']=='not_verified'
    native.discover(agent,reference('r2'))
    card=native.perception.enrich_cards([native.r.get(asset)])[0]
    assert card['context']['intelligence']['layers']['video_sequence']['vectors']==0
    with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
    card=native.perception.enrich_cards([native.r.get(asset)])[0]
    assert 'intelligence' not in card['context']

def test_interactive_query_retries_only_explicit_busy_refusal(native,monkeypatch):
    import io,json,pytest
    from urllib.error import HTTPError
    import bridge.perception as module
    sleeps=[];calls=[]
    monkeypatch.setattr(module.time,'sleep',lambda delay:sleeps.append(delay))
    def busy_once(path,body):
        calls.append((path,body))
        if len(calls)==1:
            raise HTTPError('http://fixture',503,'Busy',{},io.BytesIO(b'{"error":"Local encoder busy"}'))
        return {'vectors':[[1.,0.]]}
    monkeypatch.setattr(native.perception,'call',busy_once)
    assert native.perception.interactive_query('test')['vectors']==[[1.,0.]]
    assert len(calls)==2 and sleeps==[2]
    def unavailable(path,body):
        raise HTTPError('http://fixture',503,'Unavailable',{},io.BytesIO(b'{"error":"Local encoder unavailable"}'))
    monkeypatch.setattr(native.perception,'call',unavailable)
    with pytest.raises(HTTPError):native.perception.interactive_query('test')
    assert len(sleeps)==1

def test_encoder_admission_foreground_precedes_waiting_background():
    from bridge.perception import EncoderAdmission
    import threading
    gate=EncoderAdmission();order=[];waiting=threading.Event()
    def background():
        with gate.acquire(timeout=3):order.append('background')
    def foreground():
        with gate.foreground():
            waiting.set()
            with gate.acquire(timeout=3):order.append('foreground')
    with gate.acquire():
        a=threading.Thread(target=background);a.start()
        b=threading.Thread(target=foreground);b.start()
        assert waiting.wait(2)
        assert order==[]
    a.join(4);b.join(4)
    assert not a.is_alive() and not b.is_alive()
    assert order==['foreground','background']
    assert not gate.active and gate.foreground_waiters==0

def test_query_cache_exact_space_and_bounded_memory(native,monkeypatch):
    monkeypatch.setenv('MEDIA_QUERY_CACHE','1')
    space={'model':'fixture','dimensions':2,'modality':'shared_text_visual','prompt_version':'search-query-v1-media-unprefixed','revision':'r1'}
    calls=[]
    def call(path,body=None):
        if path=='/space':return dict(space)
        calls.append(body['query'])
        return {'space':dict(space),'vectors':[[1.,0.]]}
    monkeypatch.setattr(native.perception,'call',call)
    p=native.perception
    assert p.interactive_query('one')['vectors']==[[1.,0.]]
    assert not p.query_metrics.value['cache_hit']
    result=p.interactive_query('one')
    assert p.query_metrics.value['cache_hit'] and calls==['one']
    result['vectors'][0][0]=0
    assert p.interactive_query('one')['vectors']==[[1.,0.]]
    space['revision']='r2'
    p.interactive_query('one')
    assert not p.query_metrics.value['cache_hit'] and len(calls)==2
    for i in range(70):p.interactive_query(str(i))
    assert len(p.query_cache)==64
    assert all(len(k[0])==64 for k in p.query_cache)
    key=next(reversed(p.query_cache))
    _,v=p.query_cache[key];p.query_cache[key]=(-1e9,v)
    p.interactive_query('69')
    assert not p.query_metrics.value['cache_hit']

def test_query_cache_coalesces_concurrent_identical_misses(native,monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setenv('MEDIA_QUERY_CACHE','1')
    p=native.perception
    space={'model':'fixture','dimensions':2,'modality':'shared_text_visual','prompt_version':'search-query-v1-media-unprefixed','revision':'r1'}
    first_started=threading.Event()
    second_space=threading.Event()
    duplicate=threading.Event()
    release=threading.Event()
    lock=threading.Lock();calls=[];lookups=[]
    def call(path,body=None):
        with lock:
            if path=='/space':
                lookups.append(1)
                if len(lookups)>=2:second_space.set()
                return dict(space)
            calls.append(body['query'])
            if len(calls)>1:duplicate.set()
            first_started.set()
        assert release.wait(5)
        return {'space':dict(space),'vectors':[[1.,0.]]}
    monkeypatch.setattr(p,'call',call)
    def query():
        return p.interactive_query('same'),dict(p.query_metrics.value)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first=executor.submit(query)
        try:
            assert first_started.wait(3)
            second=executor.submit(query)
            assert second_space.wait(3)
            duplicate.wait(.5)
        finally:release.set()
        results=[first.result(5),second.result(5)]
    assert calls==['same']
    assert all(result['vectors']==[[1.,0.]] for result,_ in results)
    assert sorted(metrics['cache_hit'] for _,metrics in results)==[False,True]


def test_query_cache_reports_encoder_attempts_and_warm_hit(native,monkeypatch):
    monkeypatch.setenv('MEDIA_QUERY_CACHE','1')
    p=native.perception
    space={'model':'fixture','dimensions':2,'modality':'shared_text_visual','prompt_version':'search-query-v1-media-unprefixed','revision':'r1'}
    calls=[]
    def http(path,body=None):
        calls.append(path)
        if path=='/space':return dict(space)
        assert path=='/query'
        return {'space':dict(space),'vectors':[[1.,0.]]}
    monkeypatch.setattr(p,'_call',http)
    p.interactive_query('fixture')
    cold=dict(p.query_metrics.value)
    assert cold['encoder_attempts']==1
    assert cold['admission_wait_ms']>=0 and cold['encoder_http_ms']>=0
    assert cold['query_ms']>=cold['encoder_http_ms']
    p.interactive_query('fixture')
    warm=dict(p.query_metrics.value)
    assert warm['cache_hit'] and warm['encoder_attempts']==0
    assert warm['admission_wait_ms']==warm['encoder_http_ms']==0
    assert calls==['/space','/query','/space']

def test_new_semantic_contract_requires_complete_frames(native,monkeypatch):
    import json
    monkeypatch.setenv('MEDIA_STRICT_FRAME_EVIDENCE','1')
    monkeypatch.setenv('MEDIA_SAMPLED_EVENTS','1')
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    original=native.r.ollama
    attempts=[]
    def model(endpoint,body=None,**kwargs):
        result=original(endpoint,body,**kwargs)
        if endpoint=='/api/chat':
            value=json.loads(result['message']['content'])
            attempts.append(1)
            if len(attempts)==1:value['frames']=[]
            value['sampled_change']=None
            result['message']['content']=json.dumps(value)
        return result
    monkeypatch.setattr(native.r,'ollama',model)
    async def run():
        job=await native.analyze(asset)
        claimed=native.claim(agent)['job']
        assert claimed['sampling']['strict_frame_evidence']=='v1'
        native.accept(agent,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        report=native.r.job(job['key'])['result']
        assert len(attempts)==2
        assert report['frame_observation_count']==3
        assert report['sampled_change_assessment']=='no_supported_change'
        assert not any(o['predicate']=='sampled_visual_change' for o in report['observations'])
    asyncio.run(run())


def test_short_visual_window_reuses_exact_baseline_without_inference(native,monkeypatch):
    import json,time
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    space={'model':'fixture','dimensions':2}
    def encoder(path,body=None):
        if path=='/space':return space
        assert path=='/images'
        return {'space':space,'vectors':[[1.,0.]]*len(body['frames'])}
    monkeypatch.setattr(native.perception,'call',encoder)
    policy=IndexingPolicy(enabled=True,temporal_depth=True,concept_tags=False)
    async def run():
        with native.r.db() as db:
            db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
            db.execute('UPDATE indexing_policy SET payload=?',(policy.model_dump_json(),))
        assert await native.indexer.base_step(policy)
        job=native.claim(agent)['job']
        key=job['key']
        native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            assert db.execute('SELECT state FROM media_analysis WHERE key=?',(key,)).fetchone()[0]=='completed'
            db.execute("UPDATE indexing_progress SET state='indexed' WHERE job_key=?",(key,))
            db.execute("UPDATE retrieval_records SET vector=NULL WHERE id=?",(key+':visual:1',))
        assert native.indexer.depth.reuse_full_window_visual(policy)==0
        with native.r.db() as db:
            vector=db.execute("SELECT vector FROM retrieval_records WHERE id=?",(key+':visual:0',)).fetchone()[0]
            db.execute("UPDATE retrieval_records SET vector=? WHERE id=?",(vector,key+':visual:1'))
            db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'perception','stopped',1,NULL,0)",(asset,'r1'))
        assert native.indexer.depth.reuse_full_window_visual(policy)==0
        with native.r.db() as db:
            db.execute("UPDATE temporal_depth_jobs SET state='pending' WHERE asset_id=?",(asset,))
            before=db.execute('SELECT count(*) FROM retrieval_records').fetchone()[0]
        assert native.indexer.depth.reuse_full_window_visual(policy)==1
        assert native.indexer.depth.reuse_full_window_visual(policy)==0
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM retrieval_records').fetchone()[0]==before
            rows=db.execute("SELECT kind,state,job_key FROM temporal_depth_jobs ORDER BY kind").fetchall()
            assert [tuple(r) for r in rows]==[('perception','completed',key),('understanding','pending',None)]
            assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==1
        native.discover(agent,reference('r2'))
        assert native.indexer.depth.reuse_full_window_visual(policy)==0
    asyncio.run(run())


def test_short_cloud_visual_reuse_without_baseline_or_new_media_request(native,monkeypatch):
    import json,time
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    space={'model':'fixture','dimensions':2}
    def encoder(path,body=None):
        if path=='/space':return space
        assert path=='/images'
        return {'space':space,'vectors':[[1.,0.]]*len(body['frames'])}
    monkeypatch.setattr(native.perception,'call',encoder)
    policy=IndexingPolicy(enabled=True,temporal_depth=True,concept_tags=False)
    async def run():
        initial=await native.analyze(asset,purpose='perception')
        assert native.claim(owner)['job']['key']==initial['key']
        native.fail_sampling(owner,initial['key'],'source_network_required')
        cloud=await native.analyze(asset,purpose='perception',expected_owner=owner,expected_revision='r1',network_retry=True)
        key=cloud['key']
        assert native.claim(owner,key)['job']['key']==key
        native.accept(owner,key,frames())
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(key)['state']=='completed'
        with native.r.db() as db:
            assert not db.execute("SELECT 1 FROM indexing_progress WHERE asset_id=?",(asset,)).fetchone()
            original=db.execute('SELECT payload FROM native_jobs WHERE key=?',(key,)).fetchone()[0]
            altered=json.loads(original);altered['sampling'].pop('user_network_retry')
            db.execute('UPDATE native_jobs SET payload=? WHERE key=?',(json.dumps(altered),key))
            before=db.execute('SELECT count(*) FROM retrieval_records').fetchone()[0]
        assert native.indexer.depth.reuse_full_window_visual(policy)==0
        with native.r.db() as db:
            db.execute('UPDATE native_jobs SET payload=? WHERE key=?',(original,key))
            db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'perception','stopped',0,NULL,0)",(asset,'r1'))
        assert native.indexer.depth.reuse_full_window_visual(policy)==0
        with native.r.db() as db:db.execute("UPDATE temporal_depth_jobs SET state='pending' WHERE asset_id=?",(asset,))
        def forbidden(*args,**kwargs):raise AssertionError('No new source or inference request')
        monkeypatch.setattr(native,'analyze',forbidden)
        monkeypatch.setattr(native.perception,'call',forbidden)
        assert native.indexer.depth.reconcile_visual_reuse_page(policy)==1
        assert native.indexer.depth.reuse_full_window_visual(policy)==0
        with native.r.db() as db:
            assert tuple(db.execute("SELECT state,job_key FROM temporal_depth_jobs WHERE kind='perception'").fetchone())==('completed',key)
            assert db.execute('SELECT count(*) FROM retrieval_records').fetchone()[0]==before
            assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==2
        native.discover(owner,reference('r2'))
        assert native.indexer.depth.reuse_full_window_visual(policy)==0
    asyncio.run(run())


def test_shared_short_semantics_one_inference_both_scopes(native,monkeypatch):
    import json,time
    monkeypatch.setenv('MEDIA_SHARED_SHORT_SEMANTICS','1')
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,temporal_depth=True,semantic_enrichment=True)
    calls=[];original=native.r.ollama
    def model(endpoint,body=None,**kwargs):
        if endpoint in ('/api/chat','/api/embed'):calls.append((endpoint,body))
        return original(endpoint,body,**kwargs)
    monkeypatch.setattr(native.r,'ollama',model)
    async def run():
        with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        assert await native.indexer.enrich(policy)
        job=native.claim(agent)['job'];key=job['key']
        assert job['sampling']['shared_short_semantics']=='v1'
        assert job['sampling']['strict_frame_evidence']=='v1'
        assert 'temporal_depth' not in job['sampling']
        assert (await native.analyze(asset,purpose='understanding',depth_window=(0,10),shared_semantics=True))['key']==key
        native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        report=native.r.job(key)['result']
        observations=report['observations']
        l0=next(o for o in observations if o['level']=='L0')
        l1=next(o for o in observations if o['level']=='L1')
        assert l0['value']==l1['value'] and l0['evidence_ids']==l1['evidence_ids']
        assert (l0['start_seconds'],l0['end_seconds'])==(l1['start_seconds'],l1['end_seconds'])
        assert l1['predicate']=='sampled_interval_description' and l1['coverage']=='sampled_frames'
        assert len([o for o in observations if o['level']=='L3'])==3
        assert len([1 for endpoint,_ in calls if endpoint=='/api/chat'])==1
        assert len([b for endpoint,b in calls if endpoint=='/api/embed'])==1
        assert len(next(b['input'] for endpoint,b in calls if endpoint=='/api/embed'))==2
        with native.r.db() as db:
            native.indexer.depth.reconcile(db)
            row=db.execute("SELECT state,job_key FROM temporal_depth_jobs WHERE kind='understanding'").fetchone()
            assert tuple(row)==('completed',key)
            assert db.execute("SELECT count(*) FROM retrieval_records WHERE vector IS NOT NULL AND level='L1'").fetchone()[0]==1
            assert db.execute("SELECT count(*) FROM media_analysis").fetchone()[0]==1
    asyncio.run(run())


def test_temporal_selection_does_not_block_loop_or_reserve_after_policy_change(native,monkeypatch):
    import threading
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,temporal_depth=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','pending',0,NULL,0)",(asset,'r1'))
    entered=threading.Event()
    release=threading.Event()
    def select(*args):
        entered.set()
        assert release.wait(2)
        return ((asset,'r1',0,'understanding',10.),policy.model_dump_json())
    monkeypatch.setattr(native.indexer.depth,'select_candidate',select)
    async def run():
        task=asyncio.create_task(native.indexer.depth.step(policy,'understanding'))
        try:
            assert await asyncio.to_thread(entered.wait,1)
            assert not task.done()
            with native.r.db() as db:
                db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=False).model_dump_json(),))
            release.set()
            assert await task is False
            with native.r.db() as db:
                assert tuple(db.execute('SELECT state,attempts FROM temporal_depth_jobs').fetchone())==('pending',0)
                assert db.execute('SELECT count(*) FROM native_jobs').fetchone()[0]==0
        finally:release.set()
    asyncio.run(run())


def test_temporal_selection_cancel_does_not_leave_starting_lease(native,monkeypatch):
    import threading
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,temporal_depth=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','pending',0,NULL,0)",(asset,'r1'))
    entered=threading.Event()
    release=threading.Event()
    def select(*args):
        entered.set()
        assert release.wait(2)
        return ((asset,'r1',0,'understanding',10.),policy.model_dump_json())
    monkeypatch.setattr(native.indexer.depth,'select_candidate',select)
    async def run():
        task=asyncio.create_task(native.indexer.depth.step(policy,'understanding'))
        try:
            assert await asyncio.to_thread(entered.wait,1)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            try:await task
            except asyncio.CancelledError:pass
            else:raise AssertionError('Cancellation lost')
            with native.r.db() as db:
                assert tuple(db.execute('SELECT state,attempts FROM temporal_depth_jobs').fetchone())==('pending',0)
                assert db.execute('SELECT count(*) FROM native_jobs').fetchone()[0]==0
        finally:release.set()
    asyncio.run(run())


def test_temporal_reservation_defers_on_database_writer_contention(native,monkeypatch):
    import time
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,temporal_depth=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','pending',0,NULL,0)",(asset,'r1'))
    monkeypatch.setattr(native.indexer.depth,'select_candidate',
        lambda *args:((asset,'r1',0,'understanding',10.),policy.model_dump_json()))
    async def run():
        with native.r.db() as writer:
            writer.execute('BEGIN IMMEDIATE')
            start=time.monotonic()
            assert await native.indexer.depth.step(policy,'understanding') is False
            assert time.monotonic()-start<2
            assert tuple(writer.execute('SELECT state,attempts FROM temporal_depth_jobs').fetchone())==('pending',0)
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM native_jobs').fetchone()[0]==0
    asyncio.run(run())


def test_shared_short_temporal_admission_links_baseline_and_respects_stops(native,monkeypatch):
    import time
    monkeypatch.setenv('MEDIA_SHARED_SHORT_SEMANTICS','1')
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,temporal_depth=True,semantic_enrichment=True)
    async def run():
        with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        assert await native.indexer.depth.step(policy,'understanding')
        job=native.claim(agent)['job'];key=job['key']
        assert job['sampling']['shared_short_semantics']=='v1'
        with native.r.db() as db:
            assert tuple(db.execute('SELECT state,job_key FROM semantic_enrichment').fetchone())==('queued',key)
            db.execute("UPDATE semantic_enrichment SET state='stopped'")
        other=await native.analyze(asset,purpose='understanding',depth_window=(0,10),shared_semantics=True)
        assert other['key']!=key
        with native.r.db() as db:
            assert tuple(db.execute('SELECT state,job_key FROM semantic_enrichment').fetchone())==('stopped',key)
            raw=db.execute('SELECT payload FROM native_jobs WHERE key=?',(other['key'],)).fetchone()[0]
            assert 'shared_short_semantics' not in __import__('json').loads(raw)['sampling']
    asyncio.run(run())


def test_historical_short_semantic_projection_is_revision_bound_and_inference_free(native,monkeypatch):
    import json,time
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,temporal_depth=True)
    async def run():
        job=await native.analyze(asset)
        key=job['key']
        native.claim(agent)
        native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        original=native.r.job(key)['result']
        assert original['frame_observation_count']==3
        def forbidden(*args,**kwargs):raise AssertionError('No inference permitted during historical projection')
        monkeypatch.setattr(native.r,'ollama',forbidden)
        monkeypatch.setattr(native,'analyze',forbidden)
        identity=key+':short-interval-v1'
        assert native.indexer.depth.reconcile_historical_semantics(policy)==1
        assert native.r.job(key)['result']==original
        with native.r.db() as db:
            assert native.retrieval.short_projection_valid(db,identity)
            root=db.execute('SELECT payload,vector,space FROM retrieval_records WHERE id=?',(key+':0',)).fetchone()
            derived=db.execute('SELECT payload,vector,space FROM retrieval_records WHERE id=?',(identity,)).fetchone()
            a,b=json.loads(root[0]),json.loads(derived[0])
            assert b=={**a,'level':'L1','predicate':'sampled_interval_description'}
            assert tuple(root[1:])==tuple(derived[1:])
            assert tuple(db.execute("SELECT state,job_key FROM temporal_depth_jobs WHERE kind='understanding'").fetchone())==('completed',key)
            assert db.execute('SELECT count(*) FROM semantic_observations').fetchone()[0]==4
        assert native.indexer.depth.reconcile_historical_semantics(policy)==0
        matches=native.retrieval.search(root[2],[1.,0.],'',20,{'level':'L1'})['matches']
        match=next(m for m in matches if m['node_id']==identity)
        assert match['projection']=={'version':'short-interval-v1','source_record_id':key+':0','independent_evidence':False}
        with native.r.db() as db:
            db.execute("INSERT OR REPLACE INTO context_nodes VALUES(?,0)",(key+':2',))
            assert not native.retrieval.short_projection_valid(db,identity)
        assert not any(m['node_id']==identity for m in native.retrieval.search(root[2],[1.,0.],'',20,{'level':'L1'})['matches'])
        native.indexer.depth._projection_cursor=''
        native.indexer.depth.reconcile_historical_semantics(policy)
        with native.r.db() as db:
            assert db.execute('SELECT 1 FROM retrieval_records WHERE id=?',(identity,)).fetchone() is None
            assert db.execute('SELECT state FROM short_semantic_projections WHERE id=?',(identity,)).fetchone()[0]=='invalidated'
            assert db.execute("SELECT state FROM temporal_depth_jobs WHERE kind='understanding'").fetchone()[0]=='review_required'
    asyncio.run(run())


def test_historical_projection_refuses_stopped_or_missing_evidence(native):
    import time
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,temporal_depth=True)
    async def run():
        job=await native.analyze(asset);key=job['key']
        native.claim(agent);native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','stopped',1,NULL,0)",(asset,'r1'))
        assert native.indexer.depth.reconcile_historical_semantics(policy)==0
        with native.r.db() as db:
            db.execute("UPDATE temporal_depth_jobs SET state='pending'")
            db.execute("UPDATE retrieval_records SET vector=NULL WHERE id=?",(key+':2',))
        native.indexer.depth._semantic_after=0
        native.indexer.depth._semantic_cursor=''
        assert native.indexer.depth.reconcile_historical_semantics(policy)==0
        with native.r.db() as db:
            assert db.execute("SELECT count(*) FROM short_semantic_projections").fetchone()[0]==0
            assert db.execute("SELECT state FROM temporal_depth_jobs").fetchone()[0]=='pending'
    asyncio.run(run())


def test_historical_semantic_activation_requires_explicit_owner_authorization(native,monkeypatch):
    from fastapi import FastAPI,HTTPException
    from fastapi.testclient import TestClient
    from bridge.progressive import install
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native.indexer,auth)
    path='/api/media/index/historical-semantics/activate'
    monkeypatch.delenv('MEDIA_HISTORICAL_SHORT_SEMANTICS',raising=False)
    with TestClient(app) as c:
        assert c.post(path,headers={'x-owner':'yes'}).status_code==409
        monkeypatch.setenv('MEDIA_HISTORICAL_SHORT_SEMANTICS','1')
        assert c.post(path).status_code==401
        with native.r.db() as db:
            assert not db.execute("SELECT 1 FROM retrieval_metadata WHERE key='historical_short_semantics_v1'").fetchone()
        assert c.post(path,headers={'x-owner':'yes'}).json()['enabled'] is True
        with native.r.db() as db:
            assert db.execute("SELECT value FROM retrieval_metadata WHERE key='historical_short_semantics_v1'").fetchone()[0]=='enabled'


def test_manifest_semantic_priority_targets_dual_gaps_and_falls_back(native,monkeypatch):
    import time
    monkeypatch.setenv('MEDIA_SHARED_SHORT_SEMANTICS','1')
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    agent=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(3):
        data=reference().model_dump()
        data['assets'][0].update(local_identifier=f'priority-local{i}',cloud_identifier=f'priority-cloud{i}')
        ids.append(native.discover(agent,Discovery.model_validate(data))['assets'][0]['asset_id'])
    long,stopped,short=sorted(ids)
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,temporal_depth=True)
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        db.execute("UPDATE native_assets SET payload=json_set(payload,'$.duration',60) WHERE asset_id=?",(long,))
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','stopped',1,NULL,0)",(stopped,'r1'))
    native.indexer.manifest_page(policy)
    async def run():
        assert await native.indexer.enrich(policy,prefer_manifest_gaps=True)
        job=native.claim(agent)['job']
        assert job['asset_id']==short and job['sampling']['shared_short_semantics']=='v1'
        native.accept(agent,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            db.execute('UPDATE enrichment_admission SET updated=0')
        assert await native.indexer.enrich(policy,prefer_manifest_gaps=True)
        other=native.claim(agent)['job']
        assert other['asset_id']==long
        assert 'shared_short_semantics' not in other['sampling']
        with native.r.db() as db:
            assert db.execute("SELECT state FROM temporal_depth_jobs WHERE asset_id=? AND kind='understanding'",(stopped,)).fetchone()[0]=='stopped'
    asyncio.run(run())


def test_expired_native_work_recovery_preserves_live_and_stopped_jobs(native):
    import time
    agent=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(4):
        data=reference().model_dump()
        data['assets'][0].update(local_identifier=f'recover-local{i}',cloud_identifier=f'recover-cloud{i}')
        ids.append(native.discover(agent,Discovery.model_validate(data))['assets'][0]['asset_id'])
    async def run():
        keys=[(await native.analyze(a))['key'] for a in ids]
        now=time.time()
        with native.r.db() as db:
            for key,state in zip(keys,['sampling','running','running','cancelled']):
                db.execute('UPDATE media_analysis SET state=?,updated=? WHERE key=?',(state,now-1000,key))
                db.execute('UPDATE native_jobs SET lease_until=? WHERE key=?',(now-1,key))
        native.active_batches[keys[2]]='semantic'
        assert native.recover_expired_work()=={'expired_leases':1,'orphaned_inference':1}
        with native.r.db() as db:
            assert [db.execute('SELECT state FROM media_analysis WHERE key=?',(key,)).fetchone()[0] for key in keys]==['queued','interrupted','running','cancelled']
        assert native.recover_expired_work()=={'expired_leases':0,'orphaned_inference':0}
    asyncio.run(run())


def test_vector_repair_does_not_restore_deactivated_evidence(native,monkeypatch):
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    async def run():
        job=await native.analyze(asset);key=job['key']
        native.claim(agent);native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            db.execute("UPDATE retrieval_records SET vector=NULL WHERE id=?",(key+':0',))
            db.execute("INSERT OR REPLACE INTO context_nodes VALUES(?,0)",(key+':0',))
        assert native.repair_vectors(IndexingPolicy(enabled=True,semantic_enrichment=True))==0
        with native.r.db() as db:
            assert db.execute('SELECT vector FROM retrieval_records WHERE id=?',(key+':0',)).fetchone()[0] is None
    asyncio.run(run())


def test_due_visual_retry_and_partner_preference(native,monkeypatch):
    import time
    agent=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(3):
        data=reference().model_dump()
        data['assets'][0].update(local_identifier=f'retry-local{i}',cloud_identifier=f'retry-cloud{i}')
        ids.append(native.discover(agent,Discovery.model_validate(data))['assets'][0]['asset_id'])
    fresh,partner,retry=sorted(ids)
    policy=IndexingPolicy(enabled=True)
    async def analyze(asset_id,**kwargs):
        seen.append(asset_id)
        return {'key':asset_id,'state':'queued'}
    seen=[]
    monkeypatch.setattr(native,'analyze',analyze)
    async def run():
        with native.r.db() as db:
            db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
            db.execute("INSERT INTO indexing_progress VALUES(?,?,'retry_pending',1,0,NULL,NULL,?)",(retry,'r1',time.time()))
        assert await native.indexer.base_step(policy,preferred_asset=partner,prefer_retry=True)
        assert seen==[retry]
        assert await native.indexer.base_step(policy,preferred_asset=partner)
        assert seen==[retry,partner]
        assert await native.indexer.base_step(policy)
        assert seen==[retry,partner,fresh]
    asyncio.run(run())


def test_native_inference_timeout_is_classified(native,monkeypatch):
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    async def run():
        job=await native.analyze(asset);key=job['key']
        native.claim(agent)
        def timeout(*args,**kwargs):raise TimeoutError('fixture')
        monkeypatch.setattr(native,'vision',timeout)
        native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            state,error=db.execute('SELECT state,error FROM media_analysis WHERE key=?',(key,)).fetchone()
            assert state=='error' and error=='Transient local inference transport failure; retry eligible'
    asyncio.run(run())


def test_vector_priority_reserves_temporal_repair_retry_and_dual_gap_turns(native,monkeypatch):
    monkeypatch.setenv('MEDIA_VECTOR_GAP_PRIORITY','1')
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    events=[]
    async def ready():return True
    async def enrich(policy,**kwargs):events.append(('enrich',kwargs));return True
    async def temporal(policy,kind):events.append(('temporal',kind));return True
    async def repair(policy):events.append(('repair',None));return True
    monkeypatch.setattr(native.indexer,'refresh_configuration',ready)
    monkeypatch.setattr(native.indexer,'enrich',enrich)
    monkeypatch.setattr(native.indexer.depth,'step',temporal)
    monkeypatch.setattr(native.indexer,'repair_frame_descriptions',repair)
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,temporal_depth=True)
    async def run():
        for phase in range(8):
            with native.r.db() as db:
                db.execute('UPDATE indexing_lane SET turn=2 WHERE id=1')
                db.execute("INSERT OR REPLACE INTO lane_admission VALUES('semantic',?)",(phase,))
            await native.indexer.pipeline_step(policy)
        assert [x[0] for x in events]==['enrich','temporal','enrich','repair','enrich','temporal','enrich','enrich']
        assert events[0][1]['prefer_manifest_gaps'] and events[4][1]['prefer_manifest_gaps']
        assert events[7][1]['prefer_retry']
    asyncio.run(run())


def test_host_model_gate_serializes_background_without_blocking_query(native,monkeypatch):
    import json,threading,urllib.request
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    semantic_started=threading.Event()
    release_semantic=threading.Event()
    visual_waiting=threading.Event()
    visual_started=threading.Event()
    class Reply:
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def read(self,n):return json.dumps({'message':{'content':'fixture'},'load_duration':2000000,'eval_count':12}).encode()
    def vision(req,timeout):
        semantic_started.set()
        assert release_semantic.wait(5)
        return Reply()
    def encoder(path,body):
        if path=='/images':visual_started.set()
        return {'vectors':[[1.,0.]]}
    monkeypatch.setattr(urllib.request,'urlopen',vision)
    monkeypatch.setattr(native.perception,'_call',encoder)
    def visual():
        visual_waiting.set()
        return native.perception.call('/images',{'frames':[]})
    with ThreadPoolExecutor(max_workers=3) as executor:
        semantic=executor.submit(native.vision,'host','/api/chat',{})
        try:
            assert semantic_started.wait(2)
            waiting=executor.submit(visual)
            assert visual_waiting.wait(2)
            assert not visual_started.wait(.15)
            query=executor.submit(native.perception.call,'/query',{'query':'fixture'})
            assert query.result(2)['vectors']==[[1.,0.]]
        finally:release_semantic.set()
        assert semantic.result(2)['_bridge_model_timing']['load_duration_ms']==2.
        assert visual_started.wait(2)
        result=waiting.result(2)
        assert result['_bridge_model_timing']['host_wait_ms']>0
        assert result['_bridge_model_timing']['service_ms']>=0


def test_mlx_provenance_preserves_canonical_space_and_validates_revision(native):
    import pytest
    execution={'engine':'mlx','mlx_version':'0.32.5','mlx_vlm_version':'0.8.4','precision':'bfloat16',
        'device':'metal','checkpoint':'fixture-rev','visual_token_budget':'checkpoint_default',
        'compatibility':'canonical-space-qualified-v1'}
    result={'space':{'revision':'fixture-rev'},'execution':execution}
    assert native.perception.execution_provenance(result)=={'encoder_execution':execution}
    assert native.perception.execution_provenance({'space':result['space']})=={}
    with pytest.raises(ValueError):native.perception.execution_provenance({**result,'execution':{**execution,'checkpoint':'other'}})
    with pytest.raises(ValueError):native.perception.execution_provenance({**result,'execution':{**execution,'visual_token_budget':'70'}})

def test_live_dual_gap_priority_when_manifest_is_empty(native,monkeypatch):
    import time
    monkeypatch.setenv('MEDIA_SHARED_SHORT_SEMANTICS','1')
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    agent=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(3):
        data=reference().model_dump()
        data['assets'][0].update(local_identifier=f'live-gap-local{i}',cloud_identifier=f'live-gap-cloud{i}')
        ids.append(native.discover(agent,Discovery.model_validate(data))['assets'][0]['asset_id'])
    long,stopped,short=sorted(ids)
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,temporal_depth=True)
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        db.execute("UPDATE native_assets SET payload=json_set(payload,'$.duration',60) WHERE asset_id=?",(long,))
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','stopped',1,NULL,0)",(stopped,'r1'))
        assert db.execute('SELECT count(*) FROM intelligence_manifest').fetchone()[0]==0
    async def run():
        assert await native.indexer.enrich(policy,prefer_manifest_gaps=True)
        job=native.claim(agent)['job']
        assert job['asset_id']==short
        assert job['sampling']['shared_short_semantics']=='v1'
        native.accept(agent,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            db.execute('UPDATE enrichment_admission SET updated=0')
            assert db.execute("SELECT count(*) FROM retrieval_records WHERE asset_id=? AND level IN ('L0','L1') AND vector IS NOT NULL",(short,)).fetchone()[0]==2
        assert await native.indexer.enrich(policy,prefer_manifest_gaps=True)
        assert native.claim(agent)['job']['asset_id']==long
    asyncio.run(run())

def test_frontier_skips_existing_evidence_and_stopped_or_active_sources(native,monkeypatch):
    import time
    monkeypatch.setattr(native.perception,'call',lambda path,body=None: {'model':'fixture','dimensions':2})
    agent=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(6):
        ref=reference().model_dump()
        ref['assets'][0].update(local_identifier=f'frontier-local{i}',cloud_identifier=f'frontier-cloud{i}')
        ids.append(native.discover(agent,Discovery.model_validate(ref))['assets'][0]['asset_id'])
    known,stopped,active,stale,unseen,orphan=sorted(ids)
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        # An unowned current vector cannot suppress legitimate acquisition.
        db.execute("INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload,vector,synced) VALUES(?,?,?,?,?,?,?,?,0)",
                   ('orphan:visual:0',orphan,'r1','fixture','L3','apple_photos','{}',b'abcd'))
        db.execute("INSERT INTO semantic_enrichment VALUES(?,?, 'stopped',1,NULL,0)",(stopped,'r1'))
        db.execute("INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload,vector,synced) VALUES(?,?,?,?,?,?,?,?,1)",
                   ('stale:visual:0',stale,'r0','fixture','L3','apple_photos','{}',b'abcd'))
    async def run():
        owned=await native.analyze(known,purpose='perception')
        with native.r.db() as db:
            db.execute("UPDATE media_analysis SET state='completed' WHERE key=?",(owned['key'],))
            db.execute("INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload,vector,synced) VALUES(?,?,?,?,?,?,?,?,0)",
                       (owned['key']+':visual:0',known,'r1','fixture','L3','apple_photos','{}',b'abcd'))
        await native.analyze(active,purpose='perception')
        policy=IndexingPolicy(enabled=True)
        assert await native.indexer.base_step(policy,frontier_only=True)
        with native.r.db() as db:
            assert db.execute('SELECT asset_id FROM indexing_progress').fetchone()[0]==stale
        assert await native.indexer.base_step(policy,frontier_only=True)
        with native.r.db() as db:
            assert {r[0] for r in db.execute('SELECT asset_id FROM indexing_progress')}=={stale,unseen}
        assert await native.indexer.base_step(policy,frontier_only=True)
        with native.r.db() as db:
            assert {r[0] for r in db.execute('SELECT asset_id FROM indexing_progress')}=={stale,unseen,orphan}
        assert not await native.indexer.base_step(policy,frontier_only=True)
    asyncio.run(run())


def test_acquisition_cooldown_filters_temporal_semantic_and_prepared_admission(native,monkeypatch):
    import time,asyncio
    from bridge.prepared_media import PreparedMedia
    from bridge.progressive import IndexingPolicy
    from test_native_agents import reference
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    native.prepared=PreparedMedia(native)
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,temporal_depth=True,semantic_enrichment=True,prepared_media=True,include_screen_media=True)
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),owner))
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        db.execute('INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)',(owner,asset,'r1','source_network_required',1,time.time()+3600))
    indexer=native.indexer
    q,args=indexer.depth.eligible(policy)
    with native.r.db() as db:assert not db.execute(q,args).fetchall()
    assert not native.prepared.candidates('frames')
    assert len(native.prepared.candidates('poster',owner))==1
    assert not asyncio.run(indexer.enrich(policy))
    with native.r.db() as db:
        q,args=indexer.depth.eligible(policy,online=False)
        assert len(db.execute(q,args).fetchall())==1
        db.execute('UPDATE source_acquisition_failures SET next_attempt=0')
    assert native.prepared.candidates('frames')


def test_discovery_count_does_not_compute_full_intelligence_status(native,monkeypatch):
    agent=native.pair('Mac')['agent_id']
    native.discover(agent,reference())
    expected=native.indexer.status()['eligible_asset_count']
    def fail():raise AssertionError('Full status should not be called for discovery')
    monkeypatch.setattr(native.indexer,'status',fail)
    assert native.discovery_status(agent)['eligible_asset_count']==expected


def test_inspection_distinguishes_network_deferred_from_eligible(native):
    import time
    from bridge.native_agents import InspectPage
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,include_screen_media=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        local=db.execute('SELECT local_id FROM native_assets WHERE agent_id=? AND asset_id=?',(agent,asset)).fetchone()[0]
        db.execute('INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)',(agent,asset,'r1','source_network_required',1,time.time()+3600))
    page=InspectPage.model_validate({'assets':[{'local_identifier':local,'revision':'r1'}]})
    assert native.inspect_page(agent,page)['assets'][0]['acquisition_state']=='network required · deferred'
    with native.r.db() as db:
        db.execute('DELETE FROM source_acquisition_failures')
        db.execute('INSERT INTO source_local_observations VALUES(?,?,?,?)',(agent,asset,'r1',time.time()))
    assert native.inspect_page(agent,page)['assets'][0]['acquisition_state']=='local access previously verified'


def test_source_deferral_preserves_base_and_semantic_retry_budgets(native,monkeypatch):
    import time
    from bridge.progressive import acquisition_retry_at
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    job=asyncio.run(native.analyze(asset))
    key=job['key'];now=time.time();deadline=now+3600
    error='Photos sampling: source_network_required; previous observations preserved'
    with native.r.db() as db:
        db.execute("UPDATE media_analysis SET state='error',error=? WHERE key=?",(error,key))
        db.execute('INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)',(agent,asset,'r1','source_network_required',3,deadline))
        db.execute('INSERT INTO indexing_progress VALUES(?,?,?,?,?,?,?,?)',(asset,'r1','queued',3,0,key,None,now))
        db.execute('INSERT INTO semantic_enrichment VALUES(?,?,?,?,?,?)',(asset,'r1','queued',3,key,0))
        assert acquisition_retry_at(db,key,error,now)==deadline
        assert acquisition_retry_at(db,key,'Unrelated model failure',now) is None
    asyncio.run(native.indexer.step())
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    assert not asyncio.run(native.indexer.enrich(IndexingPolicy(enabled=True,semantic_enrichment=True)))
    with native.r.db() as db:
        for table in ('indexing_progress','semantic_enrichment'):
            assert tuple(db.execute('SELECT state,attempts,next_attempt FROM '+table+' WHERE asset_id=?',(asset,)).fetchone())==('retry_pending',2,deadline)
        db.execute("UPDATE indexing_progress SET state='failed',attempts=3 WHERE asset_id=?",(asset,))
        db.execute("UPDATE semantic_enrichment SET state='failed',attempts=3 WHERE asset_id=?",(asset,))
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,?,?,?,?,?,?)",(asset,'r1',0,'perception','failed',3,key,0))
    asyncio.run(native.indexer.step())
    asyncio.run(native.indexer.enrich(IndexingPolicy(enabled=True,semantic_enrichment=True)))
    with native.r.db() as db:
        native.indexer.depth.reconcile(db)
        for table in ('indexing_progress','semantic_enrichment','temporal_depth_jobs'):
            assert tuple(db.execute('SELECT state,attempts,next_attempt FROM '+table+' WHERE asset_id=?',(asset,)).fetchone())==('retry_pending',2,deadline)
        assert db.execute('SELECT attempts FROM source_acquisition_failures').fetchone()[0]==3
        db.execute('DELETE FROM source_acquisition_failures')
        assert acquisition_retry_at(db,key,error,now) is None


def test_poster_loop_is_independent_of_relationship_work(native,monkeypatch):
    indexer=native.indexer
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    policy=IndexingPolicy(enabled=True,prepared_media=True)
    native.retrieval.governor.background_allowed=lambda:True
    monkeypatch.setattr(indexer,'current_policy',lambda:policy)
    monkeypatch.setattr(indexer.prepared_posters,'enabled',lambda:True)
    async def run():
        relationship_entered=asyncio.Event()
        poster_entered=asyncio.Event()
        async def blocked_relationship():
            relationship_entered.set()
            await asyncio.Event().wait()
        async def idle():await asyncio.Event().wait()
        async def poster_step(received):
            assert received==policy
            assert relationship_entered.is_set()
            poster_entered.set()
            return True
        monkeypatch.setattr(indexer,'relationship_loop',blocked_relationship)
        monkeypatch.setattr(indexer,'editorial_loop',idle)
        monkeypatch.setattr(indexer,'step',idle)
        monkeypatch.setattr(indexer,'prepared_poster_step',poster_step)
        task=asyncio.create_task(indexer.run())
        try:
            await asyncio.wait_for(poster_entered.wait(),2)
            assert indexer.prepared_posters.metrics['scheduler_tick_at']>0
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    asyncio.run(run())


def test_poster_reservation_deferral_preserves_candidate_cursor(native,monkeypatch):
    indexer=native.indexer;worker=indexer.prepared_posters
    original=('a','b','c');worker.cursor=original
    monkeypatch.setattr(worker,'enabled',lambda:True)
    def select():
        worker.cursor=('d','e','f')
        native.keyword_busy=True
        return [object()]
    monkeypatch.setattr(worker,'select',select)
    assert not asyncio.run(indexer.prepared_poster_step(IndexingPolicy(enabled=True,prepared_media=True)))
    assert worker.cursor==original
    assert worker.metrics['scheduler_state']=='reservation_busy'
    assert native.keyword_busy


def test_base_reconciliation_does_not_block_async_loop(native,monkeypatch):
    import threading
    entered=threading.Event();release=threading.Event()
    def reconcile():
        entered.set()
        assert release.wait(3)
        return None
    monkeypatch.setattr(native.indexer,'reconcile_indexing_progress',reconcile)
    async def run():
        task=asyncio.create_task(native.indexer.step())
        try:
            assert await asyncio.to_thread(entered.wait,1)
            assert not task.done()
        finally:
            release.set()
            await asyncio.wait_for(task,2)
    asyncio.run(run())


def test_creative_reconciliation_does_not_block_async_loop(native,monkeypatch):
    import threading
    entered=threading.Event();release=threading.Event()
    def propose():
        entered.set()
        assert release.wait(3)
        return True
    monkeypatch.setattr(native.production,'propose_next',propose)
    async def run():
        task=asyncio.create_task(native.indexer.propose_next())
        try:
            assert await asyncio.to_thread(entered.wait,1)
            assert not task.done()
        finally:
            release.set()
        assert await asyncio.wait_for(task,2)
    asyncio.run(run())


def test_recent_capture_priority_respects_cooldown_and_preserves_backlog(native,monkeypatch):
    import time
    agent=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(3):
        ref=reference().model_dump()
        ref['assets'][0].update(local_identifier=f'recent-local{i}',cloud_identifier=f'recent-cloud{i}',creation_date_ms=int((time.time()-i*3600)*1000))
        ids.append(native.discover(agent,Discovery.model_validate(ref))['assets'][0]['asset_id'])
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        db.execute('INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)',(agent,ids[0],'r1','source_network_required',1,time.time()+3600))
    async def run():
        assert await native.indexer.base_step(IndexingPolicy(enabled=True),frontier_only=True)
        with native.r.db() as db:
            assert db.execute('SELECT asset_id FROM indexing_progress').fetchone()[0]==ids[1]
    asyncio.run(run())


def test_frontier_prefers_fresh_source_over_due_cloud_reprobe(native,monkeypatch):
    import time
    agent=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(2):
        ref=reference().model_dump()
        ref['assets'][0].update(local_identifier=f'fresh-source{i}',cloud_identifier=f'fresh-cloud{i}',creation_date_ms=int((time.time()-i*3600)*1000))
        ids.append(native.discover(agent,Discovery.model_validate(ref))['assets'][0]['asset_id'])
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        db.execute('INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)',(agent,ids[0],'r1','source_network_required',1,time.time()-1))
    async def run():
        policy=IndexingPolicy(enabled=True)
        assert await native.indexer.base_step(policy,frontier_only=True)
        with native.r.db() as db:
            assert db.execute('SELECT asset_id FROM indexing_progress').fetchone()[0]==ids[1]
        assert native.indexer.frontier_metrics['fresh_source_turns']==1
        native.indexer._local_preference_turn=3
        assert await native.indexer.base_step(policy,frontier_only=True)
        with native.r.db() as db:
            assert {r[0] for r in db.execute('SELECT asset_id FROM indexing_progress')}==set(ids)
    asyncio.run(run())


def test_periodic_coverage_measurement_is_durable_and_idempotent(native):
    from bridge.native_intelligence_inspection import coverage_history
    import time
    agent=native.pair('Mac')['agent_id']
    native.discover(agent,reference())
    assert native.indexer.record_coverage()==1
    with native.r.db() as db:
        samples=coverage_history(db,agent,time.time())
        assert samples[-1]['eligible']==1
        assert samples[-1]['withEvidence']==0
        assert db.execute("SELECT count(*) FROM media_analysis").fetchone()[0]==0



def test_semantic_fresh_preference_preserves_due_retry_and_cooldown(native,monkeypatch):
    import time
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    owner=native.pair('Mac')['agent_id']
    ids=[]
    for i in range(6):
        ref=reference().model_dump()
        ref['assets'][0].update(local_identifier=f'semantic-local{i}',cloud_identifier=f'semantic-cloud{i}')
        ids.append(native.discover(owner,Discovery.model_validate(ref))['assets'][0]['asset_id'])
    due,future,*fresh=sorted(ids)
    now=time.time()
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(now,owner))
        for asset,deadline in ((due,now-1),(future,now+3600)):
            db.execute('INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)',
                       (owner,asset,'r1','source_network_required',1,deadline))
            db.execute("INSERT INTO semantic_enrichment VALUES(?,?,'retry_pending',1,NULL,?)",(asset,'r1',now-1))
    calls=[]
    async def analyze(asset,**kwargs):
        calls.append((asset,kwargs))
        return {'key':'fixture-'+asset,'state':'queued'}
    monkeypatch.setattr(native,'analyze',analyze)
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,enrichment_interval_seconds=0)
    async def run():
        for i in range(4):
            assert await native.indexer.enrich(policy)
        assert [asset for asset,_ in calls]==fresh[:3]+[due]
        assert all(kw.get('expected_revision')=='r1' for _,kw in calls)
        assert await native.indexer.enrich(policy)
        assert calls[-1][0]==fresh[3]
        assert not await native.indexer.enrich(policy)
    asyncio.run(run())
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM source_acquisition_failures').fetchone()[0]==2
        assert db.execute('SELECT next_attempt FROM source_acquisition_failures WHERE asset_id=?',(future,)).fetchone()[0]==now+3600
        assert db.execute('SELECT attempts FROM semantic_enrichment WHERE asset_id=?',(future,)).fetchone()[0]==1
