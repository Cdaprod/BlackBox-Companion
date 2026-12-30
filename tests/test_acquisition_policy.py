"""Real SQLite policy/lease admission; no production Photos, downloads or credentials."""
import base64,json,time
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from test_native_agents import native,reference
from bridge.transcription import NativeAudio,AudioGrant,AudioReceipt
from bridge.acquisition_policy import AcquisitionPolicy,Update,install
from bridge.progressive import IndexingPolicy
from bridge.browser_previews import BrowserPreviews,OpenPreview


def setup(native):
    owner=native.pair('Synthetic policy owner')['agent_id']
    body=reference();asset=native.discover(owner,body)['assets'][0]['asset_id']
    audio=NativeAudio(native);native.audio=audio
    broker=AcquisitionPolicy(native);native.acquisition=broker
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),owner))
    audio.grant(owner,AudioGrant(enabled=True,speech=True))
    return broker,owner,asset


def configure(broker,**overrides):
    current=broker.status()
    return broker.configure(Update(**{**current['policy'],'enabled':True,**overrides},expected_epoch=current['epoch'],confirmed=True,provenance='Synthetic explicit owner authorization'))


def reserve(broker,owner,asset):
    with broker.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        return broker.reserve(db,owner,asset,'r1','audio')


def test_persistent_opt_in_epoch_scope_deduplication_and_revoke(native):
    broker,owner,asset=setup(native)
    assert reserve(broker,owner,asset) is None
    configure(broker)
    grant=reserve(broker,owner,asset)
    assert grant and broker.active(owner,grant['id'])
    assert reserve(broker,owner,asset) is None
    assert not broker.active('wrong-owner',grant['id'])
    restarted=AcquisitionPolicy(native)
    assert restarted.status()['epoch']==1 and restarted.active(owner,grant['id'])
    with pytest.raises(ValueError):broker.configure(Update(enabled=False,expected_epoch=0,confirmed=True,provenance='stale'))
    configure(broker,enabled=False)
    assert not broker.active(owner,grant['id'])
    assert broker.status()['states']['revoked']==1
    assert reserve(broker,owner,asset) is None
    assert not broker.status()['external_uploads_allowed']


def test_budget_expiry_and_current_source_checks(native):
    broker,owner,asset=setup(native)
    configure(broker,max_source_bytes=256*1024**2,daily_source_bytes=256*1024**2)
    grant=reserve(broker,owner,asset)
    with native.r.db() as db:db.execute('UPDATE acquisition_leases SET expires=0')
    assert reserve(broker,owner,asset) is None  # An interrupted attempt is not free.
    assert broker.status()['daily_accounted_source_bytes']==256*1024**2
    configure(broker,daily_source_bytes=1024**3)
    with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(owner,))
    assert reserve(broker,owner,asset) is None


def test_processing_reservations_account_unwritten_bytes_without_double_counting(native,tmp_path,monkeypatch):
    from collections import namedtuple
    import bridge.acquisition_policy as module
    broker,owner,asset=setup(native)
    configure(broker,max_source_bytes=8*1024**2,max_concurrent=4,temporary_budget_bytes=256*1024**2)
    root=tmp_path/'buffers';root.mkdir(mode=0o700)
    usage=namedtuple('usage','total used free')
    mib=1024**2
    monkeypatch.setattr(module.shutil,'disk_usage',lambda _:usage(100*mib,0,100*mib))
    first='a'*32
    with broker.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        broker.reserve_buffer(db,first,root,80*mib,owner,headroom_bytes=0)
    with broker.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        with pytest.raises(ValueError,match='shared processing storage'):
            broker.reserve_buffer(db,'b'*32,root,30*mib,owner,headroom_bytes=0)
    directory=root/first;directory.mkdir()
    with (directory/'video.mp4').open('wb') as stream:stream.truncate(80*mib)
    monkeypatch.setattr(module.shutil,'disk_usage',lambda _:usage(100*mib,80*mib,20*mib))
    with broker.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        broker.reserve_buffer(db,'c'*32,root,20*mib,owner,headroom_bytes=0)


def test_processing_reservations_count_coexisting_native_and_bridge_copies(native,tmp_path):
    broker,owner,asset=setup(native)
    configure(broker,max_source_bytes=8*1024**2,max_concurrent=4,temporary_budget_bytes=256*1024**2)
    grant=reserve(broker,owner,asset)
    root=tmp_path/'buffers';root.mkdir(mode=0o700)
    with broker.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        broker.reserve_buffer(db,'a'*48,root,8*1024**2,owner,grant['id'],headroom_bytes=0)
        # Native 8 MiB + bridge 8 MiB + output 232 MiB + next 8 MiB fits.
        broker.reserve_buffer(db,'b'*32,root,232*1024**2,owner,headroom_bytes=0)
        assert broker.has_capacity(db)
        db.execute('UPDATE render_source_buffers SET reserved=reserved+1 WHERE id=?',('b'*32,))
        assert not broker.has_capacity(db)
    status=broker.status()
    assert status['processing_buffer_reserved_bytes']==240*1024**2+1
    assert status['temporary_accounted_bytes']==248*1024**2+1


def test_audio_policy_grant_and_pause_preserve_local_lane(native):
    broker,owner,asset=setup(native)
    configure(broker)
    job=native.audio.claim(owner)['job']
    assert job['network_allowed'] and job['acquisition']
    assert native.audio.active(owner,job['lease'])
    configure(broker,paused=True)
    assert not native.audio.active(owner,job['lease'])
    with pytest.raises(HTTPException):native.audio.receive(owner,job['lease'],AudioReceipt(state='cancelled'))
    # Policy revocation doesn't revoke ordinary local audio authorization.
    assert native.audio.status()['authorized_agents']==1


def test_preview_policy_reuses_existing_queue_without_individual_approval(native):
    from bridge.browser_previews import Chunk
    broker,owner,asset=setup(native);configure(broker)
    previews=BrowserPreviews(native.r,native)
    previews.claim(owner)
    opened=previews.open(OpenPreview(asset_id=asset,revision='r1',start=0.,end=5.))
    key=opened['session_id']
    try:
        assert opened['policy_managed'] and not opened['network_allowed']
        previews.claim(owner)
        current=previews.network_required(owner,key)
        assert current['state']=='queued' and current['network_allowed']
        job=previews.claim(owner)['job'];assert job['acquisition']['id']
        data=bytes([0,0,0,24])+b'ftypisom'+b'0'*24
        assert previews.receive(owner,key,Chunk(offset=0,data=base64.b64encode(data).decode(),final=True))['state']=='ready'
        assert len(broker.status()['active'])==1
        configure(broker,enabled=False)
        with pytest.raises(HTTPException):previews.get(key)
        assert not previews.sessions
    finally:previews.remove(key)


def test_operator_confirmation_and_native_pause_boundaries(native):
    broker,owner,asset=setup(native);app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native,auth);client=TestClient(app)
    root='/api/media/acquisition/policy';policy=native.acquisition.status()
    body={**policy['policy'],'enabled':True,'confirmed':True,'expected_epoch':0,'provenance':'Synthetic owner approval'}
    assert client.post(root,json=body).status_code==401
    assert client.post(root,headers={'x-owner':'yes'},json={**body,'confirmed':False}).status_code==409
    response=client.post(root,headers={'x-owner':'yes'},json=body)
    assert response.status_code==200 and response.headers['cache-control']=='private, no-store'
    assert client.get(root,headers={'x-owner':'yes'}).json()['epoch']==1


def test_managed_network_frontier_uses_authorized_budget_not_legacy_history(native,monkeypatch):
    import asyncio
    broker,owner,asset=setup(native)
    configure(broker,max_per_hour=60)
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    now=time.time()
    with native.r.db() as db:
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,asset,'r1','source_network_required',1,now+3600))
        for i in range(12):
            key='historical-network-'+str(i)
            db.execute("INSERT INTO media_analysis VALUES(?,?,?,'completed',?,NULL,NULL)",(key,'historical-'+str(i),'r1',now-120))
            db.execute("INSERT INTO native_jobs VALUES(?,?,?,0)",(key,owner,json.dumps({'sampling':{'user_network_retry':'v1'}})))
        assert native.network_candidate(db,owner,now)==(asset,'r1','local1')
    # A managed offer must actually reserve the current policy epoch.
    offer=asyncio.run(native.admit_network_candidate(owner))['job']
    assert offer
    with native.r.db() as db:
        payload=json.loads(db.execute('SELECT payload FROM native_jobs WHERE key=?',(offer['key'],)).fetchone()[0])
        assert payload['acquisition']['epoch']==1
        assert payload['acquisition']['unmetered_only'] is True
        assert native.network_candidate(db,owner,time.time()) is None
    configure(broker,paused=True)
    assert native.claim(owner)['job'] is None
    assert broker.status()['states']['revoked']==1


def test_managed_frontier_checks_shared_capacity_before_offer(native):
    broker,owner,asset=setup(native)
    configure(broker,max_per_hour=1)
    grant=reserve(broker,owner,asset)
    assert grant
    with native.r.db() as db:
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,asset,'r1','source_network_required',1,time.time()+3600))
        assert native.network_candidate(db,owner,time.time()) is None
    broker.finish(owner,grant['id'],100,'completed')
    with native.r.db() as db:
        assert native.network_candidate(db,owner,time.time()) is None
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1


@pytest.mark.parametrize('revocation',['none','before','during'])
def test_managed_cloud_samples_reuse_for_exact_semantic_job(native,monkeypatch,revocation):
    import asyncio
    from test_native_agents import frames
    from dataclasses import replace
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    broker,owner,asset=setup(native)
    configure(broker)
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,semantic_enrichment=True).model_dump_json(),))
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,asset,'r1','source_network_required',1,time.time()+3600))
    seen=[]
    original=native.infer
    async def infer(key,p,body):
        if p['purpose']=='perception':
            native.fail(key,'completed','fixture visual completion')
            native.active_batches.pop(key,None)
            return
        seen.append((key,p,body.sampling_seconds))
        await original(key,p,body)
    monkeypatch.setattr(native,'infer',infer)
    vision=native.vision
    def revoke_during_inference(profile,endpoint,body=None):
        if revocation=='during' and endpoint=='/api/chat':configure(broker,enabled=False)
        return vision(profile,endpoint,body)
    monkeypatch.setattr(native,'vision',revoke_during_inference)
    async def run():
        offer=(await native.admit_network_candidate(owner))['job']
        job=native.claim(owner,offer['key'])['job']
        semantic=await native.analyze(asset,purpose='understanding',expected_owner=owner,expected_revision='r1')
        native.accept(owner,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        broker.finish(owner,job['acquisition']['id'],1024,'completed')
        if revocation=='before':configure(broker,enabled=False)
        assert native.reuse_ready() is (revocation!='before')
        if revocation=='before':
            assert not seen
            assert native.r.job(semantic['key'])['state']=='queued'
            return
        await asyncio.gather(*native.r.tasks)
        assert len(seen)==1 and seen[0][0]==semantic['key'] and seen[0][2]==0
        if revocation=='during':
            assert native.r.job(semantic['key'])['state']=='error'
            with native.r.db() as db:
                assert db.execute('SELECT count(*) FROM semantic_observations WHERE analysis_key=?',(semantic['key'],)).fetchone()[0]==0
            return
        report=native.r.job(semantic['key'])['result']
        assert report['reused_source_evidence']['analysis_key']==job['key']
        assert report['reused_source_evidence']['acquisition_epoch']==1
        assert all(o['coverage']=='sampled_frames' for o in report['observations'])
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
            assert db.execute('SELECT count(*) FROM source_local_observations').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM source_acquisition_failures').fetchone()[0]==1
    asyncio.run(run())


@pytest.mark.parametrize('case',['fresh','acquisition_retry','inference_retry','stopped','revoked','failed_receipt','expired','temporal','admission_race'])
def test_scheduler_admits_managed_samples_without_original_retry(native,monkeypatch,case):
    import asyncio
    from dataclasses import replace
    from test_native_agents import frames
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    monkeypatch.setenv('MEDIA_INDEPENDENT_SEMANTICS','1')
    broker,owner,asset=setup(native)
    configure(broker)
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    monkeypatch.setenv('MEDIA_SHARED_SHORT_SEMANTICS','1' if case=='temporal' else '0')
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,enrichment_interval_seconds=0,temporal_depth=case=='temporal')
    deadline=time.time()+3600
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,asset,'r1','source_network_required',1,deadline))
    original=native.infer
    async def infer(key,p,body):
        if p['purpose']=='perception':
            native.fail(key,'completed','fixture visual completion')
            native.active_batches.pop(key,None)
        else:await original(key,p,body)
    monkeypatch.setattr(native,'infer',infer)
    async def run():
        offer=(await native.admit_network_candidate(owner))['job']
        job=native.claim(owner,offer['key'])['job']
        native.accept(owner,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        broker.finish(owner,job['acquisition']['id'],1024,'failed' if case=='failed_receipt' else 'completed')
        if case in ('acquisition_retry','inference_retry','stopped','admission_race'):
            prior=await native.analyze(asset,purpose='understanding',hydrate=True,expected_owner=owner,expected_revision='r1')
            native.fail(prior['key'],'error','Local inference failed validation' if case=='inference_retry' else 'Source acquisition deferred by shared cooldown')
            with native.r.db() as db:
                db.execute("INSERT INTO semantic_enrichment VALUES(?,?,?,?,?,?)",(asset,'r1','stopped' if case=='stopped' else 'retry_pending',0,prior['key'],deadline))
        if case=='revoked':configure(broker,enabled=False)
        if case=='expired':native.shared_frames.clear()
        if case=='admission_race':
            analyze=native.analyze
            async def raced(*args,**kwargs):
                native.shared_frames.clear()
                return await analyze(*args,**kwargs)
            monkeypatch.setattr(native,'analyze',raced)
        admitted=await native.indexer.enrich(policy)
        assert native.claim(owner)['job'] is None
        if case not in ('fresh','acquisition_retry','temporal'):
            assert admitted is (case=='admission_race')
            with native.r.db() as db:
                assert db.execute("SELECT count(*) FROM media_analysis WHERE state IN ('queued','sampling','running')").fetchone()[0]==0
                assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
                assert db.execute('SELECT next_attempt FROM source_acquisition_failures').fetchone()[0]==deadline
                if case=='admission_race':assert tuple(db.execute('SELECT state,attempts,job_key,next_attempt FROM semantic_enrichment').fetchone())==('retry_pending',0,prior['key'],deadline)
            return
        assert admitted
        await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            key=db.execute('SELECT job_key FROM semantic_enrichment WHERE asset_id=?',(asset,)).fetchone()[0]
            state,raw=db.execute('SELECT state,result FROM media_analysis WHERE key=?',(key,)).fetchone()
            assert state=='completed'
            report=json.loads(raw)
            assert report['reused_source_evidence']['analysis_key']==job['key']
            if case=='temporal':
                assert report['sampling']['shared_short_semantics']=='v1'
                assert {o['predicate'] for o in report['observations']} >= {'sampled_video_description','sampled_interval_description'}
                assert all(o['coverage']=='sampled_frames' for o in report['observations'])
                assert db.execute("SELECT job_key FROM temporal_depth_jobs WHERE asset_id=? AND kind='understanding' AND slot=0",(asset,)).fetchone()[0]==key
            assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
            assert db.execute('SELECT next_attempt FROM source_acquisition_failures').fetchone()[0]==deadline
            assert db.execute('SELECT count(*) FROM source_local_observations').fetchone()[0]==0
    asyncio.run(run())


@pytest.mark.parametrize('case',['valid','no_audio_grant','foreign','revoked','speech_denied','expired_visual','manual'])
def test_visual_acquisition_can_share_one_exact_audio_chunk(native,monkeypatch,case):
    import asyncio
    from bridge.transcription import AudioGrant,AudioReceipt
    broker,owner,asset=setup(native)
    configure(broker)
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    native.audio.grant(owner,AudioGrant(enabled=case!='no_audio_grant',speech=False))
    with native.r.db() as db:
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,asset,'r1','source_network_required',1,time.time()+3600))
    if case=='manual':
        offer=asyncio.run(native.analyze(asset,purpose='perception',expected_owner=owner,expected_revision='r1',network_retry=True))
    else:offer=asyncio.run(native.admit_network_candidate(owner))['job']
    visual=native.claim(owner,offer['key'])['job']
    if case=='expired_visual':
        with native.r.db() as db:db.execute('UPDATE native_jobs SET lease_until=0 WHERE key=?',(visual['key'],))
    caller=native.pair('Foreign')['agent_id'] if case=='foreign' else owner
    result=native.audio.claim_shared(caller,visual['key'])
    if case in ('no_audio_grant','foreign','expired_visual','manual'):
        assert result['job'] is None
        return
    job=result['job']
    assert job['asset_id']==asset and job['revision']=='r1' and job['local_identifier']=='local1'
    assert job['shared_acquisition']==visual['acquisition']['id']
    assert job['network_allowed'] is False and job['acquisition'] is None
    assert job['start_us']==0 and job['end_us']==10_000_000 and not job['speech']
    assert native.audio.active(owner,job['lease'])
    assert native.audio.claim_shared(owner,visual['key'])['job'] is None
    if case=='revoked':
        configure(broker,paused=True)
        assert not native.audio.active(owner,job['lease'])
        with pytest.raises(Exception):native.audio.receive(owner,job['lease'],AudioReceipt(state='no_track'))
        return
    if case=='speech_denied':
        with pytest.raises(Exception) as err:native.audio.receive(owner,job['lease'],AudioReceipt(state='completed',bins=[dict(start_us=0,end_us=1000000,rms=.3,zero_crossing=.2,bands=[.125]*8)],speech_state='completed'))
        assert err.value.status_code==403
        return
    receipt=native.audio.receive(owner,job['lease'],AudioReceipt(state='completed',bins=[dict(start_us=0,end_us=1000000,rms=.3,zero_crossing=.2,bands=[.125]*8)]))
    assert receipt['acquisition_receipt_id']==visual['acquisition']['id']
    assert native.audio.claim_shared(owner,visual['key'])['job'] is None
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
        assert db.execute('SELECT state FROM acquisition_leases').fetchone()[0]=='active'
    broker.finish(owner,visual['acquisition']['id'],1024,'completed')


def test_network_frontier_reserves_bounded_turn_for_live_event_demand(native,monkeypatch):
    broker,owner,short=setup(native)
    configure(broker)
    body=reference()
    body.assets[0].local_identifier='event-next'
    body.assets[0].cloud_identifier='event-next'
    body.assets[0].duration=30
    event=native.discover(owner,body)['assets'][0]['asset_id']
    now=time.time()
    assert native.record_interest(owner,'event-next','r1','select')
    with native.r.db() as db:
        for asset in (short,event):
            db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,asset,'r1','source_network_required',1,now+3600))
        # An event hint affects ordering, never the eligibility or resource policy.
        assert native.network_candidate(db,owner,now)==(event,'r1','event-next')
        db.execute("INSERT INTO acquisition_leases(id,owner,asset,revision,purpose,epoch,state,reserved,actual,created,expires) VALUES(?,?,?,?, 'visual',1,'completed',1024,1024,?,?)",('historical-visual',owner,event,'r1',now-120,now-60))
        assert native.network_candidate(db,owner,now)==(short,'r1','local1')
        for index in range(3):
            db.execute("INSERT INTO acquisition_leases(id,owner,asset,revision,purpose,epoch,state,reserved,actual,created,expires) VALUES(?,?,?,?, 'visual',1,'completed',1024,1024,?,?)",('history-'+str(index),owner,event,'r1',now-120,now-60))
        assert native.network_candidate(db,owner,now)==(event,'r1','event-next')
        db.execute("UPDATE intelligence_demand SET expires=?",(now-1,))
        assert native.network_candidate(db,owner,now)==(short,'r1','local1')
        db.execute("UPDATE intelligence_demand SET expires=?",(now+1800,))
        db.execute("INSERT INTO semantic_enrichment VALUES(?,?,'stopped',0,NULL,0)",(event,'r1'))
        assert native.network_candidate(db,owner,now)==(short,'r1','local1')


def test_event_timeline_dependencies_pin_revision_and_map_sampled_intervals(native):
    from bridge.discovery_plans import timeline_dependencies
    broker,owner,asset=setup(native)
    configure(broker)
    now=time.time()
    group={'sources':[{'asset_id':asset,'revision':'r1','capture_time_ms':1000,
        'duration_seconds':10,'time_basis':'typed_provider_creation_date'}]}
    observations={(asset,'r1'):[{'id':'sample','fingerprint':'fixture','start':1.5,'end':6.5,
        'level':'L0','description':'Sampled context'}]}
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,temporal_depth=True).model_dump()
    with native.r.db() as db:
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",
            (owner,asset,'r1','source_network_required',1,now+3600))
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','stopped',0,NULL,0)",(asset,'r1'))
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'perception','pending',0,NULL,0)",(asset,'r1'))
        result=timeline_dependencies(db,group,observations,policy,now=now)
        item=result['sources'][0]
        assert item['source_route']=='network_required_observed'
        assert item['local_retry_at']==now+3600
        assert item['temporal']['windows'][0]['perception']=='pending'
        assert item['temporal']['windows'][0]['understanding']=='stopped'
        assert item['audio']['grant_enabled'] is True
        assert item['audio']['authorized'] is False
        assert item['observations'][0]['capture_interval_us']==[1500000,6500000]
        assert item['observations'][0]['sequence_interval_us']==[1500000,6500000]
        assert item['observations'][0]['continuous_coverage_verified'] is False
        assert not result['acquisition_authorized'] and not result['render_authorized']
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
        db.execute("UPDATE media_agents SET revoked=1 WHERE id=?",(owner,))
        stale=timeline_dependencies(db,group,observations,policy,now=now)['sources'][0]
        assert stale['source_route']=='unavailable'
        assert stale['observations']==[] and not stale['audio']['authorized']


def test_exact_temporal_cache_identity_cannot_alias_window_bounds(native):
    from bridge.native_agents import SAMPLING
    job={'asset_id':'a','revision':'r1','local_identifier':'local1','duration':60,
        'sampling':{**SAMPLING,'network_access':True}}
    baseline=native.evidence_identity('owner',job)
    explicit={**job,'sampling':{**job['sampling'],'window_start':0,'window_end':60}}
    assert native.evidence_identity('owner',explicit)==baseline
    # Even identical supplied fractions may not lend evidence to a different
    # interval identity. Exact long-window samples require exact bounds.
    wrong={**job,'sampling':{**job['sampling'],'window_start':0,'window_end':20}}
    assert native.evidence_identity('owner',wrong)!=baseline


def test_temporal_sampling_rejects_actual_frame_outside_requested_window(native):
    import asyncio
    from test_native_agents import frames
    owner=native.pair('Window owner')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    async def run():
        offered=await native.analyze(asset,purpose='understanding',depth_window=(4,6),
                                     expected_owner=owner,expected_revision='r1')
        job=native.claim(owner)['job']
        assert job['key']==offered['key']
        batch=frames()
        for f,fraction in zip(batch.frames,job['sampling']['fractions']):
            f.requested_seconds=f.actual_seconds=job['duration']*fraction
        batch.frames[0].actual_seconds=3.9
        with pytest.raises(ValueError,match='window'):
            native.accept(owner,job['key'],batch)
        assert native.r.job(job['key'])['state']=='sampling'
        assert not native.shared_frames
    asyncio.run(run())


def test_event_api_reports_exact_window_dependencies_without_acquisition(native):
    from bridge.production import install as install_production
    from bridge.temporal_depth import windows
    broker,owner,asset=setup(native)
    configure(broker)
    stamp=int(time.time()*1000)-60000
    first=reference()
    first.assets[0].creation_date_ms=stamp
    native.discover(owner,first)
    second=reference()
    second.assets[0].local_identifier='next'
    second.assets[0].cloud_identifier='next'
    second.assets[0].duration=41
    second.assets[0].creation_date_ms=stamp+7000
    other=native.discover(owner,second)['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,temporal_depth=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        # A corrupt completed progress marker with no source analysis must
        # not make a window disappear from the dependency report.
        db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'perception','completed',0,NULL,0)",(other,'r1'))
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_production(app,native.production,auth)
    path='/api/media/discoveries/event-reviews?start_ms='+str(stamp-1000)+'&end_ms='+str(stamp+60000)
    with TestClient(app) as client:
        assert client.get(path).status_code==401
        result=client.get(path,headers={'x-owner':'yes'})
        assert result.status_code==200,result.text
        event=result.json()['events'][0]
        timeline=event['archive']['capture_timeline']
        dependencies=event['timeline_intelligence']
        assert dependencies['timeline_id']==__import__('bridge.discovery_plans',fromlist=['identity']).identity(timeline)
        assert [x['asset_id'] for x in dependencies['sources']]==[asset,other]
        assert timeline['sources'][1]['gap_from_prior_coverage_us']==-3000000
        assert timeline['sources'][1]['sequence_start_us']==10000000
        assert dependencies['sources'][1]['temporal']['expected_windows']==3
        slots=dependencies['sources'][1]['temporal']['windows']
        assert [(x['start_us'],x['end_us']) for x in slots]==[(round(a*1000000),round(b*1000000)) for a,b in windows(41)]
        assert slots[0]['perception']=='review_required'
        assert dependencies['sources'][1]['audio']['expected_chunks']==2
        assert not dependencies['acquisition_authorized']
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM intelligence_demand').fetchone()[0]==0


def test_event_demand_lineage_and_shared_window_offer(native,monkeypatch):
    import asyncio
    from bridge.temporal_depth import windows
    broker,owner,asset=setup(native)
    configure(broker)
    body=reference()
    body.assets[0].duration=41
    body.assets[0].revision='r2'
    native.discover(owner,body)
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,temporal_depth=True)
    event='a'*64
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,asset,'r2','source_network_required',1,time.time()+3600))
    assert native.record_interest(owner,'local1','r2','select',event_id=event)
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        offer=(await native.admit_network_candidate(owner))['job']
        parent=native.claim(owner,offer['key'])['job']
        assert parent['demand_provenance']['event_id']==event
        assert parent['demand_provenance']['priority_turn'] is True
        with native.r.db() as db:
            db.execute('DELETE FROM intelligence_demand')
            assert tuple(db.execute('SELECT event_id,priority_turn FROM acquisition_event_origin WHERE acquisition=?',(parent['acquisition']['id'],)).fetchone())==(event,1)
        plan=broker.shared_windows(owner,parent['key'])
        assert plan['acquisition_id']==parent['acquisition']['id']
        assert plan['network_allowed'] is False and plan['publication_authorized'] is False
        assert plan['windows']==[{'slot':i,'start':a,'end':b,'kinds':['perception','understanding']} for i,(a,b) in enumerate(windows(41))][:2]
        assert broker.shared_windows('foreign',parent['key']) is None
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
            assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==1
            db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding','stopped',0,NULL,0)",(asset,'r2'))
        assert broker.shared_windows(owner,parent['key']) is None
        configure(broker,paused=True)
        assert broker.shared_windows(owner,parent['key']) is None
    asyncio.run(run())


@pytest.mark.parametrize('case',['valid','revoked','wrong_window','foreign','failed_receipt','semantic_revoked','semantic_stopped','semantic_expired','semantic_retry','semantic_cancelled','semantic_race'])
def test_shared_visual_window_admission_and_publication(native,monkeypatch,case):
    import asyncio
    from dataclasses import replace
    from test_native_agents import frames
    native.retrieval.governor.policy=replace(native.retrieval.governor.policy,analysis_concurrency=2)
    from bridge.temporal_depth import windows
    broker,owner,asset=setup(native)
    configure(broker)
    body=reference();body.assets[0].revision='r2';body.assets[0].duration=41
    native.discover(owner,body)
    policy=IndexingPolicy(enabled=True,temporal_depth=True,semantic_enrichment=True,concept_tags=False)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
        db.execute("INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)",(owner,asset,'r2','source_network_required',1,time.time()+3600))
    vision=native.vision
    def semantic_vision(profile,endpoint,body=None):
        if case=='semantic_revoked' and endpoint=='/api/chat':configure(broker,paused=True)
        return vision(profile,endpoint,body)
    monkeypatch.setattr(native,'vision',semantic_vision)
    space={'model':'fixture','dimensions':2}
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:space)
    child_phase=False
    async def encode(key,space,images):
        if case=='revoked' and child_phase:configure(broker,paused=True)
        return {'space':space,'vectors':[[1.,0.] for _ in images]}
    monkeypatch.setattr(native.perception,'encode_frames',encode)
    async def run():
        nonlocal child_phase
        offer=(await native.admit_network_candidate(owner))['job']
        parent=native.claim(owner,offer['key'])['job']
        plan=broker.shared_windows(owner,parent['key'],reserve=True)
        assert plan and len(plan['windows'])==2
        assert broker.shared_windows(owner,parent['key'],reserve=True)==plan
        assert not broker.shared_window_ready(owner,parent['key'],0)
        a,b=windows(41)[0]
        batch=frames();batch.revision='r2'
        for frame,fraction in zip(batch.frames,(.14,.50,.84)):
            frame.requested_seconds=frame.actual_seconds=a+(b-a)*fraction
        with pytest.raises(ValueError):native.submit_shared_window(owner,parent['key'],0,batch)
        parent_batch=frames();parent_batch.revision='r2'
        for frame,fraction in zip(parent_batch.frames,(.14,.50,.84)):
            frame.requested_seconds=frame.actual_seconds=41*fraction
        native.accept(owner,parent['key'],parent_batch)
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(parent['key'])['state']=='completed'
        assert not broker.shared_window_ready(owner,parent['key'],0)
        child_phase=True
        broker.finish(owner,parent['acquisition']['id'],1024,'failed' if case=='failed_receipt' else 'completed')
        assert broker.shared_window_ready(owner,parent['key'],0)==(case!='failed_receipt')
        assert not broker.shared_window_ready('foreign',parent['key'],0)
        assert not broker.shared_window_ready(owner,parent['key'],2)
        if case=='wrong_window':batch.frames[0].actual_seconds=b+1
        if case in ('foreign','wrong_window','failed_receipt'):
            with pytest.raises(ValueError):native.submit_shared_window('foreign' if case=='foreign' else owner,parent['key'],0,batch)
            with native.r.db() as db:assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==1
            return
        job=native.submit_shared_window(owner,parent['key'],0,batch)
        await asyncio.gather(*native.r.tasks)
        with native.r.db() as db:
            state,raw=db.execute('SELECT state,result FROM media_analysis WHERE key=?',(job['key'],)).fetchone()
            assert state==('error' if case=='revoked' else 'completed')
            assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
            assert db.execute('SELECT count(*) FROM source_local_observations').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM retrieval_records WHERE id LIKE ?',(job['key']+':visual:%',)).fetchone()[0]==(0 if case=='revoked' else 3)
            if case!='revoked':
                assert json.loads(raw)['shared_source_evidence']['acquisition_id']==parent['acquisition']['id']
                assert db.execute("SELECT job_key FROM temporal_depth_jobs WHERE asset_id=? AND revision='r2' AND slot=0 AND kind='perception'",(asset,)).fetchone()[0]==job['key']
        with pytest.raises(ValueError):native.submit_shared_window(owner,parent['key'],0,batch)
        if case.startswith('semantic_') or case=='valid':
            if case in ('semantic_stopped','semantic_retry'):
                with native.r.db() as db:db.execute("INSERT INTO temporal_depth_jobs VALUES(?,?,0,'understanding',?,0,NULL,?)",(asset,'r2','stopped' if case=='semantic_stopped' else 'retry_pending',time.time()+3600))
            if case=='semantic_expired':native.shared_frames.clear()
            if case=='semantic_cancelled':
                cancelled=await native.analyze(asset,purpose='understanding',depth_window=(a,b),expected_owner=owner,expected_revision='r2')
                native.fail(cancelled['key'],'cancelled','Operator cancelled')
            if case=='semantic_race':
                analyze=native.analyze
                async def raced(*args,**kwargs):
                    native.shared_frames.clear()
                    return await analyze(*args,**kwargs)
                monkeypatch.setattr(native,'analyze',raced)
            if case not in ('valid','semantic_revoked'):
                assert not await native.indexer.depth.step(policy,'understanding')
                with native.r.db() as db:
                    assert db.execute("SELECT count(*) FROM media_analysis WHERE state IN ('running','queued','sampling')").fetchone()[0]==0
                    assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
                    assert db.execute('SELECT count(*) FROM source_local_observations').fetchone()[0]==0
                    assert db.execute('SELECT count(*) FROM source_acquisition_failures').fetchone()[0]==1
                return
            assert await native.indexer.depth.step(policy,'understanding')
            await asyncio.gather(*native.r.tasks)
            with native.r.db() as db:
                semantic=db.execute("SELECT job_key FROM temporal_depth_jobs WHERE asset_id=? AND revision='r2' AND slot=0 AND kind='understanding'",(asset,)).fetchone()[0]
                state,raw=db.execute('SELECT state,result FROM media_analysis WHERE key=?',(semantic,)).fetchone()
                if case=='semantic_revoked':
                    assert state=='error'
                    assert db.execute('SELECT count(*) FROM semantic_observations WHERE analysis_key=?',(semantic,)).fetchone()[0]==0
                    assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
                    return
                assert state=='completed'
                report=json.loads(raw)
                assert report['reused_source_evidence']['acquisition_id']==parent['acquisition']['id']
                assert report['reused_source_evidence']['analysis_key']==job['key']
                assert report['sampling']['window_start']==a and report['sampling']['window_end']==b
                assert all(o['coverage']=='sampled_frames' for o in report['observations'])
                assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
            a,b=windows(41)[1]
            batch=frames();batch.revision='r2'
            for frame,fraction in zip(batch.frames,(.14,.50,.84)):
                frame.requested_seconds=frame.actual_seconds=a+(b-a)*fraction
            second=native.submit_shared_window(owner,parent['key'],1,batch)
            await asyncio.gather(*native.r.tasks)
            assert native.r.job(second['key'])['state']=='completed'
            with pytest.raises(ValueError):native.submit_shared_window(owner,parent['key'],2,batch)
            with native.r.db() as db:
                native.indexer.depth.reconcile(db)
                assert db.execute("SELECT count(*) FROM temporal_depth_jobs WHERE asset_id=? AND state='completed' AND kind='perception'",(asset,)).fetchone()[0]==2
                assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
                assert db.execute('SELECT count(*) FROM source_local_observations').fetchone()[0]==0
    asyncio.run(run())


def test_editorial_headroom_preserves_rolling_charges(native):
    broker,owner,asset=setup(native)
    configure(broker)
    gib=1024**3
    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        now=time.time()
        db.execute("INSERT INTO acquisition_leases VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   ('history',owner,'old','r1','audio',1,'completed',18*gib,18*gib,now,now+180))
        assert not broker.has_capacity(db,now,purpose='audio')
        assert broker.has_capacity(db,now,purpose='native_render')
        assert broker.reserve(db,owner,asset,'r1','audio') is None
        assert broker.reserve(db,owner,asset,'r1','native_render')
    assert not broker.active('wrong-owner','history')

def test_interactive_capacity_preserves_protected_quota_and_reports_reason(native):
    broker,owner,asset=setup(native)
    mib=1024**2
    configure(broker,max_source_bytes=128*mib,daily_source_bytes=256*mib)
    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("INSERT INTO acquisition_leases VALUES(?,?,?,?,?,?, 'completed',?,?,?,?)",
                   ('prior',owner,'other','r1','audio',1,128*mib,120*mib,time.time(),time.time()+180))
        cap=broker.interactive_capacity(db)
        assert cap['reason'] is None and 0<cap['granted_bytes']<128*mib
        assert cap['granted_bytes']<=cap['daily_available_bytes']
        grant=broker.reserve(db,owner,asset,'r1','interactive_preview',maximum_bytes=cap['granted_bytes'])
        assert grant and grant['max_source_bytes']==cap['granted_bytes']
        assert broker.interactive_capacity(db)['reason']=='concurrency_limit'
        db.execute("UPDATE acquisition_leases SET state='completed',actual=reserved WHERE id=?",(grant['id'],))
        assert broker.interactive_capacity(db)['reason']=='daily_budget'


@pytest.mark.parametrize('kind,state,observed,charged',[
    ('pre_transfer','failed',0,0),('pre_transfer','unused',0,0),
    ('partial','failed',1234,1234),('partial','cancelled',0,0),
    ('unknown','cancelled',1234,8*1024**2),('unknown','failed',0,8*1024**2),
])
def test_measured_acquisition_receipts_preserve_budget(native,kind,state,observed,charged):
    broker,owner,asset=setup(native)
    configure(broker,max_source_bytes=8*1024**2)
    grant=reserve(broker,owner,asset)
    assert grant
    with pytest.raises(ValueError):broker.finish('other',grant['id'],observed,state,kind)
    broker.finish(owner,grant['id'],observed,state,kind)
    assert broker.status()['daily_accounted_source_bytes']==charged
    broker.finish(owner,grant['id'],observed,state,kind)
    assert broker.status()['daily_accounted_source_bytes']==charged

def test_acquisition_measurement_rejects_unproven_free_receipts(native):
    broker,owner,asset=setup(native)
    configure(broker,max_source_bytes=8*1024**2)
    grant=reserve(broker,owner,asset)
    for amount,state,kind in [(1,'failed','pre_transfer'),(0,'unused','unknown'),
                              (0,'active','partial'),(9*1024**2,'failed','partial')]:
        with pytest.raises(ValueError):broker.finish(owner,grant['id'],amount,state,kind)
    assert broker.status()['daily_accounted_source_bytes']==8*1024**2

def test_acquisition_measurement_summary_is_aggregate(native):
    broker,owner,asset=setup(native)
    configure(broker,max_source_bytes=8*1024**2)
    grant=reserve(broker,owner,asset)
    broker.finish(owner,grant['id'],1234,'cancelled','partial')
    summary=broker.status()['recent_measurements']
    assert summary['partial']=={'requests':1,'observed_bytes':1234}
