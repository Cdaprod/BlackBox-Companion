"""Wire-level source lease regression with generated A/V, not a Photos library."""
import base64
import hashlib
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from bridge.acquisition_policy import AcquisitionPolicy, Update, install as install_acquisition
from bridge.transcription import NativeAudio
from bridge.photokit_render_sources import install, Chunk, Complete, CHUNK, JIT_CHUNK, FidelityEvidence, bound_fidelity
from bridge.render_executor import probe, file_digest
from test_render_executor import studio, wait


def test_promotion_hash_bounds_authority_checks_without_extending_lease(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import bridge.photokit_render_sources as module
    from bridge.photokit_render_sources import Lease, PhotoKitRenderSources
    root=tmp_path/'spool'
    directory=root/('a'*48)
    directory.mkdir(parents=True)
    partial=directory/'source.mov.partial'
    partial.write_bytes(b'synthetic source')
    clock=[100.0]
    checks=[]
    lease=Lease('a'*48,{},'owner','fixture',{},partial,
                lambda:checks.append(clock[0]),110,1,state='claimed',
                received=partial.stat().st_size)
    lease.checksum.update(partial.read_bytes())
    sources=PhotoKitRenderSources.__new__(PhotoKitRenderSources)
    sources.root=root
    boundary=[]
    monkeypatch.setattr(sources,'_active',lambda owner,key:boundary.append((owner,key)))
    monkeypatch.setattr(module,'time',SimpleNamespace(monotonic=lambda:clock[0]))
    def digest(path,check):
        for _ in range(240):
            clock[0]+=0.01
            check()
        return hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(module,'file_digest',digest)
    assert sources._verify_partial_source(lease)==(partial,directory/'source.mov')
    assert 2<=len(checks)<=3
    assert boundary==[('owner',lease.key)]
    assert lease.expires==110
    lease.expires=clock[0]+0.1
    with pytest.raises(HTTPException) as error:
        sources._verify_partial_source(lease)
    assert error.value.status_code==410
    assert len(boundary)==1


def test_promotion_revalidates_authority_after_hash(tmp_path,monkeypatch):
    import bridge.photokit_render_sources as module
    from bridge.photokit_render_sources import Lease, PhotoKitRenderSources
    directory=tmp_path/('b'*48)
    directory.mkdir()
    partial=directory/'source.mov.partial'
    partial.write_bytes(b'fixture')
    lease=Lease('b'*48,{},'owner','fixture',{},partial,lambda:None,
                time.monotonic()+30,1,state='claimed',received=7)
    lease.checksum.update(b'fixture')
    sources=PhotoKitRenderSources.__new__(PhotoKitRenderSources)
    sources.root=tmp_path
    def revoked(owner,key):
        raise HTTPException(410,'Revoked')
    monkeypatch.setattr(sources,'_active',revoked)
    with pytest.raises(HTTPException) as error:
        sources._verify_partial_source(lease)
    assert error.value.status_code==410
    assert partial.exists()
    assert not (directory/'source.mov').exists()


@pytest.fixture
def provider(studio,tmp_path):
    native,composition,old,app,allowed,paths=studio
    native.audio=NativeAudio(native)
    def auth(req):
        if req.headers.get('x-test')!='owner':raise HTTPException(401)
    install_acquisition(app,native,auth)
    native.acquisition.configure(Update(enabled=True,expected_epoch=0,confirmed=True,
        provenance='generated fixture',max_concurrent=1,max_source_bytes=8*1024**2,
        temporary_budget_bytes=256*1024**2))
    spool=tmp_path/'private-render-spool'
    sources=install(app,native,auth,old.root,spool)
    service=native.production.rendering
    with native.r.db() as db:
        owner=db.execute('SELECT id FROM media_agents').fetchone()[0]
        db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),owner))
    sources.claim(owner)
    yield native,composition,service,app,paths,sources,owner
    for event in list(service.cancellations.values()):event.set()
    for task in list(service.tasks.values()):task.join(timeout=15)


def claim(sources,owner,timeout=10):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        job=sources.claim(owner)['job']
        if job:return job
        time.sleep(.05)
    pytest.fail('Render source not claimed')


def deliver(native,sources,owner,job,path):
    raw=path.read_bytes();key=job['session_id'];lease=job['acquisition']['id']
    native.acquisition.finish(owner,lease,len(raw),'active')
    assert sources.active(owner,key)['active'] is True
    for offset in range(0,len(raw),CHUNK):
        part=raw[offset:offset+CHUNK]
        assert sources.chunk(owner,key,Chunk(offset=offset,data=base64.b64encode(part).decode()))['offset']==offset+len(part)
    receipt=Complete(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True)
    assert sources.complete(owner,key,receipt)['state']=='ready'


def test_rolling_quota_retry_uses_ledger_windows(provider):
    native,_,_,_,_,_,_=provider
    policy=native.acquisition.status()
    native.acquisition.configure(Update(**{**policy['policy'],'daily_source_bytes':256*1024**2},
        expected_epoch=policy['epoch'],confirmed=True,provenance='fixture daily window'))
    now=time.time();size=8*1024**2
    with native.r.db() as db:
        for i in range(32):
            db.execute("""INSERT INTO acquisition_leases
                (id,owner,asset,revision,purpose,epoch,state,reserved,actual,created,expires)
                VALUES(?,?,?,?,'native_render',?,'completed',?,?,?,?)""",
                ('fixture-'+str(i),'fixture','asset-'+str(i),'r1',2,size,size,now-100-i,now-90-i))
        assert not native.acquisition.has_capacity(db,now,purpose='native_render',maximum_bytes=size)
        assert native.acquisition.quota_retry_at(db,size,now)==pytest.approx(now-131+86400)
        db.execute("DELETE FROM acquisition_leases WHERE owner='fixture' AND id!='fixture-0'")
    policy=native.acquisition.status()
    native.acquisition.configure(Update(**{**policy['policy'],'max_per_hour':1},
        expected_epoch=policy['epoch'],confirmed=True,provenance='fixture hourly window'))
    with native.r.db() as db:
        assert not native.acquisition.has_capacity(db,now,purpose='native_render',maximum_bytes=size)
        assert native.acquisition.quota_retry_at(db,size,now)==pytest.approx(now-100+3600)
        assert native.acquisition.has_capacity(db,now+3601,purpose='native_render',maximum_bytes=size)


def register_fixture_outcome(native,lease):
    """Synthetic leases bypass resolve(), so create its durable outcome too."""
    with native.r.db() as db:
        identity=db.execute('SELECT asset,revision FROM acquisition_leases WHERE id=?',
                            (lease.acquisition.get('id'),)).fetchone()
        asset,revision=identity or (lease.scope.get('asset_id','a'*64),lease.scope.get('revision','r1'))
        db.execute("""INSERT INTO render_source_outcomes
            (id,owner,asset,revision,acquisition,state,updated) VALUES(?,?,?,?,?,'pending',?)""",
            (lease.key,lease.owner,asset,revision,lease.acquisition.get('id'),time.time()))


def test_exact_grant_and_two_source_render(provider):
    native,composition,service,app,paths,sources,owner=provider
    rev=composition['revision_id'];plan=native.production.render_plan(rev);pid=plan['plan_id']
    endpoint=f'/api/media/compositions/{rev}'
    before={asset:file_digest(path) for asset,path in paths.items()}
    with TestClient(app) as client:
        headers={'x-test':'owner'};body={'plan_id':pid,'confirmed':True}
        assert client.post(endpoint+'/render-grant',json=body).status_code==401
        assert client.post(endpoint+'/renders',headers=headers,json=body).status_code==403
        assert client.post(endpoint+'/render-grant',headers=headers,json={**body,'confirmed':False}).status_code==403
        assert client.post(endpoint+'/render-grant',headers=headers,json={**body,'plan_id':'a'*64}).status_code==409
        grant=client.post(endpoint+'/render-grant',headers=headers,json=body)
        assert grant.status_code==200,grant.text
        job=client.post(endpoint+'/renders',headers=headers,json=body)
        assert job.status_code==200,job.text
        key=job.json()['job_id']
        claimed=[]
        for _ in range(2):
            source=claim(sources,owner);claimed.append(source['asset_id'])
            assert source['job_id']==key and source['plan_id']==pid
            assert source['request_id']==grant.json()['request_id']
            assert source['execution_grant']==grant.json()['grant_id']
            assert source['composition_revision']==rev
            assert source['intervals_us']==((500000,1500000),)
            with pytest.raises(HTTPException) as denied:sources.active('other-agent',source['session_id'])
            assert denied.value.status_code==404
            deliver(native,sources,owner,source,paths[source['asset_id']])
        assert set(claimed)==set(paths)
        result=wait(service,key)
        assert result['state']=='completed',result
        assert result['publishing_allowed'] is False
        assert len([s for s in probe(service.output(key,'video'))['streams'] if s['codec_type']=='audio'])==1
        assert client.post(endpoint+'/renders',headers=headers,json=body).status_code==403
    assert before=={asset:file_digest(path) for asset,path in paths.items()}
    assert not list(sources.root.iterdir())
    with native.r.db() as db:
        rows=db.execute('SELECT id,reserved FROM render_source_buffers').fetchall()
        assert len(rows)==1 and rows[0][0]==key
        assert rows[0][1]==sum(p.stat().st_size for p in (service.root/key).iterdir())
        assert db.execute("SELECT count(*) FROM acquisition_leases WHERE purpose='render_source' AND state='completed'").fetchone()[0]==2
    service.release_temporary(key)
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0


def fidelity_fixture(manifest):
    rows=[]
    for seg in manifest['segments']:
        d=seg['duration_us'];length=min(1200000,d//2)
        rows.append(dict(asset_id=seg['source']['asset_id'],revision=seg['source']['revision'],
            source_start_us=seg['source_start_us'],timeline_start_us=seg['timeline_start_us'],duration_us=d,
            frames=[dict(offset_us=d*i//4,source_actual_us=seg['source_start_us']+d*i//4,
                output_actual_us=seg['timeline_start_us']+d*i//4,rgb_mae_ppm=12000) for i in (1,2,3)],
            audio=dict(state='matched',offset_us=(d-length)//2,duration_us=length,
                correlation_ppm=980000,lag_us=1000,rms_ratio_ppm=1000000,peak_margin_ppm=300000)))
    return dict(schema_version=1,method='native_decoded_interval_samples_v1',segments=rows)


def test_native_fidelity_bound_to_intervals_and_derived_status():
    import copy
    manifest={'audio':'preserve','segments':[dict(source=dict(asset_id=c*64,revision='r1'),
        source_start_us=1000000,timeline_start_us=i*2000000,duration_us=2000000)
        for i,c in enumerate('ab')]}
    evidence=fidelity_fixture(manifest)
    def bind(value):return bound_fidelity(FidelityEvidence.model_validate(value),manifest,'c'*64)
    assert bind(evidence)['status']=='sampled_match'
    wrong=copy.deepcopy(evidence);wrong['segments'][0]['frames'][0]['rgb_mae_ppm']=90000
    assert bind(wrong)['status']=='mismatch'
    wrong=copy.deepcopy(evidence);wrong['segments'][0]['audio']['peak_margin_ppm']=0
    with pytest.raises(ValueError,match='state mismatch'):bind(wrong)
    wrong['segments'][0]['audio']['state']='ambiguous'
    assert bind(wrong)['status']=='inconclusive'
    wrong=copy.deepcopy(evidence);wrong['segments'][0]['revision']='stale'
    with pytest.raises(ValueError,match='interval changed'):bind(wrong)
    wrong=copy.deepcopy(evidence);wrong['segments'][0]['frames'][0]['output_actual_us']+=100000
    with pytest.raises(ValueError,match='outside exact interval'):bind(wrong)



def test_native_picture_diagnostics_bound_to_output_mapped_times():
    import copy
    segment=dict(source=dict(asset_id='a'*64,revision='original-r1'),
        source_start_us=67280000,timeline_start_us=1668000,duration_us=1320000)
    manifest={'schema_version':2,'audio':'preserve','segments':[segment],
        'dialogue_segments':[segment]}
    evidence=fidelity_fixture({'segments':[segment,segment]})
    evidence.update(schema_version=2,method='native_independent_tracks_v2')
    picture,dialogue=evidence['segments']
    picture['role']='picture';picture.pop('audio')
    dialogue['role']='dialogue';dialogue['frames']=[]
    geometry={'decoded_width':192,'decoded_height':108,'sample_width':96,
        'sample_height':54,'content_width_milli':96000,'content_height_milli':54000,
        'comparison_space':'sRGB_8bit_contain'}
    stream={'natural_width_milli':1920000,'natural_height_milli':1080000,
        'oriented_width_milli':1920000,'oriented_height_milli':1080000,
        'transform_ppm':[1000000,0,0,1000000,0,0],
        'primaries':'ITU_R_709_2','transfer':'ITU_R_709_2','matrix':'ITU_R_709_2'}
    picture.update(source_stream=stream,output_stream=stream)
    for frame in picture['frames']:
        mapped=segment['source_start_us']+frame['output_actual_us']-segment['timeline_start_us']
        frame.update(source_requested_us=mapped,output_requested_us=frame['output_actual_us'],
            source_mapped_output_us=mapped,channel_mae_ppm=[12000]*3,
            source_mean_rgb=[100]*3,output_mean_rgb=[101]*3,
            border_mae_ppm=13000,center_mae_ppm=11000,
            source_geometry=geometry,output_geometry=geometry)
    def bind(value):return bound_fidelity(FidelityEvidence.model_validate(value),manifest,'c'*64)
    assert bind(evidence)['status']=='sampled_match'
    assert bind(evidence)['segments'][0]['source_stream']['natural_width_milli']==1920000
    for field,value,reason in (
        ('source_mapped_output_us',0,'mapping changed'),
        ('channel_mae_ppm',[0]*3,'picture metrics'),
        ('output_geometry',None,'bounded picture diagnostic'),
        ('source_requested_us',0,'mapping changed')):
        forged=copy.deepcopy(evidence)
        if value is None:forged['segments'][0]['frames'][0].pop(field)
        else:forged['segments'][0]['frames'][0][field]=value
        with pytest.raises(ValueError,match=reason):bind(forged)
    forged=copy.deepcopy(evidence);forged['segments'][0].pop('source_stream')
    with pytest.raises(ValueError,match='bounded stream diagnostic'):bind(forged)
    legacy=copy.deepcopy(evidence)
    for frame in legacy['segments'][0]['frames']:
        for field in ('source_requested_us','output_requested_us','source_mapped_output_us',
                'channel_mae_ppm','source_mean_rgb','output_mean_rgb','border_mae_ppm',
                'center_mae_ppm','source_geometry','output_geometry'):
            frame.pop(field)
    legacy['segments'][0].pop('source_stream');legacy['segments'][0].pop('output_stream')
    assert bind(legacy)['status']=='sampled_match'


def test_native_local_grant_output_receipt_and_no_acquisition(provider,tmp_path):
    import json,subprocess
    from bridge.render_executor import encoding_command
    native,composition,service,app,paths,sources,owner=provider
    rev=composition['revision_id'];plan=native.production.render_plan(rev);pid=plan['plan_id']
    endpoint=f'/api/media/compositions/{rev}'
    body={'plan_id':pid,'confirmed':True,'mode':'native_local'}
    headers={'x-test':'owner'}
    before={asset:file_digest(path) for asset,path in paths.items()}
    # Produce a real fixture derivative without involving Photos or the bridge resolver.
    inputs=[paths[s['source']['asset_id']] for s in plan['plan']['segments']]
    output=tmp_path/'native-fixture.mp4'
    subprocess.run(encoding_command(plan['plan'],inputs,[probe(p) for p in inputs])+['-y',str(output)],check=True,capture_output=True)
    with TestClient(app) as client:
        assert client.post(endpoint+'/render-grant',headers=headers,json=body).status_code==409
        sources.claim(owner,native_local=True)
        assert client.post(endpoint+'/render-grant',json=body).status_code==401
        grant=client.post(endpoint+'/render-grant',headers=headers,json=body)
        assert grant.status_code==200,grant.text
        assert grant.json()['mode']=='native_local' and grant.json()['network_allowed'] is False
        assert grant.json()['temporary_processing_copy'] is False
        assert client.post(endpoint+'/renders',headers=headers,json={'plan_id':pid,'confirmed':True}).status_code==403
        with pytest.raises(PermissionError):service.stream_saved(rev,pid,True,lambda _:None)
        job=client.post(endpoint+'/renders',headers=headers,json=body)
        assert job.status_code==200,job.text
        key=job.json()['job_id'];deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            assert sources.claim(owner)['job'] is None
            work=sources.claim(owner,native_local=True)['job']
            if work:break
            time.sleep(.05)
        assert work and work['mode']=='native_local' and work['job_id']==key
        assert work['execution_grant']==grant.json()['grant_id']
        assert work['playback']['manifest']['plan_id']==pid
        assert work['playback']['manifest']['network_allowed'] is False
        assert set(s['asset_id'] for s in work['playback']['sources'])==set(paths)
        assert 'acquisition' not in work
        with pytest.raises(HTTPException) as denied:sources.active('other-agent',work['session_id'])
        assert denied.value.status_code==404
        raw=output.read_bytes()
        for offset in range(0,len(raw),CHUNK):
            part=raw[offset:offset+CHUNK]
            assert sources.chunk(owner,work['session_id'],Chunk(offset=offset,data=base64.b64encode(part).decode()))['offset']==offset+len(part)
        evidence=fidelity_fixture(work['playback']['manifest'])
        receipt=Complete(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True,source_hashes=before,fidelity=evidence)
        assert sources.complete(owner,work['session_id'],receipt)['state']=='ready'
        result=wait(service,key)
        assert result['state']=='completed',result
        assert result['source_content_sha256']==before and result['mode']=='native_local'
        assert result['source_hash_verification']=='authenticated_native_attestation'
        assert result['artifact']['sha256']==file_digest(output)
        manifest=json.loads(service.output(key,'metadata').read_text())
        assert manifest['lineage']['source_access']=='native_local_original'
        assert result['native_fidelity']['artifact_sha256']==result['artifact']['sha256']
        assert result['native_fidelity']['status']=='sampled_match'
        assert manifest['lineage']['native_fidelity']==result['native_fidelity']
        assert not result['publishing_allowed'] and not manifest['publishing_allowed']
        assert 'Synthetic red' in service.output(key,'captions').read_text()
        assert client.post(endpoint+'/renders',headers=headers,json=body).status_code==403
    assert not sources.sessions and not list(sources.root.iterdir())
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==1
    service.release_temporary(key)
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
    assert before=={asset:file_digest(path) for asset,path in paths.items()}


@pytest.mark.parametrize('action',['cancel','revoke','bad_provenance','policy'])
def test_native_local_output_failure_releases_reservation(provider,action):
    native,composition,service,app,paths,sources,owner=provider
    rev=composition['revision_id'];plan=native.production.render_plan(rev)
    sources.claim(owner,native_local=True)
    grant=sources.issue(plan,True,'native_local')
    job=service.submit(rev,plan['plan_id'],True,mode='native_local')
    deadline=time.monotonic()+10
    work=None
    while time.monotonic()<deadline:
        work=sources.claim(owner,native_local=True)['job']
        if work:break
        time.sleep(.05)
    assert work
    key=work['session_id'];data=b'partial native output'
    sources.chunk(owner,key,Chunk(offset=0,data=base64.b64encode(data).decode()))
    if action=='cancel':service.cancel(job['job_id'])
    elif action=='revoke':sources.revoke(grant['grant_id'])
    elif action=='bad_provenance':
        with pytest.raises(HTTPException) as invalid:
            sources.complete(owner,key,Complete(bytes=len(data),sha256=hashlib.sha256(data).hexdigest(),native_copy_removed=True,source_hashes={}))
        assert invalid.value.status_code==409
    else:
        policy=native.acquisition.status()
        native.acquisition.configure(Update(**{**policy['policy'],'paused':True},expected_epoch=policy['epoch'],confirmed=True,provenance='fixture pause'))
    result=wait(service,job['job_id'])
    assert result['state'] in ('failed','cancelled'),result
    deadline=time.monotonic()+3
    while (sources.sessions or service.lock.locked()) and time.monotonic()<deadline:time.sleep(.05)
    assert not sources.sessions and not list(sources.root.iterdir()) and not list(service.root.iterdir())
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0



@pytest.mark.parametrize('action',['cancel','revoke','bad_receipt','policy'])
def test_source_fail_closed_and_cleanup(provider,action):
    native,composition,service,app,paths,sources,owner=provider
    rev=composition['revision_id'];plan=native.production.render_plan(rev)
    grant=sources.issue(plan,True)
    job=service.submit(rev,plan['plan_id'],True)
    source=claim(sources,owner);key=source['session_id']
    raw=paths[source['asset_id']].read_bytes()
    if action=='bad_receipt':
        native.acquisition.finish(owner,source['acquisition']['id'],len(raw),'active')
        sources.chunk(owner,key,Chunk(offset=0,data=base64.b64encode(raw).decode()))
        with pytest.raises(HTTPException) as invalid:
            sources.complete(owner,key,Complete(bytes=len(raw),sha256='a'*64,native_copy_removed=True))
        assert invalid.value.status_code==409
    elif action=='cancel':service.cancel(job['job_id'])
    elif action=='revoke':sources.revoke(grant['grant_id'])
    else:
        policy=native.acquisition.status()
        native.acquisition.configure(Update(**{**policy['policy'],'paused':True},
            expected_epoch=policy['epoch'],confirmed=True,provenance='fixture pause'))
    result=wait(service,job['job_id'])
    assert result['state'] in ('failed','cancelled'),result
    deadline=time.monotonic()+3
    while sources.sessions and time.monotonic()<deadline:time.sleep(.05)
    assert not sources.sessions
    assert not list(sources.root.iterdir())
    assert not (service.root/job['job_id']).exists()
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0


def test_expired_unused_grant_does_not_block_new_authorization(provider):
    native,composition,service,app,paths,sources,owner=provider
    plan=native.production.render_plan(composition['revision_id'])
    first=sources.issue(plan,True)
    with pytest.raises(ValueError,match='Another render execution grant'):
        sources.issue(plan,True)
    with sources.lock:
        sources.grant['expires']=time.monotonic()-1
    second=sources.issue(plan,True)
    assert first['grant_id']!=second['grant_id']
    assert second['plan_id']==plan['plan_id']
    assert sources.revoke(second['grant_id'])=={'revoked':True}

def test_orphan_source_buffer_is_reclaimed_after_restart(provider):
    """A crash before the durable ledger insert cannot strand source bytes."""
    from bridge.photokit_render_sources import PhotoKitRenderSources
    native,composition,service,app,paths,sources,owner=provider
    orphan=sources.root/('a'*48)
    orphan.mkdir(mode=0o700)
    (orphan/'source.mov').write_bytes(b'unfinished synthetic acquisition')
    restored=PhotoKitRenderSources(native,sources.root,service.root)
    assert restored.root==sources.root
    assert not orphan.exists()


def test_source_restart_rejects_symlinked_orphan(provider,tmp_path):
    from bridge.photokit_render_sources import PhotoKitRenderSources
    native,composition,service,app,paths,sources,owner=provider
    link=sources.root/('b'*48)
    link.symlink_to(tmp_path,target_is_directory=True)
    with pytest.raises(ValueError,match='Unexpected private source spool entry'):
        PhotoKitRenderSources(native,sources.root,service.root)
    assert link.is_symlink()
    link.unlink()


def test_stream_source_grant_requires_explicit_owner_confirmation(provider):
    """Streaming cannot use the native spool without an exact source grant."""
    native,composition,service,app,paths,sources,owner=provider
    import io
    plan=native.production.render_plan(composition['revision_id'])
    buffer=io.BytesIO()
    with pytest.raises(PermissionError,match='Separate exact'):
        service.stream_saved(composition['revision_id'],plan['plan_id'],True,buffer.write)
    assert sources.grant is None
    issued=sources.issue(plan,True)
    with pytest.raises(ValueError,match='confirmation'):
        service.stream_saved(composition['revision_id'],plan['plan_id'],False,buffer.write)
    assert sources.grant['state']=='issued'
    assert sources.revoke(issued['grant_id'])=={'revoked':True}
    with pytest.raises(PermissionError,match='Separate exact'):
        service.stream_saved(composition['revision_id'],plan['plan_id'],True,buffer.write)


def test_source_completion_retains_reservation_atomically(provider):
    """A failed retained-buffer handoff must not free the active reservation."""
    import sqlite3
    from bridge.photokit_render_sources import Lease
    native,composition,service,app,paths,sources,owner=provider
    plan=native.production.render_plan(composition['revision_id'])
    source=plan['plan']['segments'][0]['source']
    key='b'*48
    with native.r.db() as db:
        acquisition=native.acquisition.reserve(db,owner,source['asset_id'],source['revision'],'render_source')
        db.execute('INSERT INTO render_source_buffers VALUES(?,?,?,?,?)',
                   (key,str(sources.root),0,owner,acquisition['id']))
        db.execute("""CREATE TRIGGER fail_retained_buffer BEFORE UPDATE ON render_source_buffers
            BEGIN SELECT RAISE(ABORT,'fixture handoff failure'); END""")
    raw=b'generated source receipt'
    native.acquisition.finish(owner,acquisition['id'],len(raw),'active')
    directory=sources.root/key
    directory.mkdir(mode=0o700)
    partial=directory/'source.mov.partial'
    partial.write_bytes(raw)
    verified=directory/'source.mov'
    lease=Lease(key,{},owner,'fixture',acquisition,partial,lambda:None,
                time.monotonic()+30,2,state='claimed',received=len(raw))
    lease.checksum.update(raw)
    sources.sessions[key]=lease
    register_fixture_outcome(native,lease)
    receipt=Complete(bytes=len(raw),sha256=lease.checksum.hexdigest(),native_copy_removed=True)
    with pytest.raises(sqlite3.IntegrityError,match='fixture handoff failure'):
        sources.complete(owner,key,receipt)
    assert partial.read_bytes()==raw
    assert not verified.exists()
    assert lease.state=='claimed'
    with native.r.db() as db:
        assert db.execute('SELECT state FROM acquisition_leases WHERE id=?',(acquisition['id'],)).fetchone()[0]=='active'
        assert db.execute('SELECT reserved FROM render_source_buffers WHERE id=?',(key,)).fetchone()[0]==0
        db.execute('DROP TRIGGER fail_retained_buffer')
    assert sources.complete(owner,key,receipt)=={'state':'ready','bytes':len(raw)}
    assert not partial.exists()
    assert verified.read_bytes()==raw
    assert lease.path==verified
    assert sources.complete(owner,key,receipt)=={'state':'ready','bytes':len(raw)}
    with pytest.raises(HTTPException) as duplicate:
        sources.complete(owner,key,receipt.model_copy(update={'sha256':'a'*64}))
    assert duplicate.value.status_code==409
    with native.r.db() as db:
        assert db.execute('SELECT state FROM acquisition_leases WHERE id=?',(acquisition['id'],)).fetchone()[0]=='completed'
        assert db.execute('SELECT reserved FROM render_source_buffers WHERE id=?',(key,)).fetchone()[0]==len(raw)
    sources.sessions.pop(key)


def test_render_waits_for_background_acquisition_without_expanding_policy(provider):
    native,composition,service,app,paths,sources,owner=provider
    plan=native.production.render_plan(composition['revision_id'])
    first=plan['plan']['segments'][0]['source']
    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        busy=native.acquisition.reserve(db,owner,first['asset_id'],first['revision'],'visual')
    assert busy
    before=native.acquisition.status()
    sources.issue(plan,True)
    job=service.submit(composition['revision_id'],plan['plan_id'],True)
    try:
        time.sleep(.4)
        assert service.status(job['job_id'])['state'] not in ('failed','cancelled')
        assert sources.claim(owner)['job'] is None
    finally:
        native.acquisition.finish(owner,busy['id'],0,'unused')
    for _ in range(2):
        source=claim(sources,owner)
        deliver(native,sources,owner,source,paths[source['asset_id']])
    result=wait(service,job['job_id'])
    assert result['state']=='completed',result
    assert native.acquisition.status()['policy']==before['policy']
    service.release_temporary(job['job_id'])
    assert not list(sources.root.iterdir())


@pytest.mark.parametrize('jit',[False,'mixed','all_cloud'])
def test_scoped_multitrack_stages_intervals_and_releases_originals(provider,monkeypatch,jit):
    from bridge.multitrack_render import build_track_render_plan
    from test_multitrack_render import draft
    import subprocess,struct,math
    native,composition,service,app,paths,sources,owner=provider
    d=draft(paths)
    # Real saved-plan authority is exercised by the separate API tests.
    monkeypatch.setattr(native.production,'get_track_draft',lambda *args:d)
    output=dict(container='mp4',width=320,height=180,fit='contain')
    plan=build_track_render_plan(d,output)
    if jit:
        # A valid MP4 free box exercises a full negotiated chunk plus a tail
        # without changing decoded media or checking in large fixture files.
        for path in paths.values():
            with path.open('ab') as f:
                f.write(struct.pack('>I4s',JIT_CHUNK+8,b'free')+bytes(JIT_CHUNK))
    before={asset:file_digest(path) for asset,path in paths.items()}
    if jit:
        from bridge.photokit_render_sources import TrackConfirm,ManagedSourceApproval
        d.update(draft_id='d'*64,revision_id='e'*64)
        d['content']['profile']='personal_story'
        monkeypatch.setattr(native.production,'_read_track_revision',lambda *args:d)
        with native.r.db() as db:
            db.execute('INSERT INTO editorial_track_drafts VALUES(?,?,?,?)',(d['draft_id'],'fixture',d['revision_id'],time.time()))
        plan=build_track_render_plan(d,output)
        cloud=set(paths) if jit=='all_cloud' else {next(iter(paths))}
        approval=TrackConfirm(plan_id=plan['plan_id'],revision=d['revision_id'],confirmed=True,
            mode='source_transfer',managed_confirmed=True,managed_sources=[ManagedSourceApproval(asset_id=a,revision='r1') for a in sorted(cloud)],
            managed_max_source_bytes=8*1024**2,managed_total_bytes=len(cloud)*8*1024**2)
        sources.claim(owner,jit_source_transfer=True)
        assert sources.issue(plan,True,'source_transfer',approval)['jit_source_transfer']
    else:sources.issue(plan,True)
    if jit=='all_cloud':
        # Exercise the actual guarded track submission with competing SQLite writer.
        with native.r.db() as writer:
            writer.execute('BEGIN IMMEDIATE')
            with pytest.raises(ValueError,match='Render admission busy'):
                service.submit_tracks(d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
            assert writer.execute('SELECT count(*) FROM render_jobs').fetchone()[0]==0
            assert writer.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
        assert sources.grant is None and not service.lock.locked()
        assert not service.tasks and not service.cancellations and not service._workers
        assert sources.issue(plan,True,'source_transfer',approval)['jit_source_transfer']
    job=service.submit_tracks(d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
    for _ in range(2):
        if jit:
            deadline=time.monotonic()+10
            source=None
            while time.monotonic()<deadline:
                assert sources.claim(owner)['job'] is None
                source=sources.claim(owner,jit_source_transfer=True)['job']
                if source:break
                time.sleep(.05)
            assert source and source['jit_source_transfer'] and 'acquisition' not in source
            assert source['chunk_max_bytes']==JIT_CHUNK==4*CHUNK
        else:source=claim(sources,owner)
        # At acquisition of the next source, no previous original may remain.
        assert len(list(sources.root.glob('*/source.mov.partial')))==1
        assert not list(sources.root.glob('*/source.mov'))
        if jit:
            pair=ManagedSourceApproval(asset_id=source['asset_id'],revision=source['revision'])
            raw=paths[source['asset_id']].read_bytes()
            assert source['network_approved']==(source['asset_id'] in cloud)
            if source['network_approved']:
                lease=sources.reserve_managed(owner,source['session_id'],pair)
                native.acquisition.finish(owner,lease['id'],len(raw),'active')
            else:
                with pytest.raises(PermissionError):sources.reserve_managed(owner,source['session_id'],pair)
            assert len(raw)>JIT_CHUNK
            with pytest.raises(HTTPException) as wrong:
                sources.chunk(owner,source['session_id'],Chunk(offset=1,data=base64.b64encode(raw[:JIT_CHUNK]).decode()))
            assert wrong.value.status_code==409
            key=source['session_id']
            assert source['binary_source_transfer'] is True
            assert sources.offset(owner,key)=={'offset':0}
            with pytest.raises(HTTPException) as denied:
                sources.offset('other-agent',key)
            assert denied.value.status_code==404
            route='/api/media/agent/render-sources/'+key
            # Inject identity at the authentication boundary, not the transfer methods.
            with monkeypatch.context() as auth:
                def authenticate(req):
                    identity=req.headers.get('x-test-agent')
                    if not identity:raise HTTPException(401)
                    return identity
                auth.setattr(native,'authenticate',authenticate)
                headers={'x-test-agent':owner,'content-type':'application/octet-stream','upload-offset':'0'}
                with TestClient(app) as client:
                    assert client.get(route+'/offset').status_code==401
                    assert client.get(route+'/offset',headers={'x-test-agent':'other-agent'}).status_code==404
                    assert client.patch(route+'/chunk',headers={**headers,'content-type':'text/plain'},content=b'x').status_code==415
                    assert client.patch(route+'/chunk',headers={**headers,'upload-offset':'-1'},content=b'x').status_code==422
                    assert client.patch(route+'/chunk',headers=headers,content=bytes(JIT_CHUNK+1)).status_code==413
                    assert client.get(route+'/offset',headers=headers).json()=={'offset':0}
                    for offset in range(0,len(raw),JIT_CHUNK):
                        part=raw[offset:offset+JIT_CHUNK]
                        h={**headers,'upload-offset':str(offset)}
                        assert client.get(route+'/offset',headers=h).json()=={'offset':offset}
                        response=client.patch(route+'/chunk',headers=h,content=part)
                        assert response.status_code==200,response.text
                        # Discard the acknowledgement and recover using only GET.
                        assert client.get(route+'/offset',headers=h).json()=={'offset':offset+len(part)}
                        assert client.patch(route+'/chunk',headers=h,content=part).status_code==409
                        assert client.get(route+'/offset',headers=h).json()=={'offset':offset+len(part)}
            assert sources.sessions[key].path.read_bytes()==raw
            assert sources.sessions[key].checksum.hexdigest()==hashlib.sha256(raw).hexdigest()
            assert sources.complete(owner,source['session_id'],Complete(bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True))['state']=='ready'
        else:deliver(native,sources,owner,source,paths[source['asset_id']])
    result=wait(service,job['job_id'])
    assert result['state']=='completed',result
    video=service.output(job['job_id'],'video')
    for timestamp,channel in ((.25,0),(.75,2),(1.75,0)):
        pixel=subprocess.check_output(['ffmpeg','-v','error','-ss',str(timestamp),'-i',str(video),'-frames:v','1','-vf','scale=1:1','-f','rawvideo','-pix_fmt','rgb24','-'])
        assert pixel[channel]>200 and sum(pixel)-pixel[channel]<60
    raw=subprocess.check_output(['ffmpeg','-v','error','-ss','0.65','-t','0.5','-i',str(video),'-vn','-ac','1','-ar','48000','-f','s16le','-'])
    samples=struct.unpack('<'+'h'*(len(raw)//2),raw)
    assert math.sqrt(sum(x*x for x in samples)/len(samples))>1000
    crossings=sum((a>=0)!=(b>=0) for a,b in zip(samples,samples[1:]))
    assert 420<crossings*48000/(2*len(samples))<460
    import json
    manifest=json.loads(service.output(job['job_id'],'metadata').read_text())
    assert manifest['lineage']['source_content_sha256']==before
    fidelity=result['multitrack_fidelity']
    assert fidelity==manifest['lineage']['multitrack_fidelity']
    assert fidelity['artifact_sha256']==result['artifact']['sha256']
    assert fidelity['method']=='scoped_original_decoded_samples_v2'
    assert len(fidelity['segments'])==len(plan['plan']['segments'])+len(plan['plan']['dialogue_segments'])
    assert all(row['source_sha256']==before[row['source']['asset_id']] for row in fidelity['segments'])
    assert all(frame['state']=='matched' for row in fidelity['segments'] if row['role']=='picture' for frame in row['frames'])
    for row in fidelity['segments']:
        for frame in row.get('frames',[]):
            assert row['source_interval']['start']<=frame['source_actual_us']<row['source_interval']['end']
            assert row['timeline_start_us']<=frame['output_actual_us']<row['timeline_start_us']+row['duration_us']
    assert all(row['audio']['state'] in ('matched','ambiguous') for row in fidelity['segments'] if row['role']=='dialogue')
    # Periodic synthetic tone cannot establish a unique synchronization lag.
    assert fidelity['status'] in ('sampled_match','inconclusive')
    assert fidelity['picture_sampling']=='same_decode_measured_pts'
    assert manifest['publishing_allowed'] is False
    assert not list(sources.root.iterdir()) and not list(service.root.glob('.work-*'))
    service.release_temporary(job['job_id'])
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
        if jit:
            assert sorted(tuple(row) for row in db.execute("SELECT asset,state,actual FROM acquisition_leases"))==sorted(
                (a,'completed',paths[a].stat().st_size) for a in cloud)


@pytest.mark.parametrize('cancel',[False,True])
def test_scoped_stage_reservation_released_on_interruption_and_retry(provider,cancel):
    from bridge.multitrack_render import build_track_render_plan
    from bridge.render_executor import RenderCancelled
    from test_multitrack_render import draft
    native,composition,service,app,paths,sources,owner=provider
    plan=build_track_render_plan(draft(paths),dict(container='mp4',width=320,height=180,fit='contain'))
    job={'job_id':'fixture','revision':'fixture'}
    request={'request_id':'fixture'}
    seen=[]
    def interrupt():
        with native.r.db() as db:
            rows=db.execute('SELECT id,reserved FROM render_source_buffers').fetchall()
            assert len(rows)==1 and rows[0][1]==96*1024**2+min(256*1024**2,
                native.acquisition.status()['policy']['temporary_budget_bytes']//4)
            assert (service.root/('.work-'+rows[0][0])).is_dir()
            seen.append(rows[0][0])
        if cancel:raise RenderCancelled()
        raise RuntimeError('fixture interruption')
    for _ in range(2):
        with pytest.raises(RenderCancelled if cancel else RuntimeError):
            with service._stage_scoped_tracks(job,plan,request,interrupt):
                pytest.fail('Interrupted stage must not yield')
        assert not list(service.root.glob('.work-*'))
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
    assert len(set(seen))==2


def test_scoped_stage_admission_rejection_does_not_release_unowned_reservation(provider,monkeypatch):
    from bridge.multitrack_render import build_track_render_plan
    from test_multitrack_render import draft
    native,composition,service,app,paths,sources,owner=provider
    plan=build_track_render_plan(draft(paths),dict(container='mp4',width=320,height=180,fit='contain'))
    accounting=service._output_accounting()
    assert accounting is not None
    def reject(*args):
        assert not list(service.root.glob('.work-*'))
        raise ValueError('fixture capacity rejection')
    def unexpected_release(*args):
        pytest.fail('Rejected admission must not release an unowned reservation')
    monkeypatch.setattr(accounting,'reserve_buffer',reject)
    monkeypatch.setattr(service,'_release_output_reservation',unexpected_release)
    with pytest.raises(ValueError,match='fixture capacity rejection'):
        with service._stage_scoped_tracks({'job_id':'fixture','revision':'fixture'},plan,{'request_id':'fixture'},lambda:None):
            pytest.fail('Rejected stage must not yield')
    assert not list(service.root.glob('.work-*'))


def test_short_dialogue_keeps_minimum_pcm_window(monkeypatch):
    from bridge import render_executor as renderer
    import random
    rng=random.Random(84)
    samples=tuple(rng.uniform(-.3,.3) for _ in range(6400))
    calls=[]
    def read(path,start,length,check):
        calls.append((start,length))
        return samples
    monkeypatch.setattr(renderer,'_fidelity_pcm',read)
    for duration in (468000,279999,239999):
        segment={'duration':duration,'source_interval':{'start':4500000,'end':4500000+duration},
                 'timeline_start':1200000,'source':{}}
        verifier=renderer.ScopedTrackFidelity({'output':{'width':1280,'height':720},
            'segments':[],'dialogue_segments':[segment]})
        verifier.collect(0,segment,'dialogue',None,'a'*64,lambda:None)
        result=verifier.finish(None,{'sha256':'b'*64},lambda:None)
        assert result['status']==('sampled_match' if duration==468000 else 'inconclusive')
    assert calls==[(4534000,400000),(1234000,400000)]


def test_multitrack_pcm_fidelity_retains_phase_and_rejects_wrong_dialogue():
    from bridge.render_executor import _pcm_fidelity
    import random
    rng=random.Random(93)
    samples=tuple(rng.uniform(-.3,.3) for _ in range(19200))
    check=lambda:None
    same=_pcm_fidelity(samples,samples,check)
    assert same['state']=='matched' and same['lag_us']==0
    shifted=_pcm_fidelity(samples,(0.,)+samples[:-1],check)
    assert shifted['state']=='matched' and abs(shifted['lag_us']) in (62,63)
    late=_pcm_fidelity(samples,(0.,)*960+samples[:-960],check)
    assert late['state']=='mismatch' and abs(late['lag_us'])==60000
    wrong=tuple(rng.uniform(-.3,.3) for _ in samples)
    assert _pcm_fidelity(samples,wrong,check)['state']=='mismatch'
    assert _pcm_fidelity((0.,)*19200,(0.,)*19200,check)['state']=='silent'
    assert _pcm_fidelity(None,samples,check)['state']=='insufficient'

def test_multitrack_picture_fidelity_rejects_wrong_pts_even_for_identical_pixels():
    from bridge.render_executor import _picture_fidelity
    row={'source_interval':{'start':1000000,'end':2000000},
         'timeline_start_us':3000000,'duration_us':1000000}
    pixels=bytes([20,100,150])*4
    assert _picture_fidelity((pixels,1250000),(pixels,3250000),row,250000)['state']=='matched'
    late=_picture_fidelity((pixels,1250000),(pixels,3350000),row,250000)
    assert late['state']=='mismatch' and late['rgb_mae_ppm']==0
    assert _picture_fidelity((pixels,1999999),(pixels,4000000),row,999999)['state']=='mismatch'
    assert _picture_fidelity((pixels,1200000),(pixels,3300000),row,250000)['state']=='mismatch'
    assert _picture_fidelity(None,(pixels,3250000),row,250000)['state']=='insufficient'
    assert _picture_fidelity((pixels,1250000),(bytes(12),3250000),row,250000)['state']=='mismatch'


def test_native_independent_tracks_grant_receipt_and_no_source_transfer(provider,tmp_path,monkeypatch):
    import copy,json,subprocess
    from bridge.multitrack_render import build_track_render_plan
    from bridge.render_executor import encoding_command
    from test_multitrack_render import draft
    native,composition,service,app,paths,sources,owner=provider
    d=draft(paths)
    d.update(draft_id='d'*64,revision_id='e'*64)
    d['content']['profile']='personal_story'
    monkeypatch.setattr(native.production,'get_track_draft',lambda *args:d)
    monkeypatch.setattr(native.production,'_read_track_revision',lambda *args:d)
    with native.r.db() as db:
        db.execute('INSERT INTO editorial_track_drafts VALUES(?,?,?,?)',(d['draft_id'],'fixture',d['revision_id'],time.time()))
    p=build_track_render_plan(d)
    endpoint='/api/media/editorial/track-drafts/'+d['draft_id']
    body={'plan_id':p['plan_id'],'revision':d['revision_id'],'confirmed':True,'mode':'native_local'}
    headers={'x-test':'owner'}
    before={asset:file_digest(path) for asset,path in paths.items()}
    segments=p['plan']['segments']+p['plan']['dialogue_segments']
    inputs=[paths[s['source']['asset_id']] for s in segments]
    output=tmp_path/'native-track-fixture.mp4'
    subprocess.run(encoding_command(p['plan'],inputs,[probe(x) for x in inputs])+['-y',str(output)],check=True,capture_output=True)
    with TestClient(app) as client:
        sources.claim(owner,native_local=True)
        assert client.post(endpoint+'/render-grant',headers=headers,json=body).status_code==409
        sources.claim(owner,native_local=True,native_multitrack=True)
        assert client.post(endpoint+'/renders',headers=headers,json=body).status_code==403
        d['content']['profile']='blackbox_stock'
        assert client.post(endpoint+'/render-grant',headers=headers,json=body).status_code==409
        d['content']['profile']='personal_story'
        grant=client.post(endpoint+'/render-grant',headers=headers,json=body)
        assert grant.status_code==200,grant.text
        assert not grant.json()['network_allowed'] and not grant.json()['temporary_processing_copy']
        assert client.post(endpoint+'/renders',headers=headers,json={**body,'mode':'source_transfer'}).status_code==403
        job=client.post(endpoint+'/renders',headers=headers,json=body)
        assert job.status_code==200,job.text
        key=job.json()['job_id'];deadline=time.monotonic()+10;work=None
        while time.monotonic()<deadline:
            assert sources.claim(owner,native_local=True)['job'] is None
            work=sources.claim(owner,native_local=True,native_multitrack=True)['job']
            if work:break
            time.sleep(.05)
        assert work and 'render' in work and 'playback' not in work and 'acquisition' not in work
        manifest=work['render']['manifest']
        assert manifest['schema_version']==2 and manifest['surface']=='native_apple_render'
        assert manifest['plan_id']==p['plan_id'] and manifest['network_allowed'] is False
        assert len(manifest['segments'])==3 and len(manifest['dialogue_segments'])==1
        assert manifest['captions']==[]
        evidence=fidelity_fixture({'segments':manifest['segments']+manifest['dialogue_segments']})
        evidence.update(schema_version=2,method='native_independent_tracks_v2')
        for i,row in enumerate(evidence['segments']):
            if i<len(manifest['segments']):row['role']='picture';row.pop('audio')
            else:row['role']='dialogue';row['frames']=[]
        wrong=copy.deepcopy(evidence);wrong['segments'][-1]['role']='picture'
        with pytest.raises(ValueError,match='track role changed'):
            bound_fidelity(FidelityEvidence.model_validate(wrong),manifest,'f'*64)
        wrong=copy.deepcopy(evidence);wrong['segments'][-1]['asset_id']=manifest['segments'][1]['source']['asset_id']
        with pytest.raises(ValueError,match='source interval changed'):
            bound_fidelity(FidelityEvidence.model_validate(wrong),manifest,'f'*64)
        raw=output.read_bytes()
        for offset in range(0,len(raw),CHUNK):
            part=raw[offset:offset+CHUNK]
            sources.chunk(owner,work['session_id'],Chunk(offset=offset,data=base64.b64encode(part).decode()))
        receipt=Complete(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True,source_hashes=before,fidelity=evidence)
        assert sources.complete(owner,work['session_id'],receipt)['state']=='ready'
        result=wait(service,key)
        assert result['state']=='completed',result
        assert result['mode']=='native_local' and result['source_content_sha256']==before
        assert result['native_fidelity']['status']=='sampled_match'
        assert result['native_fidelity']['artifact_sha256']==result['artifact']['sha256']
        meta=json.loads(service.output(key,'metadata').read_text())
        assert meta['lineage']['native_fidelity']==result['native_fidelity']
        assert meta['lineage']['audio_policy']=='independent_dialogue_only'
        assert 'Synthetic spoken passage' in service.output(key,'captions').read_text()
        assert not result['publishing_allowed']
        service.release_temporary(key)
        # Current revision is a separate authority fence, even if plan data matches.
        with native.r.db() as db:db.execute('UPDATE editorial_track_drafts SET current_revision=? WHERE id=?',('f'*64,d['draft_id']))
        assert client.post(endpoint+'/render-grant',headers=headers,json=body).status_code==409
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
    assert not sources.sessions and not list(sources.root.iterdir()) and not list(service.root.glob('.work-*'))
    assert before=={asset:file_digest(path) for asset,path in paths.items()}


def test_independent_short_dialogue_fidelity_uses_exact_bounded_window():
    import copy
    seg=dict(source=dict(asset_id='a'*64,revision='r1'),source_start_us=4500000,
        source_end_us=4968000,timeline_start_us=1200000,duration_us=468000)
    manifest={'schema_version':2,'audio':'preserve','segments':[seg],'dialogue_segments':[seg]}
    evidence=fidelity_fixture({'segments':[seg,seg]})
    evidence.update(schema_version=2,method='native_independent_tracks_v2')
    picture,dialogue=evidence['segments']
    picture['role']='picture';picture.pop('audio')
    dialogue['role']='dialogue';dialogue['frames']=[]
    dialogue['audio'].update(duration_us=400000,offset_us=34000)
    def bind(x):return bound_fidelity(FidelityEvidence.model_validate(x),manifest,'c'*64)
    assert bind(evidence)['status']=='sampled_match'
    legacy=copy.deepcopy(evidence)
    legacy['segments'][1]['audio']={'state':'insufficient','duration_us':234000,'offset_us':117000}
    assert bind(legacy)['status']=='inconclusive'
    forged=copy.deepcopy(evidence);forged['segments'][1]['audio'].update(duration_us=234000,offset_us=117000)
    with pytest.raises(ValueError,match='audio window changed'):bind(forged)
    forged=copy.deepcopy(evidence);forged['segments'][1]['audio']['offset_us']=0
    with pytest.raises(ValueError,match='audio window changed'):bind(forged)
    short=copy.deepcopy(manifest)
    short['dialogue_segments']=[{**seg,'source_end_us':4750000,'duration_us':250000}]
    forged=copy.deepcopy(evidence);forged['segments'][1]['duration_us']=250000
    forged['segments'][1]['audio'].update(duration_us=125000,offset_us=62500)
    with pytest.raises(ValueError,match='too short'):bound_fidelity(FidelityEvidence.model_validate(forged),short,'c'*64)


def test_managed_native_exact_approval_and_rejection(provider):
    native,composition,service,app,paths,sources,owner=provider
    rev=composition['revision_id'];plan=native.production.render_plan(rev)
    identities={(s['source']['asset_id'],s['source']['revision']) for s in plan['plan']['segments']}
    approved=[dict(asset_id=a,revision=r) for a,r in sorted(identities)]
    endpoint=f'/api/media/compositions/{rev}/render-grant'
    body=dict(plan_id=plan['plan_id'],confirmed=True,mode='native_managed',
              managed_sources=approved,managed_confirmed=True,
              managed_max_source_bytes=8*1024**2,managed_total_bytes=16*1024**2)
    with TestClient(app) as client:
        headers={'x-test':'owner'}
        sources.claim(owner,native_local=True,native_managed=True)
        assert client.post(endpoint,headers=headers,json={**body,'managed_confirmed':False}).status_code in (403,409)
        assert client.post(endpoint,headers=headers,json={**body,'managed_total_bytes':1}).status_code in (403,409)
        stale=[{**approved[0],'revision':'stale'}]
        assert client.post(endpoint,headers=headers,json={**body,'managed_sources':stale}).status_code in (403,409)
        assert sources.grant is None
        response=client.post(endpoint,headers=headers,json=body)
        assert response.status_code==200,response.text
        assert response.json()['network_allowed'] is True
        sources.revoke(response.json()['grant_id'])


def test_four_managed_sources_are_sequential_and_cumulatively_bounded(provider):
    from bridge.native_agents import Discovery,VirtualClip
    from bridge.production import Composition,Output
    from bridge.photokit_render_sources import CompositionConfirm,ManagedSourceApproval
    native,_,service,app,paths,sources,owner=provider
    third=native.discover(owner,Discovery(assets=[dict(local_identifier='third',revision='r1',
        filename='third.mov',duration=2,width=320,height=180)]))['assets'][0]['asset_id']
    fourth=native.discover(owner,Discovery(assets=[dict(local_identifier='fourth',revision='r1',
        filename='fourth.mov',duration=2,width=320,height=180)]))['assets'][0]['asset_id']
    clips=[native.clip(VirtualClip(asset_id=a,revision='r1',start=.5,end=1.5,name='fixture'))['clip_id']
           for a in [*paths,third,fourth]]
    composition=native.production.compose(Composition(name='Four fixtures',selection_ids=clips,
        output=Output(container='mp4',width=320,height=180,fit='contain')))
    rev=composition['revision_id'];plan=native.production.render_plan(rev)
    approved=[ManagedSourceApproval(asset_id=a,revision='r1') for a in [*paths,third,fourth]]
    data=dict(plan_id=plan['plan_id'],confirmed=True,mode='native_managed',managed_sources=approved,
              managed_confirmed=True,managed_max_source_bytes=8*1024**2,managed_total_bytes=32*1024**2)
    sources.claim(owner,native_local=True,native_managed=True)
    with pytest.raises(ValueError):sources.issue(plan,True,'native_managed',CompositionConfirm(**{**data,'managed_total_bytes':1}))
    sources.issue(plan,True,'native_managed',CompositionConfirm(**data))
    job=service.submit(rev,plan['plan_id'],True,mode='native_managed')
    deadline=time.monotonic()+10
    while time.monotonic()<deadline:
        work=sources.claim(owner,native_local=True,native_managed=True)['job']
        if work:break
        time.sleep(.05)
    assert work
    leases=[]
    for i,identity in enumerate(approved):
        lease=sources.reserve_managed(owner,work['session_id'],identity);leases.append(lease['id'])
        if i<len(approved)-1:
            with pytest.raises(ValueError,match='not completed'):
                sources.reserve_managed(owner,work['session_id'],approved[i+1])
        native.acquisition.finish(owner,lease['id'],100,'retained')
        # A verified independent local reference allows the native spool to
        # be deleted early. Its positive receipt must not invalidate the job.
        if i%2==0:
            native.acquisition.finish(owner,lease['id'],100,'completed')
        assert sources.authorize(plan['plan_id'],sources.grant['request_id'])
    # Completed copies charge actual bytes; retained copies keep their full
    # reservation until cleanup is acknowledged.
    assert sources.grant['managed_reserved']==16*1024**2+200
    with pytest.raises((PermissionError,ValueError)):
        sources.reserve_managed(owner,work['session_id'],approved[0])
    sources.fail(owner,work['session_id'],'unavailable')
    for key in leases:native.acquisition.finish(owner,key,100,'completed')


def test_managed_aggregate_exhaustion_does_not_reserve_next_source(provider):
    from bridge.photokit_render_sources import CompositionConfirm,ManagedSourceApproval
    native,composition,service,app,paths,sources,owner=provider
    plan=native.production.render_plan(composition['revision_id'])
    approved=[ManagedSourceApproval(asset_id=a,revision='r1') for a in paths]
    sources.claim(owner,native_local=True,native_managed=True)
    approval=CompositionConfirm(plan_id=plan['plan_id'],confirmed=True,mode='native_managed',
        managed_confirmed=True,managed_sources=approved,managed_max_source_bytes=8*1024**2,
        managed_total_bytes=8*1024**2+99)
    sources.issue(plan,True,'native_managed',approval)
    job=service.submit(composition['revision_id'],plan['plan_id'],True,mode='native_managed')
    deadline=time.monotonic()+10;work=None
    while not work and time.monotonic()<deadline:
        work=sources.claim(owner,native_local=True,native_managed=True)['job']
        if not work:time.sleep(.05)
    assert work
    first=sources.reserve_managed(owner,work['session_id'],approved[0])
    native.acquisition.finish(owner,first['id'],100,'completed')
    with pytest.raises(ValueError,match='total exceeded'):
        sources.reserve_managed(owner,work['session_id'],approved[1])
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==1
    sources.fail(owner,work['session_id'],'unavailable')


def test_managed_next_reservation_is_limited_by_remaining_grant(provider):
    from bridge.photokit_render_sources import CompositionConfirm,ManagedSourceApproval
    native,composition,service,app,paths,sources,owner=provider
    policy=native.acquisition.status()
    native.acquisition.configure(Update(**{**policy['policy'],'max_source_bytes':16*1024**2},
        expected_epoch=policy['epoch'],confirmed=True,provenance='fixture capacity'))
    plan=native.production.render_plan(composition['revision_id'])
    approved=[ManagedSourceApproval(asset_id=a,revision='r1') for a in paths]
    sources.claim(owner,native_local=True,native_managed=True)
    approval=CompositionConfirm(plan_id=plan['plan_id'],confirmed=True,mode='native_managed',
        managed_confirmed=True,managed_sources=approved,managed_max_source_bytes=16*1024**2,
        managed_total_bytes=24*1024**2)
    sources.issue(plan,True,'native_managed',approval)
    job=service.submit(composition['revision_id'],plan['plan_id'],True,mode='native_managed')
    deadline=time.monotonic()+10;work=None
    while not work and time.monotonic()<deadline:
        work=sources.claim(owner,native_local=True,native_managed=True)['job']
        if not work:time.sleep(.05)
    assert work
    first=sources.reserve_managed(owner,work['session_id'],approved[0])
    native.acquisition.finish(owner,first['id'],10*1024**2,'completed')
    second=sources.reserve_managed(owner,work['session_id'],approved[1])
    assert second['max_source_bytes']==14*1024**2
    sources.fail(owner,work['session_id'],'unavailable')
    native.acquisition.finish(owner,second['id'],0,'cancelled')


def test_large_flat_composition_routes_to_bridge_staging(provider):
    import subprocess
    from bridge.production import Composition
    from bridge.photokit_render_sources import CompositionConfirm,ManagedSourceApproval
    native,composition,service,app,paths,sources,owner=provider
    selections=[s['selection_id'] for s in composition['content']['timeline']]
    saved=native.production.compose(Composition(name='Long flat review',
        selection_ids=selections*7,output=composition['content']['output']))
    plan=native.production.render_plan(saved['revision_id'])
    assert len(plan['plan']['segments'])==14
    with native.r.db() as db:
        with pytest.raises(ValueError,match='Native composition exceeds'):
            sources._native_report(db,plan)
    sources.claim(owner,jit_source_transfer=True)
    approval=CompositionConfirm(plan_id=plan['plan_id'],confirmed=True,mode='source_transfer',
        managed_confirmed=True,managed_sources=[ManagedSourceApproval(asset_id=a,revision='r1') for a in paths],
        managed_max_source_bytes=8*1024**2,managed_total_bytes=16*1024**2)
    sources.issue(plan,True,'source_transfer',approval)
    job=service.submit(saved['revision_id'],plan['plan_id'],True)
    seen=[]
    for _ in paths:
        deadline=time.monotonic()+30;work=None
        while not work and time.monotonic()<deadline:
            work=sources.claim(owner,jit_source_transfer=True)['job']
            if not work:time.sleep(.05)
        assert work
        seen.append(work['asset_id'])
        raw=paths[work['asset_id']].read_bytes()
        sources.chunk(owner,work['session_id'],Chunk(offset=0,data=base64.b64encode(raw).decode()))
        sources.complete(owner,work['session_id'],Complete(bytes=len(raw),
            sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True))
    assert set(seen)==set(paths)
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        result=service.status(job['job_id'])
        if result['state'] in ('completed','failed','cancelled'):break
        time.sleep(.1)
    assert result['state']=='completed',result.get('error',result)
    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(service.output(job['job_id'],'video')),
        '-f','null','-'],check=True,capture_output=True)
    assert not sources.sessions and not list(sources.root.iterdir())


def test_four_source_jit_http_render(provider,tmp_path,monkeypatch):
    import subprocess
    import json,struct,math
    from bridge.native_agents import Discovery
    from bridge.multitrack_render import build_track_render_plan
    from bridge.photokit_render_sources import TrackConfirm,ManagedSourceApproval
    from test_multitrack_render import draft
    native,_,service,app,paths,sources,owner=provider
    d=draft(paths)
    for color in ('green','yellow'):
        path=tmp_path/(color+'.mp4')
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',
            f'color=c={color}:s=320x180:r=30:d=2','-c:v','libx264','-threads','1',
            '-pix_fmt','yuv420p',str(path)],check=True)
        asset=native.discover(owner,Discovery(assets=[dict(local_identifier=color,
            revision='r1',filename=path.name,duration=2,width=320,height=180)]))['assets'][0]['asset_id']
        paths[asset]=path
    before={asset:file_digest(path) for asset,path in paths.items()}
    d.update(draft_id='d'*64,revision_id='e'*64)
    d['content']['profile']='personal_story'
    d['content']['duration_us']=4000000
    tracks=d['content']['tracks']
    for i,asset in enumerate(list(paths)[2:]):
        tracks['picture'].append(dict(asset_id=asset,revision='r1',start_us=0,end_us=1000000,
            timeline_start_us=2000000+i*1000000,duration_us=1000000,evidence_id='picture'+str(i)))
    tracks['dialogue'].append(dict(tracks['dialogue'][0],timeline_start_us=2000000))
    with native.r.db() as db:
        db.execute('INSERT INTO editorial_track_drafts VALUES(?,?,?,?)',
                   (d['draft_id'],'fixture',d['revision_id'],time.time()))
    monkeypatch.setattr(native.production,'get_track_draft',lambda *args:d)
    monkeypatch.setattr(native.production,'_read_track_revision',lambda *args:d)
    output=dict(container='mp4',width=320,height=180,fit='contain')
    plan=build_track_render_plan(d,output)
    approved=[ManagedSourceApproval(asset_id=a,revision='r1') for a in paths]
    approval=TrackConfirm(plan_id=plan['plan_id'],revision=d['revision_id'],confirmed=True,mode='source_transfer',
        managed_confirmed=True,managed_sources=approved,managed_max_source_bytes=8*1024**2,
        managed_total_bytes=32*1024**2)
    sources.claim(owner,jit_source_transfer=True)
    sources.issue(plan,True,'source_transfer',approval)
    job=service.submit_tracks(d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
    monkeypatch.setattr(native,'authenticate',lambda req:owner if req.headers.get('x-test')=='agent'
                        else (_ for _ in ()).throw(HTTPException(401)))
    seen=[]
    with TestClient(app) as client:
        headers={'x-test':'agent'}
        for _ in range(4):
            deadline=time.monotonic()+15
            work=None
            while not work and time.monotonic()<deadline:
                work=sources.claim(owner,jit_source_transfer=True)['job']
                if not work:time.sleep(.05)
            assert work
            seen.append(work['asset_id'])
            key=work['session_id'];route='/api/media/agent/render-sources/'+key
            reservation=sources.reserve_managed(owner,key,ManagedSourceApproval(
                asset_id=work['asset_id'],revision=work['revision']))
            raw=paths[work['asset_id']].read_bytes()
            receipt='/api/media/agent/acquisition/'+reservation['id']+'/receipt'
            assert client.post(receipt,headers=headers,json={'actual_bytes':len(raw),'state':'active'}).status_code==200
            response=client.patch(route+'/chunk',headers={**headers,'Upload-Offset':'0',
                'Content-Type':'application/octet-stream'},content=raw)
            assert response.status_code==200,response.text
            body=dict(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True)
            assert client.post(route+'/complete',headers=headers,json=body).json()['state']=='ready'
            assert client.post(route+'/complete',headers=headers,json=body).json()['state']=='ready'
    result=wait(service,job['job_id'])
    assert result['state']=='completed',result
    assert set(seen)==set(paths) and len(seen)==4
    rendered=service.output(job['job_id'],'video')
    streams=probe(rendered)['streams']
    assert {s['codec_type'] for s in streams}=={'video','audio'}
    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(rendered),'-f','null','-'],
                   check=True,capture_output=True)
    def pixel(path,seconds):
        return subprocess.check_output(['ffmpeg','-v','error','-ss',str(seconds),'-i',str(path),
            '-frames:v','1','-vf','scale=1:1','-f','rawvideo','-pix_fmt','rgb24','-'])
    for stamp,asset in zip((.25,.75,2.25,3.25),paths):
        expected=pixel(paths[asset],.25)
        actual=pixel(rendered,stamp)
        assert len(actual)==len(expected)==3
        assert max(abs(a-b) for a,b in zip(actual,expected))<25,(stamp,actual,expected)
    for stamp in (.25,.75,2.25,3.25):
        pcm=subprocess.check_output(['ffmpeg','-v','error','-ss',str(stamp),'-t','0.15','-i',str(rendered),
            '-vn','-ac','1','-ar','48000','-f','s16le','-'])
        samples=struct.unpack('<'+'h'*(len(pcm)//2),pcm)
        assert samples and math.sqrt(sum(x*x for x in samples)/len(samples))>1000
    manifest=json.loads(service.output(job['job_id'],'metadata').read_text())
    assert manifest['lineage']['source_content_sha256']==before
    assert manifest['publishing_allowed'] is False
    assert before=={a:file_digest(p) for a,p in paths.items()}
    assert not sources.sessions and not list(sources.root.iterdir())
    service.release_temporary(job['job_id'])
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM acquisition_leases WHERE state IN ('active','retained')").fetchone()[0]==0


def scaled_track_scope(provider,monkeypatch,source_count,tmp_path):
    import subprocess
    from bridge.native_agents import Discovery
    from bridge.multitrack_render import build_track_render_plan
    from bridge.photokit_render_sources import TrackConfirm,ManagedSourceApproval
    from test_multitrack_render import draft
    native,_,service,app,paths,sources,owner=provider
    d=draft(paths)
    # Nonperiodic audio provides an unambiguous fidelity correlation peak.
    original=tmp_path/'scale-source.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','color=c=red:s=320x180:r=30:d=2',
        '-f','lavfi','-i','anoisesrc=color=pink:sample_rate=48000:duration=2:seed=42',
        '-c:v','libx264','-threads','1','-pix_fmt','yuv420p','-c:a','aac','-shortest',str(original)],check=True)
    assets=[]
    for i in range(source_count):
        asset=native.discover(owner,Discovery(assets=[dict(local_identifier='scale'+str(i),
            revision='r1',filename='scale'+str(i)+'.mp4',duration=2,width=320,height=180)]))['assets'][0]['asset_id']
        paths[asset]=original
        assets.append(asset)
    rows=[dict(asset_id=asset,revision='r1',start_us=0,end_us=600000,
        timeline_start_us=i*600000,duration_us=600000,evidence_id='scene'+str(i))
        for i,asset in enumerate(assets)]
    d.update(draft_id='d'*64,revision_id='e'*64)
    d['content'].update(profile='personal_story',duration_us=len(rows)*600000,
        tracks=dict(picture=rows,dialogue=[dict(r) for r in rows],broll=[]))
    with native.r.db() as db:
        db.execute('INSERT INTO editorial_track_drafts VALUES(?,?,?,?)',
                   (d['draft_id'],'fixture',d['revision_id'],time.time()))
    monkeypatch.setattr(native.production,'get_track_draft',lambda *args:d)
    monkeypatch.setattr(native.production,'_read_track_revision',lambda *args:d)
    monkeypatch.setattr(native,'authenticate',lambda req:owner if req.headers.get('x-test')=='agent'
                        else (_ for _ in ()).throw(HTTPException(401)))
    output=dict(container='mp4',width=320,height=180,fit='contain')
    plan=build_track_render_plan(d,output)
    raw=original.read_bytes()
    # Only one full reservation plus the preceding actual bytes are authorized.
    total=8*1024**2+(len(assets)-1)*len(raw)
    approval=TrackConfirm(plan_id=plan['plan_id'],revision=d['revision_id'],confirmed=True,
        mode='source_transfer',managed_confirmed=True,
        managed_sources=[ManagedSourceApproval(asset_id=a,revision='r1') for a in assets],
        managed_max_source_bytes=8*1024**2,managed_total_bytes=total)
    return d,plan,approval,output,assets,original,raw


@pytest.fixture
def scale_resources(provider,request):
    """Sample the actual process tree and private files, not estimated sizes."""
    import json
    import os
    from pathlib import Path
    import subprocess
    import threading
    native,_,service,_,_,sources,_=provider
    stop=threading.Event()
    peak=dict(stage_bytes=0,source_bytes=0,render_bytes=0,rss_bytes=0,media_processes=0,
              decoder_input_contexts=0,samples=0)
    def size(path):
        total=0
        for p in path.rglob('*'):
            try:
                if p.is_file() and not p.is_symlink():total+=p.stat().st_size
            except FileNotFoundError:pass
        return total
    def sample():
        while not stop.is_set():
            try:
                rows=subprocess.check_output(['ps','-axo','pid=,ppid=,rss=,comm='],text=True,timeout=3)
                procs={}
                for line in rows.splitlines():
                    pid,ppid,rss,command=line.strip().split(None,3)
                    procs[int(pid)]=(int(ppid),int(rss),Path(command).name)
                children={os.getpid()}
                while True:
                    more={pid for pid,(parent,_,_) in procs.items() if parent in children}
                    if more<=children:break
                    children.update(more)
                rss=sum(procs[p][1]*1024 for p in children if p in procs)
                media=sum(procs[p][2] in ('ffmpeg','ffprobe') for p in children if p in procs)
                # Observe active FFmpeg input contexts as a conservative decoder
                # proxy; ffprobe contributes one even for metadata-only probes.
                contexts=0
                if media:
                    commands=subprocess.check_output(['ps','-axo','pid=,args='],text=True,timeout=3)
                    for line in commands.splitlines():
                        pid,command=line.strip().split(None,1);pid=int(pid)
                        if pid not in children or pid not in procs:continue
                        executable=procs[pid][2]
                        if executable=='ffmpeg':contexts+=max(1,command.count(' -i '))
                        elif executable=='ffprobe':contexts+=1
                stage=sum(size(p) for p in service.root.glob('.stage-*') if p.is_dir())
                source=size(sources.root);render=size(service.root)
                for k,v in [('stage_bytes',stage),('source_bytes',source),('render_bytes',render),
                            ('rss_bytes',rss),('media_processes',media),
                            ('decoder_input_contexts',contexts)]:peak[k]=max(peak[k],v)
                peak['samples']+=1
            except (OSError,ValueError,subprocess.SubprocessError):pass
            stop.wait(.1)
    thread=threading.Thread(target=sample,daemon=True);thread.start()
    yield peak
    stop.set();thread.join(timeout=5)
    print('SCALE_RESOURCE_PEAK '+json.dumps(dict(source_count=request.node.callspec.params['source_count'],**peak)))
    assert peak['samples'] and peak['stage_bytes']>0 and peak['stage_bytes']<=96*1024**2
    assert peak['media_processes']<=2
    assert 0<peak['decoder_input_contexts']<=2


@pytest.mark.parametrize('source_count',[8,16,32,64])
def test_large_jit_render_sequential_http_and_cumulative_budget(provider,monkeypatch,source_count,tmp_path,scale_resources):
    """A diagnostic's four sources do not bound a saved editorial timeline."""
    import json
    import subprocess
    native,_,service,app,paths,sources,owner=provider
    d,plan,approval,output,assets,original,raw=scaled_track_scope(provider,monkeypatch,source_count,tmp_path)
    before=file_digest(original)
    sources.claim(owner,jit_source_transfer=True)
    if source_count>12:
        with pytest.raises(ValueError,match='sequential staging authorization'):
            sources.issue(plan,True,'source_transfer')
        with native.r.db() as db:
            with pytest.raises(ValueError,match='Native track render exceeds'):
                sources._native_report(db,plan)
    sources.issue(plan,True,'source_transfer',approval)
    job=service.submit_tracks(d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
    seen=[]
    with TestClient(app) as client:
        headers={'x-test':'agent'}
        for index,_ in enumerate(assets):
            deadline=time.monotonic()+30;work=None
            while not work and time.monotonic()<deadline:
                work=sources.claim(owner,jit_source_transfer=True)['job']
                if not work:time.sleep(.05)
            assert work
            seen.append(work['asset_id'])
            route='/api/media/agent/render-sources/'+work['session_id']
            # The 64-source case uses four local originals; the remaining
            # acquisitions stay within the persistent 60/hour policy.
            if source_count!=64 or index>=4:
                managed=client.post(route+'/managed',headers=headers,
                    json=dict(asset_id=work['asset_id'],revision=work['revision']))
                assert managed.status_code==200,managed.text
                reservation=managed.json()
                with native.r.db() as db:
                    assert db.execute("SELECT count(*) FROM acquisition_leases WHERE state='active'").fetchone()[0]==1
                receipt='/api/media/agent/acquisition/'+reservation['id']+'/receipt'
                assert client.post(receipt,headers=headers,json=dict(actual_bytes=len(raw),state='active')).status_code==200
            response=client.patch(route+'/chunk',headers={**headers,'Upload-Offset':'0',
                'Content-Type':'application/octet-stream'},content=raw)
            assert response.status_code==200,response.text
            response=client.post(route+'/complete',headers=headers,json=dict(bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True))
            assert response.status_code==200,response.text
    deadline=time.monotonic()+240
    while time.monotonic()<deadline:
        result=service.status(job['job_id'])
        if result['state'] in ('completed','failed','cancelled'):break
        time.sleep(.1)
    assert result['state']=='completed',result
    assert seen==assets
    video=service.output(job['job_id'],'video')
    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(video),'-f','null','-'],
                   check=True,capture_output=True)
    manifest=json.loads(service.output(job['job_id'],'metadata').read_text())
    assert set(manifest['lineage']['source_content_sha256'])==set(assets)
    assert result['multitrack_fidelity']['status']=='sampled_match'
    assert len(result['multitrack_fidelity']['segments'])==2*source_count
    assert file_digest(original)==before
    assert not sources.sessions and not list(sources.root.iterdir())
    service.release_temporary(job['job_id'])
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM acquisition_leases WHERE state IN ('active','retained')").fetchone()[0]==0


@pytest.mark.parametrize('source_count',[8,16,32,64])
@pytest.mark.parametrize('failure',['cancel','revoke','policy'])
def test_scaled_jit_interrupt_releases_staged_sources(provider,monkeypatch,source_count,failure,tmp_path):
    from bridge.photokit_render_sources import ManagedSourceApproval
    native,_,service,app,paths,sources,owner=provider
    d,plan,approval,output,assets,original,raw=scaled_track_scope(provider,monkeypatch,source_count,tmp_path)
    sources.claim(owner,jit_source_transfer=True)
    grant=sources.issue(plan,True,'source_transfer',approval)
    job=service.submit_tracks(d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
    def next_work():
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            work=sources.claim(owner,jit_source_transfer=True)['job']
            if work:return work
            time.sleep(.05)
        pytest.fail('Render source not claimed')
    first=next_work()
    lease=sources.reserve_managed(owner,first['session_id'],ManagedSourceApproval(
        asset_id=first['asset_id'],revision=first['revision']))
    deliver(native,sources,owner,{**first,'acquisition':lease},original)
    second=next_work()
    lease=sources.reserve_managed(owner,second['session_id'],ManagedSourceApproval(
        asset_id=second['asset_id'],revision=second['revision']))
    native.acquisition.finish(owner,lease['id'],len(raw)//2,'active')
    part=raw[:len(raw)//2]
    sources.chunk(owner,second['session_id'],Chunk(offset=0,data=base64.b64encode(part).decode()))
    if failure=='cancel':service.cancel(job['job_id'])
    elif failure=='revoke':sources.revoke(grant['grant_id'])
    else:
        policy=native.acquisition.status()
        native.acquisition.configure(Update(**{**policy['policy'],'paused':True},
            expected_epoch=policy['epoch'],confirmed=True,provenance='fixture pause'))
    with pytest.raises(HTTPException):sources.active(owner,second['session_id'])
    native.acquisition.finish(owner,lease['id'],len(part),'cancelled')
    result=wait(service,job['job_id'])
    assert result['state'] in ('failed','cancelled'),result
    assert not sources.sessions and not list(sources.root.iterdir())
    assert not list(service.root.glob('.work-*'))
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM acquisition_leases WHERE state IN ('active','retained')").fetchone()[0]==0
    assert sources.claim(owner,jit_source_transfer=True)['job'] is None


@pytest.mark.parametrize('reason',['rolling_acquisition_quota','authorization_exhausted','grant_expired','acquisition_capacity'])
@pytest.mark.parametrize('outcome',['resume','cancel','tamper','interrupted'])
def test_checkpoint_restart_requires_fresh_grant_and_preserves_charges(provider,monkeypatch,tmp_path,reason,outcome):
    from bridge.photokit_render_sources import PhotoKitRenderSources,PhotoKitRenderExecutor,TrackConfirm
    native,_,service,app,paths,sources,owner=provider
    d,plan,approval,output,assets,original,raw=scaled_track_scope(provider,monkeypatch,3,tmp_path)
    reordered=reason=='grant_expired' and outcome=='interrupted'
    if reordered:
        from bridge.multitrack_render import build_track_render_plan
        for row,asset in zip(d['content']['tracks']['dialogue'],[assets[1],assets[0],assets[1]]):
            row['asset_id']=asset
        plan=build_track_render_plan(d,output)
        approval=approval.model_copy(update={'plan_id':plan['plan_id']})
    if reason=='rolling_acquisition_quota':
        policy=native.acquisition.status()
        native.acquisition.configure(Update(**{**policy['policy'],'max_per_hour':1},
            expected_epoch=policy['epoch'],confirmed=True,provenance='fixture rate'))
    elif reason=='authorization_exhausted':approval=approval.model_copy(update={'managed_total_bytes':8*1024**2})
    sources.claim(owner,jit_source_transfer=True)
    grant=sources.issue(plan,True,'source_transfer',approval)
    job=service.submit_tracks(d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
    def claim(broker):
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            work=broker.claim(owner,jit_source_transfer=True)['job']
            if work:return work
            time.sleep(.05)
        pytest.fail('Source not claimed')
    def transfer(broker,work):
        from bridge.photokit_render_sources import ManagedSourceApproval
        lease=broker.reserve_managed(owner,work['session_id'],ManagedSourceApproval(
            asset_id=work['asset_id'],revision=work['revision']))
        native.acquisition.finish(owner,lease['id'],len(raw),'active')
        broker.chunk(owner,work['session_id'],Chunk(offset=0,data=base64.b64encode(raw).decode()))
        broker.complete(owner,work['session_id'],Complete(bytes=len(raw),
            sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True))
    first=claim(sources);assert first['asset_id']==assets[0]
    transfer(sources,first)
    second=claim(sources);assert second['asset_id']==assets[1]
    from bridge.photokit_render_sources import ManagedSourceApproval
    interrupted_lease=None
    if reason=='grant_expired':
        interrupted_lease=sources.reserve_managed(owner,second['session_id'],
            ManagedSourceApproval(asset_id=assets[1],revision='r1'))
        part=raw[:128]
        native.acquisition.finish(owner,interrupted_lease['id'],len(part),'active')
        sources.chunk(owner,second['session_id'],Chunk(offset=0,data=base64.b64encode(part).decode()))
        with sources.lock:sources.grant['expires']=time.monotonic()-1
    else:
        if reason=='acquisition_capacity':
            with native.r.db() as db:
                now=time.time()
                db.execute("""INSERT INTO acquisition_leases
                    (id,owner,asset,revision,purpose,epoch,state,reserved,created,expires)
                    VALUES('fixture-busy','fixture','other','r1','native_render',1,'active',?,?,?)""",
                    (8*1024**2,now,now+180))
        with pytest.raises(HTTPException) as denied:
            sources.reserve_managed(owner,second['session_id'],ManagedSourceApproval(asset_id=assets[1],revision='r1'))
        assert denied.value.status_code=={'rolling_acquisition_quota':429,'authorization_exhausted':403,'acquisition_capacity':409}[reason]
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        state=service.status(job['job_id'])
        if state['state']=='waiting' and job['job_id'] not in service.cancellations:break
        if state['state'] in ('failed','cancelled'):break
        time.sleep(.05)
    assert state['state']=='waiting' and state['wait_reason']==reason,state.get('error',state)
    if reason=='acquisition_capacity':
        with native.r.db() as db:db.execute("DELETE FROM acquisition_leases WHERE id='fixture-busy'")
    expected_charge=len(raw)+(8*1024**2 if interrupted_lease else 0)
    checkpoint=service.checkpoint(job['job_id'])
    assert checkpoint['completed']==[[assets[0],'r1']]
    assert checkpoint['acquired_bytes']==len(raw)+(len(part) if interrupted_lease else 0)
    assert checkpoint['charged_bytes']==expected_charge
    assert checkpoint['remaining_authorized_bytes']==checkpoint['authorized_total_bytes']-expected_charge
    with native.r.db() as db:
        assert native.acquisition.render_charged(db,job['job_id'])==expected_charge
    service.shutdown()
    if outcome=='interrupted':
        # Model a process loss after writing the next interval but before its
        # checkpoint transaction. Recovery must retain only committed work.
        stage=service.root/('.stage-'+job['job_id'])
        if reordered:
            assert checkpoint['packed']
            (stage/'999.h264').write_bytes(b'uncommitted interval')
        else:
            (stage/'part.mp4').write_bytes(b'uncommitted interval')
            for name in ('video.h264','audio.aac'):
                with (stage/name).open('ab') as spool:spool.write(b'uncommitted output')
        service._save(state,state='rendering')
    # Reconstruct the existing services against the same database and stage.
    recovered=PhotoKitRenderSources(native,sources.root,service.root)
    restarted=PhotoKitRenderExecutor(native,service.root,recovered)
    native.production.rendering=restarted
    assert restarted.status(job['job_id'])['state']=='waiting'
    assert recovered.grant is None
    if outcome=='cancel':
        assert restarted.cancel(job['job_id'])['state']=='cancelled'
        if interrupted_lease:native.acquisition.finish(owner,interrupted_lease['id'],len(part),'cancelled')
        assert restarted.checkpoint(job['job_id']) is None
        assert not list(service.root.glob('.stage-*'))
        with native.r.db() as db:
            assert native.acquisition.render_charged(db,job['job_id'])==expected_charge
            assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
        restarted.shutdown()
        return
    recovered.claim(owner,jit_source_transfer=True)
    fresh=approval.model_copy(update={'managed_total_bytes':expected_charge+8*1024**2+2*len(raw)})
    if interrupted_lease:
        pending=recovered.issue(plan,True,'source_transfer',fresh)
        with pytest.raises(ValueError,match='cleanup receipt'):
            restarted.resume(job['job_id'],plan['plan_id'],pending['grant_id'],True)
        recovered.revoke(pending['grant_id'])
        # Terminal reporting releases residency without removing the charge.
        native.acquisition.finish(owner,interrupted_lease['id'],len(part),'cancelled')
    revoked=recovered.issue(plan,True,'source_transfer',fresh)
    recovered.revoke(revoked['grant_id'])
    with pytest.raises(PermissionError):
        restarted.resume(job['job_id'],plan['plan_id'],revoked['grant_id'],True)
    expired=recovered.issue(plan,True,'source_transfer',fresh)
    recovered.grant['expires']=time.monotonic()-1
    with pytest.raises(PermissionError):
        restarted.resume(job['job_id'],plan['plan_id'],expired['grant_id'],True)
    new_grant=recovered.issue(plan,True,'source_transfer',fresh)
    with pytest.raises(PermissionError):
        restarted.resume(job['job_id'],plan['plan_id'],grant['grant_id'],True)
    if reason=='rolling_acquisition_quota':
        with pytest.raises(ValueError,match='retry time'):
            restarted.resume(job['job_id'],plan['plan_id'],new_grant['grant_id'],True)
        # Simulate the rolling window passing without deleting charge evidence.
        with native.r.db() as db:
            db.execute("UPDATE acquisition_leases SET created=? WHERE id IN (SELECT acquisition FROM render_managed_charges WHERE job=?)",
                       (time.time()-3601,job['job_id']))
        current=restarted.status(job['job_id']);restarted._save(current,retry_at=time.time()-1)
    # begin() consumes the grant on a rejected resume, so issue another.
    if recovered.grant is None:new_grant=recovered.issue(plan,True,'source_transfer',fresh)
    if outcome=='tamper':
        stage=service.root/('.stage-'+job['job_id'])
        path=stage/'video.h264'
        with path.open('r+b') as stream:stream.write(b'changed fixture')
    with TestClient(app) as client:
        body=dict(plan_id=plan['plan_id'],grant_id=new_grant['grant_id'],confirmed=True)
        assert client.post('/api/media/renders/'+job['job_id']+'/resume',json=body).status_code==401
        response=client.post('/api/media/renders/'+job['job_id']+'/resume',headers={'x-test':'owner'},json=body)
        assert response.status_code==200,response.text
        resumed=response.json()
    assert resumed['job_id']==job['job_id']
    if outcome=='tamper':
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            state=restarted.status(job['job_id'])
            if state['state'] in ('failed','cancelled','completed'):break
            time.sleep(.05)
        assert state['state']=='failed' and 'Encoded checkpoint content changed' in state['error']
        assert not recovered.sessions and not list(service.root.glob('.stage-*'))
        with native.r.db() as db:
            assert native.acquisition.render_charged(db,job['job_id'])==expected_charge
            assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
        restarted.shutdown()
        return
    for asset in assets[1:]:
        work=claim(recovered);assert work['asset_id']==asset
        if reason=='rolling_acquisition_quota':
            with native.r.db() as db:
                db.execute("UPDATE acquisition_leases SET created=? WHERE id IN (SELECT acquisition FROM render_managed_charges WHERE job=?)",
                           (time.time()-3601,job['job_id']))
        transfer(recovered,work)
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        state=restarted.status(job['job_id'])
        if state['state'] in ('completed','failed','cancelled','waiting'):break
        time.sleep(.1)
    assert state['state']=='completed',state.get('error',state)
    assert state['multitrack_fidelity']['status']=='sampled_match'
    restarted.release_temporary(job['job_id'])
    with native.r.db() as db:
        assert native.acquisition.render_charged(db,job['job_id'])==expected_charge+2*len(raw)
        assert db.execute('SELECT count(*) FROM render_checkpoints').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0
    assert not list(service.root.glob('.stage-*'))
    restarted.shutdown()


def test_grant_expiry_during_output_validation_keeps_stage(provider,monkeypatch,tmp_path):
    import bridge.render_executor as module
    from bridge.photokit_render_sources import ManagedSourceApproval
    native,_,service,_,_,sources,owner=provider
    d,plan,approval,output,assets,_,raw=scaled_track_scope(provider,monkeypatch,2,tmp_path)
    sources.claim(owner,jit_source_transfer=True)
    sources.issue(plan,True,'source_transfer',approval)
    original=module.validate_decode
    injected=[]
    def expire_at_validation(path,check,**kwargs):
        if not injected:
            injected.append(True)
            with sources.lock:sources.grant['expires']=time.monotonic()-1
        return original(path,check,**kwargs)
    monkeypatch.setattr(module,'validate_decode',expire_at_validation)
    job=service.submit_tracks(d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
    for asset in assets:
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            work=sources.claim(owner,jit_source_transfer=True)['job']
            if work:break
            time.sleep(.05)
        else:pytest.fail('Source not claimed')
        assert work['asset_id']==asset
        lease=sources.reserve_managed(owner,work['session_id'],ManagedSourceApproval(asset_id=asset,revision='r1'))
        native.acquisition.finish(owner,lease['id'],len(raw),'active')
        sources.chunk(owner,work['session_id'],Chunk(offset=0,data=base64.b64encode(raw).decode()))
        sources.complete(owner,work['session_id'],Complete(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True))
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        state=service.status(job['job_id'])
        if state['state']=='waiting' and job['job_id'] not in service.cancellations:break
        if state['state'] in ('failed','cancelled','completed'):break
        time.sleep(.1)
    assert state['state']=='waiting' and state['wait_reason']=='grant_expired',state
    assert len(service.checkpoint(job['job_id'])['completed'])==2
    assert list(service.root.glob('.stage-*'))
    fresh=approval.model_copy(update={'managed_total_bytes':8*1024**2+2*len(raw)})
    grant=sources.issue(plan,True,'source_transfer',fresh)
    service.resume(job['job_id'],plan['plan_id'],grant['grant_id'],True)
    result=wait(service,job['job_id'])
    assert result['state']=='completed',result.get('error',result)
    service.release_temporary(job['job_id'])
    with native.r.db() as db:
        assert native.acquisition.render_charged(db,job['job_id'])==2*len(raw)
        assert db.execute('SELECT count(*) FROM render_source_buffers').fetchone()[0]==0


def test_reordered_repeated_dialogue_packed(provider,monkeypatch,tmp_path):
    import subprocess
    from bridge.multitrack_render import build_track_render_plan
    from bridge.photokit_render_sources import ManagedSourceApproval
    native,_,service,_,_,sources,owner=provider
    d,_,approval,output,assets,original,_=scaled_track_scope(provider,monkeypatch,3,tmp_path)
    # Exercise changing pictures and nonperiodic dialogue rather than a
    # constant-color source. All media here is generated locally.
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=s=320x180:r=30:d=2',
        '-f','lavfi','-i','anoisesrc=color=pink:r=48000:d=2:seed=42',
        '-c:v','libx264','-threads','1','-pix_fmt','yuv420p','-c:a','aac','-shortest',str(original)],check=True)
    raw=original.read_bytes();original_sha=hashlib.sha256(raw).hexdigest()
    legacy=tmp_path/'legacy-picture.mkv'
    subprocess.run(['ffmpeg','-v','error','-y','-i',str(original),'-t','0.6','-an',
        '-c:v','libx264','-preset','ultrafast','-crf','0','-threads','2','-pix_fmt','yuv420p',str(legacy)],check=True)
    dialogue=d['content']['tracks']['dialogue']
    for row,asset in zip(dialogue,[assets[1],assets[0],assets[1]]):row['asset_id']=asset
    cursor=0
    for row,length in zip(dialogue,(533337,666661,600002)):
        row.update(timeline_start_us=cursor,duration_us=length,end_us=row['start_us']+length)
        cursor+=length
    for row,start in ((dialogue[0],200000),(dialogue[2],900000)):
        row.update(start_us=start,end_us=start+row['duration_us'])
    plan=build_track_render_plan(d,output)
    approval=approval.model_copy(update={'plan_id':plan['plan_id'],
        'managed_total_bytes':8*1024**2+(len(assets)-1)*len(raw)})
    sources.claim(owner,jit_source_transfer=True);sources.issue(plan,True,'source_transfer',approval)
    job=service.submit_tracks(d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
    seen=[]
    for asset in assets:
        deadline=time.monotonic()+20;work=None
        while not work and time.monotonic()<deadline:
            work=sources.claim(owner,jit_source_transfer=True)['job']
            if not work:time.sleep(.05)
        assert work and work['asset_id']==asset
        if seen:
            stage=service.root/('.stage-'+job['job_id'])
            assert list(stage.glob('*.h264')) and list(stage.glob('*.wv'))
            assert not list(stage.glob('*.mkv')) and not list(stage.glob('*.wav'))
            assert service.checkpoint(job['job_id'])['packed']
            assert (stage/'0.h264').stat().st_size<legacy.stat().st_size
            if len(seen)==1:
                print('REORDERED_STAGE_SAMPLE',dict(encoded_picture_bytes=(stage/'0.h264').stat().st_size,
                    lossless_picture_bytes=legacy.stat().st_size,
                    lossless_audio_bytes=next(stage.glob('*.wv')).stat().st_size))
        seen.append(asset)
        lease=sources.reserve_managed(owner,work['session_id'],ManagedSourceApproval(asset_id=asset,revision='r1'))
        native.acquisition.finish(owner,lease['id'],len(raw),'active')
        sources.chunk(owner,work['session_id'],Chunk(offset=0,data=base64.b64encode(raw).decode()))
        sources.complete(owner,work['session_id'],Complete(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True))
    result=wait(service,job['job_id'])
    assert result['state']=='completed',result.get('error',result)
    assert result['multitrack_fidelity']['status']=='sampled_match'
    from array import array
    import math
    def samples(path):
        data=subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-map','0:a:0',
            '-ac','2','-ar','48000','-f','f32le','pipe:1'])
        out=array('f');out.frombytes(data);return out
    reference=samples(original);rendered=samples(service.output(job['job_id'],'video'))
    for row in dialogue:
        start=round(row['start_us']*48000/1000000)
        at=round(row['timeline_start_us']*48000/1000000)
        def correlation(lag):
            a=[reference[2*(start+k)] for k in range(64,576)]
            b=[rendered[2*(at+k+lag)] for k in range(64,576)]
            return sum(x*y for x,y in zip(a,b))/math.sqrt(sum(x*x for x in a)*sum(y*y for y in b))
        assert max(correlation(lag) for lag in range(-4,5))>.70
    assert hashlib.sha256(original.read_bytes()).hexdigest()==original_sha
    service.release_temporary(job['job_id'])
    with native.r.db() as db:
        assert native.acquisition.render_charged(db,job['job_id'])==len(seen)*len(raw)


@pytest.mark.parametrize('source_count',[8,16,32,64,128,256])
def test_incremental_variable_source_scale(provider,monkeypatch,tmp_path,source_count):
    """Exercise the real encoder and mux with local synthetic media only."""
    from contextlib import contextmanager
    import json,os,subprocess,threading
    from pathlib import Path
    from bridge.render_executor import RenderExecutor
    from bridge.multitrack_render import build_track_render_plan
    from test_multitrack_render import draft
    native,_,service,_,paths,_,_=provider
    fixtures=[]
    for j,(w,h,duration) in enumerate(((160,90,1.5),(240,136,2),(320,180,2.5))):
        path=tmp_path/('variable-'+str(j)+'.mp4')
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',f'testsrc2=s={w}x{h}:r=30:d={duration}',
            '-f','lavfi','-i',f'anoisesrc=color=pink:sample_rate=48000:duration={duration}:seed={42+j}',
            '-c:v','libx264','-threads','1','-pix_fmt','yuv420p','-c:a','aac','-shortest',str(path)],check=True)
        fixtures.append(path)
    original_hashes=[file_digest(p) for p in fixtures]
    d=draft(paths);rows=[];sources={};cursor=0
    durations=(300000,333333,466667,566667)
    for i in range(source_count):
        asset=f'{i+1:064x}';sources[asset]=fixtures[i%len(fixtures)]
        length=durations[i%len(durations)];start=100000+(i%3)*100000
        rows.append(dict(asset_id=asset,revision='r1',start_us=start,end_us=start+length,
            timeline_start_us=cursor,duration_us=length,evidence_id='scene'+str(i)))
        cursor+=length
    d.update(draft_id='d'*64,revision_id='e'*64)
    d['content'].update(profile='personal_story',duration_us=cursor,
        tracks=dict(picture=rows,dialogue=[dict(r) for r in rows],broll=[]))
    monkeypatch.setattr(native.production,'get_track_draft',lambda *args:d)
    monkeypatch.setattr(native.production,'_read_track_revision',lambda *args:d)
    @contextmanager
    def local(scope,check):
        check()
        yield sources[scope['asset_id']]
    # This test injects an explicitly local fixture resolver. Managed HTTP
    # authorization and restart are covered by the adjacent protocol tests.
    monkeypatch.setattr(service,'resolve_scoped',local)
    monkeypatch.setattr(service,'authorize',lambda *args:True)
    monkeypatch.setattr(service,'checkpoint_budget',lambda key:{})
    output=dict(container='mp4',width=160,height=90,fit='contain')
    plan=build_track_render_plan(d,output)
    peak=dict(scratch_bytes=0,assembly_bytes=0,output_bytes=0,source_bytes=0,rss_bytes=0,decoder_contexts=0)
    stop=threading.Event()
    processes=[];process_lock=threading.Lock();popen=subprocess.Popen
    def observed_popen(args,*a,**kw):
        process=popen(args,*a,**kw)
        if isinstance(args,(list,tuple)) and Path(str(args[0])).name in ('ffmpeg','ffprobe'):
            command=list(map(str,args));name=Path(command[0]).name
            if name=='ffprobe':contexts=int('-count_frames' in command)
            elif '-c' in command and command[command.index('-c')+1]=='copy':contexts=0
            elif '-c:v' in command and command[command.index('-c:v')+1]=='copy':contexts=0
            elif '-map' in command:contexts=command.count('-map')
            elif '-an' in command or '-vn' in command:contexts=1
            elif '-f' in command and 'null' in command:contexts=2
            else:contexts=1
            with process_lock:processes.append((process,contexts))
        return process
    monkeypatch.setattr(subprocess,'Popen',observed_popen)
    def sample():
        while not stop.is_set():
            try:
                root=service.root
                scratch=assembly=output_bytes=0
                for p in root.rglob('*'):
                    if p.is_symlink() or not p.is_file():continue
                    size=p.stat().st_size
                    if p.name in ('video.h264','audio.aac'):assembly+=size
                    elif p.name in ('part.mp4','part.pcm','part.aac','clean.aac','encoder.log',
                                    'carry-0.pcm','carry-1.pcm'):scratch+=size
                    elif p.name=='video.mp4':output_bytes+=size
                listing=subprocess.check_output(['ps','-axo','pid=,ppid=,rss=,comm='],text=True)
                procs={}
                for line in listing.splitlines():
                    pid,ppid,rss,cmd=line.strip().split(None,3)
                    procs[int(pid)]=(int(ppid),int(rss)*1024,Path(cmd).name)
                children={os.getpid()}
                while True:
                    more={p for p,(parent,_,_) in procs.items() if parent in children}
                    if more<=children:break
                    children.update(more)
                rss=sum(procs[p][1] for p in children if p in procs)
                with process_lock:
                    processes[:]=[(p,n) for p,n in processes if p.poll() is None]
                    media=sum(n for _,n in processes)
                for k,v in [('scratch_bytes',scratch),('assembly_bytes',assembly),('output_bytes',output_bytes),
                            ('source_bytes',sum(p.stat().st_size for p in fixtures)),('rss_bytes',rss),
                            ('decoder_contexts',media)]:peak[k]=max(peak[k],v)
            except (OSError,ValueError,subprocess.SubprocessError):pass
            stop.wait(.05)
    thread=threading.Thread(target=sample,daemon=True);thread.start()
    try:
        job=RenderExecutor.submit_tracks(service,d['draft_id'],d['revision_id'],plan['plan_id'],True,output)
        deadline=time.monotonic()+3600
        while time.monotonic()<deadline:
            result=service.status(job['job_id'])
            if result['state'] in ('completed','failed','cancelled'):break
            time.sleep(.2)
        assert result['state']=='completed',result.get('error',result)
        assert result['multitrack_fidelity']['status']=='sampled_match'
        video=service.output(job['job_id'],'video')
        subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(video),'-f','null','-'],check=True)
        if source_count==8:
            from array import array
            import math
            def pcm(path):
                data=subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-map','0:a:0',
                    '-ac','2','-ar','48000','-f','f32le','pipe:1'])
                samples=array('f');samples.frombytes(data);return samples
            actual=pcm(video);reference=[pcm(p) for p in fixtures];position=0
            for i,row in enumerate(rows):
                # Check the first audio frame after each cut against the
                # corresponding source, including non AAC aligned boundaries.
                start=round(row['start_us']*48000/1000000)
                boundary=(position*48000+500000)//1000000
                ref=reference[i%len(fixtures)]
                def correlation(lag):
                    a=[ref[2*(start+k)] for k in range(64,576)]
                    b=[actual[2*(boundary+k+lag)] for k in range(64,576)]
                    return sum(x*y for x,y in zip(a,b))/math.sqrt(sum(x*x for x in a)*sum(y*y for y in b))
                assert max(correlation(lag) for lag in range(-4,5))>.70
                position+=row['duration_us']
        assert [file_digest(p) for p in fixtures]==original_hashes
        service.release_temporary(job['job_id'])
    finally:stop.set();thread.join(timeout=5)
    print('INCREMENTAL_PEAK '+json.dumps(dict(sources=source_count,**peak)))
    assert peak['scratch_bytes']<2*1024**2 and peak['assembly_bytes']>0
    assert peak['decoder_contexts']<=2


def test_managed_native_two_sequential_leases_and_output(provider,tmp_path):
    import json,subprocess
    from bridge.render_executor import encoding_command
    from bridge.photokit_render_sources import ManagedSourceApproval
    native,composition,service,app,paths,sources,owner=provider
    rev=composition['revision_id'];plan=native.production.render_plan(rev)
    identities={(s['source']['asset_id'],s['source']['revision']) for s in plan['plan']['segments']}
    approved=[dict(asset_id=a,revision=r) for a,r in sorted(identities)]
    body=dict(plan_id=plan['plan_id'],confirmed=True,mode='native_managed',
              managed_sources=approved,managed_confirmed=True,
              managed_max_source_bytes=8*1024**2,managed_total_bytes=16*1024**2)
    inputs=[paths[s['source']['asset_id']] for s in plan['plan']['segments']]
    output=tmp_path/'managed-fixture.mp4'
    subprocess.run(encoding_command(plan['plan'],inputs,[probe(p) for p in inputs])+['-y',str(output)],check=True,capture_output=True)
    with TestClient(app) as client:
        headers={'x-test':'owner'}
        sources.claim(owner,native_local=True,native_managed=True)
        endpoint=f'/api/media/compositions/{rev}'
        grant=client.post(endpoint+'/render-grant',headers=headers,json=body)
        assert grant.status_code==200,grant.text
        response=client.post(endpoint+'/renders',headers=headers,json=dict(plan_id=plan['plan_id'],confirmed=True,mode='native_managed'))
        assert response.status_code==200,response.text
        key=response.json()['job_id'];deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            work=sources.claim(owner,native_local=True,native_managed=True)['job']
            if work:break
            time.sleep(.05)
        assert work['mode']=='native_managed'
        session=work['session_id'];leases=[]
        for item in approved:
            identity=ManagedSourceApproval(**item)
            lease=sources.reserve_managed(owner,session,identity)
            leases.append(lease['id'])
            assert native.acquisition.active(owner,lease['id'])
            with pytest.raises((ValueError,PermissionError)):
                sources.reserve_managed(owner,session,identity)
            native.acquisition.finish(owner,lease['id'],100,'retained')
        # Original copies are released after independent fidelity, before
        # output transport. Positive terminal receipts preserve exact authority.
        for lease in leases:native.acquisition.finish(owner,lease,100,'completed')
        assert sources.authorize(plan['plan_id'],sources.grant['request_id'])
        raw=output.read_bytes()
        for offset in range(0,len(raw),CHUNK):
            part=raw[offset:offset+CHUNK]
            sources.chunk(owner,session,Chunk(offset=offset,data=base64.b64encode(part).decode()))
        evidence=fidelity_fixture(work['playback']['manifest'])
        receipt=Complete(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),native_copy_removed=True,
                         source_hashes={a:file_digest(p) for a,p in paths.items()},fidelity=evidence)
        assert sources.complete(owner,session,receipt)['state']=='ready'
        result=wait(service,key)
        assert result['state']=='completed',result
        video=service.output(key,'video')
        with video.open('r+b') as file:
            original=file.read(1);file.seek(0);file.write(bytes([original[0]^255]))
        try:
            assert client.get(f'/api/media/renders/{key}/files/video',headers=headers).status_code==409
        finally:
            with video.open('r+b') as file:file.write(original)
        assert client.get(f'/api/media/renders/{key}/files/video',headers=headers).status_code==200
        for lease in leases:native.acquisition.finish(owner,lease,100,'completed')
        with native.r.db() as db:
            assert db.execute("SELECT count(*) FROM acquisition_leases WHERE purpose='native_render' AND state='retained'").fetchone()[0]==0
        service.release_temporary(key)


@pytest.mark.parametrize('failure',['budget','revoke','cancel','partial'])
def test_managed_native_fails_closed_and_releases(provider,failure,monkeypatch):
    from bridge.photokit_render_sources import ManagedSourceApproval
    native,composition,service,app,paths,sources,owner=provider
    rev=composition['revision_id'];plan=native.production.render_plan(rev)
    pairs=sorted({(s['source']['asset_id'],s['source']['revision']) for s in plan['plan']['segments']})
    approved=[dict(asset_id=a,revision=r) for a,r in pairs]
    from bridge.photokit_render_sources import CompositionConfirm
    body=CompositionConfirm(plan_id=plan['plan_id'],confirmed=True,mode='native_managed',
        managed_sources=approved,managed_confirmed=True,managed_max_source_bytes=8*1024**2,
        managed_total_bytes=16*1024**2)
    sources.claim(owner,native_local=True,native_managed=True)
    grant=sources.issue(plan,True,'native_managed',body)
    job=service.submit(rev,plan['plan_id'],True,mode='native_managed')
    deadline=time.monotonic()+10
    while time.monotonic()<deadline:
        work=sources.claim(owner,native_local=True,native_managed=True)['job']
        if work:break
        time.sleep(.05)
    assert work
    session=work['session_id'];identity=ManagedSourceApproval(**approved[0])
    if failure=='budget':
        with native.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            busy=native.acquisition.reserve(db,owner,*pairs[1],'fixture')
        assert busy
        with pytest.raises(ValueError,match='admission'):
            sources.reserve_managed(owner,session,identity)
        native.acquisition.finish(owner,busy['id'],0,'unused')
        sources.fail(owner,session,'unavailable')
    elif failure=='partial':
        lease=sources.reserve_managed(owner,session,identity)
        native.acquisition.finish(owner,lease['id'],100,'retained')
        with native.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            busy=native.acquisition.reserve(db,owner,*pairs[0],'fixture')
        assert busy is None  # retained source still belongs to this render
        monkeypatch.setattr(native.acquisition,'has_capacity',lambda *args,**kwargs:False)
        with pytest.raises(ValueError,match='admission'):
            sources.reserve_managed(owner,session,ManagedSourceApproval(**approved[1]))
        sources.fail(owner,session,'unavailable')
        native.acquisition.finish(owner,lease['id'],100,'failed')
    else:
        lease=sources.reserve_managed(owner,session,identity)
        native.acquisition.finish(owner,lease['id'],100,'retained')
        if failure=='revoke':sources.revoke(grant['grant_id'])
        else:service.cancel(job['job_id'])
        with pytest.raises(HTTPException):sources.active(owner,session)
        native.acquisition.finish(owner,lease['id'],100,'cancelled')
    result=wait(service,job['job_id'])
    assert result['state'] in ('failed','cancelled'),result
    with native.r.db() as db:
        assert db.execute("SELECT count(*) FROM acquisition_leases WHERE purpose='native_render' AND state IN ('active','retained')").fetchone()[0]==0


@pytest.mark.parametrize('fault',[
    'success','short','partial_exception','sync','close','rollback','size_mismatch'
])
def test_transactional_source_write_faults(tmp_path,monkeypatch,fault):
    import os
    from types import SimpleNamespace
    from bridge.photokit_render_sources import PhotoKitRenderSources
    prefix=b'previous committed bytes'
    raw=b'new chunk payload'
    path=tmp_path/'source.mov'
    path.write_bytes(prefix+(b'external' if fault=='size_mismatch' else b''))
    lease=SimpleNamespace(path=path,received=len(prefix),checksum=hashlib.sha256(prefix),
        native_output=False,jit=True,maximum=1024,state='claimed',failure_reason='unavailable')
    original_checksum=lease.checksum
    write,fsync,close,truncate=os.write,os.fsync,os.close,os.ftruncate
    calls={'sync':0,'close':0,'truncate':0}
    def injected_write(fd,data):
        if fault in ('short','partial_exception','rollback'):
            count=write(fd,data[:3])
            if fault=='partial_exception':raise OSError('injected partial write')
            return count
        return write(fd,data)
    def injected_sync(fd):
        calls['sync']+=1
        if fault=='sync' and calls['sync']==1:raise OSError('injected sync failure')
        return fsync(fd)
    def injected_close(fd):
        calls['close']+=1
        close(fd)
        if fault=='close' and calls['close']==1:raise OSError('injected close failure')
    def injected_truncate(fd,size):
        calls['truncate']+=1
        if fault=='rollback':raise OSError('injected rollback failure')
        return truncate(fd,size)
    with monkeypatch.context() as m:
        m.setattr(os,'write',injected_write)
        m.setattr(os,'fsync',injected_sync)
        m.setattr(os,'close',injected_close)
        m.setattr(os,'ftruncate',injected_truncate)
        if fault=='success':
            assert PhotoKitRenderSources._write_chunk(None,lease,raw)=={'offset':len(prefix+raw)}
        else:
            with pytest.raises(HTTPException) as exc:
                PhotoKitRenderSources._write_chunk(None,lease,raw)
            assert exc.value.status_code==409
    if fault=='success':
        assert lease.state=='claimed'
        assert lease.received==len(prefix+raw)
        assert lease.checksum.hexdigest()==hashlib.sha256(prefix+raw).hexdigest()
        assert path.read_bytes()==prefix+raw
        assert calls['truncate']==0
    else:
        assert lease.state=='failed'
        assert lease.received==len(prefix)
        assert lease.checksum is original_checksum
        assert lease.checksum.hexdigest()==hashlib.sha256(prefix).hexdigest()
        if fault=='rollback':
            assert lease.failure_reason=='Private render buffer rollback failed'
            assert path.read_bytes()==prefix+raw[:3]
        elif fault=='size_mismatch':
            assert path.read_bytes()==prefix+b'external'
            assert calls['truncate']==0
        else:
            assert path.read_bytes()==prefix
            assert calls['truncate']==1
        if fault=='close':
            assert calls['close']==2

@pytest.mark.parametrize('phase,field',[
    ('queue','queue_deadline'),('acquisition','acquisition_deadline'),
    ('transfer','transfer_deadline'),('transfer','idle_deadline'),
    ('execution','execution_deadline')
])
def test_phase_clock_boundary(tmp_path,phase,field):
    from bridge.photokit_render_sources import Lease
    lease=Lease('',{},'owner','',{},tmp_path/'source.mov',lambda:None,500,1,
                authorization_deadline=400,deadline_phase=phase)
    setattr(lease,field,100)
    assert lease.deadline_failure(99.999) is None
    assert lease.deadline_failure(100)==field.removesuffix('_deadline')
    assert lease.deadline_failure(400)=='authorization'

@pytest.mark.parametrize('fault',['success','write','late','authorization','resource'])
def test_progress_clock_faults(tmp_path,monkeypatch,fault):
    import os
    from bridge import photokit_render_sources as mod
    path=tmp_path/'source.mov'
    path.write_bytes(b'')
    grant_limit=130 if fault=='authorization' else 400
    resource_limit=130 if fault=='resource' else 500
    lease=mod.Lease('',{},'owner','',{},path,lambda:None,resource_limit,1,
                    state='claimed',jit=True,maximum=1024,
                    authorization_deadline=grant_limit,deadline_phase='acquisition',
                    acquisition_deadline=200)
    service=object.__new__(mod.PhotoKitRenderSources)
    import threading
    service.lock = threading.RLock()
    clock=[100.]
    monkeypatch.setattr(mod.time,'monotonic',lambda:clock[0])
    assert service._transfer_chunk(lease,b'a')=={'offset':1}
    assert lease.transfer_deadline==280
    assert lease.idle_deadline==min(145,grant_limit,resource_limit)
    clock[0]=120
    if fault=='write':
        def fail(fd,data):raise OSError('injected')
        monkeypatch.setattr(os,'write',fail)
    elif fault=='late':
        sync=os.fsync
        def late(fd):
            sync(fd)
            clock[0]=145
        monkeypatch.setattr(os,'fsync',late)
    if fault in ('write','late'):
        with pytest.raises(HTTPException) as exc:
            service._transfer_chunk(lease,b'b')
        assert exc.value.status_code==(409 if fault=='write' else 410)
        assert lease.state=='failed'
        assert lease.idle_deadline==145
        assert lease.received==(1 if fault=='write' else 2)
    else:
        assert service._transfer_chunk(lease,b'b')=={'offset':2}
        assert lease.idle_deadline==(165 if fault=='success' else 130)
        assert lease.transfer_deadline==280
        assert lease.deadline_failure(lease.idle_deadline) == (
            'idle' if fault=='success' else 'authorization' if fault=='authorization' else 'lease')


@pytest.mark.parametrize("fault", ["corrupt", "rename"])
def test_source_promotion_fault_preserves_reservation(
        provider, monkeypatch, fault):
    import os
    from pathlib import Path
    from bridge.photokit_render_sources import Lease

    native,composition,service,app,paths,sources,owner=provider
    plan=native.production.render_plan(composition['revision_id'])
    identity=plan['plan']['segments'][0]['source']
    key='c'*48
    raw=b'generated synthetic source content'

    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        acquisition=native.acquisition.reserve(
            db,owner,identity['asset_id'],
            identity['revision'],'render_source')
        assert acquisition
        db.execute(
            'INSERT INTO render_source_buffers VALUES(?,?,?,?,?)',
            (key,str(sources.root),len(raw),
             owner,acquisition['id']))

    native.acquisition.finish(
        owner,acquisition['id'],len(raw),'active')

    directory=sources.root/key
    directory.mkdir(mode=0o700)
    partial=directory/'source.mov.partial'
    verified=directory/'source.mov'

    partial.write_bytes(raw)

    lease=Lease(
        key,{},owner,'fixture',acquisition,partial,
        lambda:None,time.monotonic()+30,2,
        state='claimed',received=len(raw))

    lease.checksum.update(raw)
    sources.sessions[key]=lease
    register_fixture_outcome(native,lease)

    receipt=Complete(
        bytes=len(raw),
        sha256=lease.checksum.hexdigest(),
        native_copy_removed=True)

    try:
        if fault=='corrupt':
            partial.write_bytes(b'x'*len(raw))

            with pytest.raises(HTTPException) as error:
                sources.complete(owner,key,receipt)

            assert error.value.status_code==409
            assert lease.state=='failed'

        else:
            original_replace=os.replace

            def reject_promotion(src,dst,*args,**kwargs):
                if Path(src)==partial and Path(dst)==verified:
                    raise OSError('fixture promotion failure')
                return original_replace(src,dst,*args,**kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(os,'replace',reject_promotion)

                with pytest.raises(OSError):
                    sources.complete(owner,key,receipt)

            assert lease.state=='claimed'

        assert partial.exists()
        assert not verified.exists()

        with native.r.db() as db:
            assert db.execute(
                'SELECT state FROM acquisition_leases WHERE id=?',
                (acquisition['id'],)).fetchone()[0]=='active'

            assert db.execute(
                'SELECT reserved FROM render_source_buffers WHERE id=?',
                (key,)).fetchone()[0]==len(raw)

        if fault=='rename':
            assert sources.complete(owner,key,receipt)=={
                'state':'ready','bytes':len(raw)}
            assert verified.read_bytes()==raw
            assert not partial.exists()

    finally:
        sources._release(
            key,owner,acquisition['id'],0,
            'completed' if lease.state=='ready' else 'failed')
        sources.sessions.pop(key,None)


def test_partial_source_startup_cleanup(provider):
    from bridge.photokit_render_sources import PhotoKitRenderSources

    native,composition,service,app,paths,sources,owner=provider
    directory=sources.root/('d'*48)
    directory.mkdir(mode=0o700)

    (directory/'source.mov.partial').write_bytes(
        b'interrupted synthetic source')

    PhotoKitRenderSources(native,sources.root,service.root)

    assert not directory.exists()


def test_source_promotion_post_rename_transaction_failure(
        provider, monkeypatch):
    from contextlib import contextmanager
    from bridge.photokit_render_sources import Lease

    native,composition,service,app,paths,sources,owner=provider
    plan=native.production.render_plan(composition['revision_id'])
    identity=plan['plan']['segments'][0]['source']
    key='e'*48
    raw=b'synthetic transaction rollback fixture'

    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        acquisition=native.acquisition.reserve(
            db,owner,identity['asset_id'],
            identity['revision'],'render_source')
        assert acquisition
        db.execute(
            'INSERT INTO render_source_buffers VALUES(?,?,?,?,?)',
            (key,str(sources.root),len(raw),
             owner,acquisition['id']))

    native.acquisition.finish(
        owner,acquisition['id'],len(raw),'active')

    directory=sources.root/key
    directory.mkdir(mode=0o700)
    partial=directory/'source.mov.partial'
    verified=directory/'source.mov'
    partial.write_bytes(raw)

    lease=Lease(
        key,{},owner,'fixture',acquisition,partial,
        lambda:None,time.monotonic()+30,2,
        state='claimed',received=len(raw))

    lease.checksum.update(raw)
    sources.sessions[key]=lease
    register_fixture_outcome(native,lease)

    receipt=Complete(
        bytes=len(raw),
        sha256=lease.checksum.hexdigest(),
        native_copy_removed=True)

    original_db=native.r.db
    observed=[]

    @contextmanager
    def failing_db(*args,**kwargs):
        with original_db(*args,**kwargs) as db:
            yield db
            if verified.exists():
                observed.append(True)
                raise RuntimeError(
                    'fixture post-promotion transaction failure')

    try:
        with monkeypatch.context() as patch:
            patch.setattr(native.r,'db',failing_db)

            with pytest.raises(
                RuntimeError,
                match='fixture post-promotion transaction failure'
            ):
                sources.complete(owner,key,receipt)

        assert observed==[True]
        assert partial.read_bytes()==raw
        assert not verified.exists()
        assert lease.path==partial
        assert lease.state=='claimed'

        with native.r.db() as db:
            assert db.execute(
                'SELECT state FROM acquisition_leases WHERE id=?',
                (acquisition['id'],)).fetchone()[0]=='active'

            assert db.execute(
                'SELECT reserved FROM render_source_buffers WHERE id=?',
                (key,)).fetchone()[0]==len(raw)

        assert sources.complete(owner,key,receipt)=={
            'state':'ready','bytes':len(raw)}

        assert verified.read_bytes()==raw
        assert not partial.exists()
        assert lease.path==verified

    finally:
        sources._release(
            key,owner,acquisition['id'],0,
            'completed' if lease.state=='ready' else 'failed')
        sources.sessions.pop(key,None)


@pytest.mark.parametrize(
    "state", ["queued", "claimed", "ready", "failed"])
def test_source_revision_exclusive_ownership(provider, state):
    from bridge.photokit_render_sources import Lease

    native,composition,service,app,paths,sources,owner=provider

    identity=('a'*64,'r1')
    key='f'*48

    lease=Lease(
        key,
        {'asset_id':identity[0],'revision':identity[1]},
        owner,
        'fixture',
        {},
        sources.root/key/'source.mov.partial',
        lambda:None,
        time.monotonic()+30,
        2,
        state=state
    )

    with sources.lock:
        sources._assert_source_available(identity)
        sources.sessions[key]=lease

        try:
            with pytest.raises(
                ValueError,
                match='already has an active buffer owner'
            ):
                sources._assert_source_available(identity)

            # Independent identities remain eligible.
            sources._assert_source_available(('b'*64,'r1'))
            sources._assert_source_available((identity[0],'r2'))

            # Native output sessions do not own source buffers.
            lease.native_output=True
            sources._assert_source_available(identity)
            lease.native_output=False

        finally:
            sources.sessions.pop(key,None)

        # Ownership is available again following removal.
        sources._assert_source_available(identity)


@pytest.mark.parametrize(
    "scenario", ["registry", "duplicate", "revocation"])
def test_source_concurrent_transfer_synchronization(
        provider, monkeypatch, scenario):
    import os
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from bridge.photokit_render_sources import Lease

    native,composition,service,app,paths,sources,owner=provider

    key='f'*48
    directory=sources.root/key
    directory.mkdir(mode=0o700)

    partial=directory/'source.mov.partial'
    partial.touch(mode=0o600)

    entered=threading.Event()
    release=threading.Event()
    revoked=threading.Event()

    def check():
        if revoked.is_set():
            raise PermissionError('Fixture authorization revoked')

    lease=Lease(
        key,
        {'asset_id':'a'*64,'revision':'r1'},
        owner,
        'fixture',
        {},
        partial,
        check,
        time.monotonic()+30,
        2,
        state='claimed',
        maximum=1024,
        jit=True,
        deadline_phase='acquisition',
        acquisition_deadline=time.monotonic()+30
    )

    with sources.lock:
        sources.sessions[key]=lease

    original_fsync=os.fsync

    def blocked_fsync(fd):
        entered.set()
        if not release.wait(5):
            raise TimeoutError('Fixture synchronization timeout')
        return original_fsync(fd)

    def registry_probe():
        with sources.lock:
            return sources.sessions.get(key) is lease

    def revoke_authority():
        with sources.lock:
            revoked.set()

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os,'fsync',blocked_fsync)

            with ThreadPoolExecutor(max_workers=3) as pool:
                first=pool.submit(
                    sources.binary_chunk,owner,key,0,b'abc')

                try:
                    assert entered.wait(5)

                    if scenario=='registry':
                        probe=pool.submit(registry_probe)
                        assert probe.result(timeout=2) is True

                    elif scenario=='duplicate':
                        second=pool.submit(
                            sources.binary_chunk,
                            owner,key,0,b'xyz')

                    elif scenario=='revocation':
                        revocation=pool.submit(revoke_authority)
                        revocation.result(timeout=2)

                finally:
                    release.set()

                if scenario=='revocation':
                    with pytest.raises(HTTPException) as error:
                        first.result(timeout=5)

                    assert error.value.status_code==410
                    assert lease.state=='failed'

                else:
                    assert first.result(timeout=5)=={
                        'offset':3}

                    if scenario=='duplicate':
                        with pytest.raises(HTTPException) as error:
                            second.result(timeout=5)

                        assert error.value.status_code==409

                assert partial.read_bytes()==b'abc'
                assert lease.received==3

    finally:
        release.set()

        with lease.io_lock, sources.lock:
            sources.sessions.pop(key,None)
            sources._remove_source_directory(directory)


def test_source_cleanup_waits_for_durable_write(
        provider, monkeypatch):
    import os
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from bridge.photokit_render_sources import Lease

    native,composition,service,app,paths,sources,owner=provider

    key='f'*48
    directory=sources.root/key
    directory.mkdir(mode=0o700)

    partial=directory/'source.mov.partial'
    partial.touch(mode=0o600)

    entered=threading.Event()
    release=threading.Event()
    cleanup_started=threading.Event()
    cleanup_entered=threading.Event()

    lease=Lease(
        key,
        {'asset_id':'a'*64,'revision':'r1'},
        owner,
        'fixture',
        {},
        partial,
        lambda:None,
        time.monotonic()+30,
        2,
        state='claimed',
        maximum=1024,
        jit=True,
        deadline_phase='acquisition',
        acquisition_deadline=time.monotonic()+30
    )

    with native.r.db() as db:
        db.execute(
            'INSERT INTO render_source_buffers VALUES(?,?,?,?,?)',
            (key,str(sources.root),1024,owner,None))

    with sources.lock:
        sources.sessions[key]=lease

    original_fsync=os.fsync
    original_release=sources._release

    def blocked_fsync(fd):
        entered.set()
        if not release.wait(5):
            raise TimeoutError('Fixture synchronization timeout')
        return original_fsync(fd)

    def observed_release(*args,**kwargs):
        cleanup_entered.set()
        return original_release(*args,**kwargs)

    def cleanup():
        cleanup_started.set()
        sources._cleanup_source_lease(lease)

    def registry_probe():
        with sources.lock:
            return sources.sessions.get(key) is lease

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os,'fsync',blocked_fsync)
            patch.setattr(sources,'_release',observed_release)

            with ThreadPoolExecutor(max_workers=3) as pool:
                transfer=pool.submit(
                    sources.binary_chunk,owner,key,0,b'abc')

                try:
                    assert entered.wait(5)

                    cleaning=pool.submit(cleanup)
                    assert cleanup_started.wait(2)

                    # Cleanup must not monopolize the registry
                    # while waiting for the active writer.
                    probe=pool.submit(registry_probe)
                    assert probe.result(timeout=2) is True

                    assert not cleanup_entered.is_set()
                    assert partial.exists()
                    assert not cleaning.done()

                    with native.r.db() as db:
                        assert db.execute(
                            'SELECT reserved FROM render_source_buffers WHERE id=?',
                            (key,)).fetchone()[0]==1024

                finally:
                    release.set()

                assert transfer.result(timeout=5)=={'offset':3}
                cleaning.result(timeout=5)

                assert cleanup_entered.is_set()
                assert not directory.exists()
                assert key not in sources.sessions

                with native.r.db() as db:
                    assert db.execute(
                        'SELECT count(*) FROM render_source_buffers WHERE id=?',
                        (key,)).fetchone()[0]==0

                with pytest.raises(HTTPException) as error:
                    sources.binary_chunk(owner,key,3,b'def')

                assert error.value.status_code==404

    finally:
        release.set()
        sources._cleanup_source_lease(lease)


@pytest.mark.parametrize(
    "authority", ["active", "revoked", "expired"])
def test_terminal_failure_reporting_preserves_authority(
        provider, authority):
    from fastapi import HTTPException
    from bridge.photokit_render_sources import Lease

    native, composition, service, app, paths, sources, owner = provider

    key = "a" * 48
    directory = sources.root / key
    directory.mkdir(mode=0o700)
    partial = directory / "source.mov.partial"
    partial.write_bytes(b"")

    def check():
        if authority == "revoked":
            raise PermissionError("Fixture grant revoked")

    lease = Lease(
        key, {}, owner, "fixture", {}, partial,
        check,
        time.monotonic() + (-1 if authority == "expired" else 30),
        2,
        state="claimed",
        maximum=8 * 1024**2,
        jit=True,
    )

    sources.sessions[key] = lease
    register_fixture_outcome(native,lease)

    try:
        # Another owner cannot report terminal state.
        with pytest.raises(HTTPException) as error:
            sources.fail("other-owner", key, "forged_failure")

        assert error.value.status_code == 404
        assert lease.state == "claimed"

        # Failure reporting remains available after authority loss.
        assert sources.fail(
            owner, key, "http_410"
        ) == {"state": "failed"}

        assert lease.state == "failed"
        assert lease.failure_reason == "http_410"

        # Duplicate reporting cannot replace the original evidence.
        assert sources.fail(
            owner, key, "unavailable"
        ) == {"state": "failed"}

        assert lease.failure_reason == "http_410"

        # Terminal reporting must never restore execution authority.
        for operation in (sources.active, sources.offset):
            with pytest.raises(HTTPException) as error:
                operation(owner, key)

            assert error.value.status_code == 410

        with pytest.raises(HTTPException) as error:
            sources.binary_chunk(owner, key, 0, b"fixture")

        assert error.value.status_code == 410
        assert partial.stat().st_size == 0

    finally:
        sources._cleanup_source_lease(lease)

    assert key not in sources.sessions
    assert not directory.exists()


@pytest.mark.parametrize("state", ["queued", "ready"])
def test_terminal_failure_rejects_nonclaimed_session(
        provider, state):
    from fastapi import HTTPException
    from bridge.photokit_render_sources import Lease

    native, composition, service, app, paths, sources, owner = provider

    key = "b" * 48
    directory = sources.root / key
    directory.mkdir(mode=0o700)
    partial = directory / "source.mov.partial"
    partial.write_bytes(b"")

    lease = Lease(
        key, {}, owner, "fixture", {}, partial,
        lambda: None, time.monotonic() + 30, 2,
        state=state,
        maximum=8 * 1024**2,
        jit=True,
    )

    sources.sessions[key] = lease

    try:
        with pytest.raises(HTTPException) as error:
            sources.fail(owner, key, "unavailable")

        assert error.value.status_code == 409
        assert lease.state == state

    finally:
        sources._cleanup_source_lease(lease)


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("missing", "grant_missing"),
        ("revoked", "grant_state_changed"),
        ("identity", "grant_identity_changed"),
        ("expired", "grant_expired"),
        ("maintenance", "maintenance_active"),
        ("epoch", "acquisition_epoch_changed"),
    ],
)
def test_authority_rejection_diagnostics(
        provider, caplog, fault, reason):
    native, composition, service, app, paths, sources, owner = provider

    plan_id = "a" * 64
    request_id = "b" * 64

    with native.r.db() as db:
        epoch = native.acquisition.read(db)["epoch"]

    grant = {
        "state": "executing",
        "plan_id": plan_id,
        "request_id": request_id,
        "expires": time.monotonic() + 30,
        "epoch": epoch,
    }

    original_maintenance = native.maintenance
    original_grant = sources.grant

    try:
        sources.grant = grant

        if fault == "missing":
            sources.grant = None
        elif fault == "revoked":
            grant["state"] = "revoked"
        elif fault == "identity":
            grant["plan_id"] = "c" * 64
        elif fault == "expired":
            grant["expires"] = time.monotonic() - 1
        elif fault == "maintenance":
            native.maintenance = True
        elif fault == "epoch":
            grant["epoch"] = epoch + 1

        assert sources.authorize(plan_id, request_id) is False

        assert any(
            "render_authority_rejected" in record.getMessage()
            and f"reason={reason}" in record.getMessage()
            for record in caplog.records
        )

    finally:
        native.maintenance = original_maintenance
        sources.grant = original_grant


def test_source_promotion_cancellation_rolls_back(
        provider, monkeypatch):
    from contextlib import contextmanager
    from bridge.photokit_render_sources import Lease

    native,composition,service,app,paths,sources,owner=provider
    plan=native.production.render_plan(composition['revision_id'])
    identity=plan['plan']['segments'][0]['source']
    key='e'*48
    raw=b'synthetic transaction rollback fixture'

    with native.r.db() as db:
        db.execute('BEGIN IMMEDIATE')
        acquisition=native.acquisition.reserve(
            db,owner,identity['asset_id'],
            identity['revision'],'render_source')
        assert acquisition
        db.execute(
            'INSERT INTO render_source_buffers VALUES(?,?,?,?,?)',
            (key,str(sources.root),len(raw),
             owner,acquisition['id']))

    native.acquisition.finish(
        owner,acquisition['id'],len(raw),'active')

    directory=sources.root/key
    directory.mkdir(mode=0o700)
    partial=directory/'source.mov.partial'
    verified=directory/'source.mov'
    partial.write_bytes(raw)

    lease=Lease(
        key,{},owner,'fixture',acquisition,partial,
        lambda:None,time.monotonic()+30,2,
        state='claimed',received=len(raw))

    lease.checksum.update(raw)
    sources.sessions[key]=lease
    register_fixture_outcome(native,lease)

    receipt=Complete(
        bytes=len(raw),
        sha256=lease.checksum.hexdigest(),
        native_copy_removed=True)

    from bridge.render_executor import RenderCancelled

    original_check = lease.check
    observed = []

    def cancelled_check():
        observed.append(True)

        # The final checkpoint must reject cancellation after
        # transactional changes but before filesystem promotion.
        if len(observed) == 4:
            raise RenderCancelled()

    try:
        lease.check = cancelled_check

        with pytest.raises(RenderCancelled):
            sources.complete(owner,key,receipt)

        lease.check = original_check

        assert partial.read_bytes()==raw
        assert not verified.exists()
        assert lease.path==partial
        assert lease.state=='claimed'

        with native.r.db() as db:
            assert db.execute(
                'SELECT state FROM acquisition_leases WHERE id=?',
                (acquisition['id'],)).fetchone()[0]=='active'

            assert db.execute(
                'SELECT reserved FROM render_source_buffers WHERE id=?',
                (key,)).fetchone()[0]==len(raw)

        assert sources.complete(owner,key,receipt)=={
            'state':'ready','bytes':len(raw)}

        assert verified.read_bytes()==raw
        assert not partial.exists()
        assert lease.path==verified

    finally:
        sources._release(
            key,owner,acquisition['id'],0,
            'completed' if lease.state=='ready' else 'failed')
        sources.sessions.pop(key,None)


@pytest.mark.parametrize('checkpoint',['partial_transfer','transfer_finished'])
@pytest.mark.parametrize('order',['source_first','acquisition_first'])
def test_jit_second_source_failure_preserves_reason(
        provider, monkeypatch,order,checkpoint):
    from bridge.multitrack_render import build_track_render_plan
    from bridge.photokit_render_sources import (
        TrackConfirm, ManagedSourceApproval,
    )
    from test_multitrack_render import draft

    native,composition,service,app,paths,sources,owner=provider

    def authenticate(req):
        identity=req.headers.get('x-test-agent')
        if not identity:raise HTTPException(401)
        return identity
    monkeypatch.setattr(native,'authenticate',authenticate)
    headers={'x-test-agent':owner}

    d=draft(paths)
    d.update(draft_id='d'*64,revision_id='e'*64)
    d['content']['profile']='personal_story'

    monkeypatch.setattr(
        native.production,'get_track_draft',lambda *args:d)
    monkeypatch.setattr(
        native.production,'_read_track_revision',lambda *args:d)

    with native.r.db() as db:
        db.execute(
            'INSERT INTO editorial_track_drafts VALUES(?,?,?,?)',
            (d['draft_id'],'fixture',d['revision_id'],time.time()))

    output=dict(
        container='mp4',width=320,height=180,fit='contain')

    plan=build_track_render_plan(d,output)

    before={
        asset:file_digest(path)
        for asset,path in paths.items()
    }

    approval=TrackConfirm(
        plan_id=plan['plan_id'],
        revision=d['revision_id'],
        confirmed=True,
        mode='source_transfer',
        managed_confirmed=True,
        managed_sources=[
            ManagedSourceApproval(asset_id=a,revision='r1')
            for a in sorted(paths)
        ],
        managed_max_source_bytes=8*1024**2,
        managed_total_bytes=len(paths)*8*1024**2,
    )

    sources.claim(owner,jit_source_transfer=True)

    grant=sources.issue(
        plan,True,'source_transfer',approval)

    assert grant['jit_source_transfer']

    job=service.submit_tracks(
        d['draft_id'],d['revision_id'],
        plan['plan_id'],True,output)

    def claim_jit():
        deadline=time.monotonic()+10

        while time.monotonic()<deadline:
            work=sources.claim(
                owner,jit_source_transfer=True)['job']

            if work:
                return work

            time.sleep(.05)

        pytest.fail('JIT source was not claimed')

    def reserve(work):
        assert work['network_approved']

        identity=ManagedSourceApproval(
            asset_id=work['asset_id'],
            revision=work['revision'])

        return sources.reserve_managed(
            owner,work['session_id'],identity)

    # Complete the first original successfully.
    first=claim_jit()
    first_lease=reserve(first)
    raw=paths[first['asset_id']].read_bytes()

    native.acquisition.finish(
        owner,first_lease['id'],len(raw),'active')

    for offset in range(0,len(raw),JIT_CHUNK):
        sources.binary_chunk(
            owner,first['session_id'],offset,
            raw[offset:offset+JIT_CHUNK])

    receipt=Complete(
        bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        native_copy_removed=True)

    assert sources.complete(
        owner,first['session_id'],receipt)['state']=='ready'

    # The first original must be released before the second.
    second=claim_jit()

    # A lost completion response can be reconciled after physical cleanup.
    complete_route='/api/media/agent/render-sources/'+first['session_id']+'/complete'
    with TestClient(app) as client:
        assert client.post(complete_route,json=receipt.model_dump(),headers=headers).json()['state']=='ready'
        assert client.post(complete_route,json={**receipt.model_dump(),'sha256':'a'*64},headers=headers).status_code==409
        assert client.post(complete_route,json=receipt.model_dump(),headers={'x-test-agent':'other'}).status_code==404

    assert first['asset_id']!=second['asset_id']
    assert first['session_id'] not in sources.sessions
    assert not list(sources.root.glob('*/source.mov'))

    second_lease=reserve(second)
    raw=paths[second['asset_id']].read_bytes()

    native.acquisition.finish(
        owner,second_lease['id'],len(raw),'active')

    partial=raw if checkpoint=='transfer_finished' else raw[:min(4096,len(raw)//2)]
    assert partial

    key=second['session_id']

    sources.binary_chunk(owner,key,0,partial)

    assert sources.offset(owner,key)=={
        'offset':len(partial)}

    reason='http_410'
    route='/api/media/agent/render-sources/'+key

    with TestClient(app) as client:
        acquisition_route='/api/media/agent/acquisition/'+second_lease['id']+'/receipt'
        acquisition_body={'actual_bytes':len(raw),'state':'failed'}
        if order=='acquisition_first':
            assert client.post(acquisition_route,headers=headers,json=acquisition_body).status_code==200
            # The resolver can retire the session before the native report.
            wait(service,job['job_id'])
            assert key not in sources.sessions
            from bridge.photokit_render_sources import PhotoKitRenderSources
            recovered=PhotoKitRenderSources(native,sources.root,service.root)
            assert recovered._outcome(owner,key)[1]=='interrupted'
        assert client.post(
            route+'/fail',
            json={'reason':reason}
        ).status_code==401

        assert client.post(
            route+'/fail',
            headers={'x-test-agent':'other-agent'},
            json={'reason':reason}
        ).status_code==404

        response=client.post(
            route+'/fail',
            headers={'x-test-agent':owner},
            json={'reason':reason})

        assert response.status_code==200,response.text
        assert response.json()=={'state':'failed'}

        assert client.post(route+'/fail',headers=headers,json={'reason':reason}).json()=={'state':'failed'}
        assert client.post(acquisition_route,headers=headers,json=acquisition_body).status_code==200
        with native.r.db() as db:
            row=db.execute('SELECT state,failure FROM render_source_outcomes WHERE id=?',(key,)).fetchone()
            assert row[0]=='failed' and reason in row[1]

    result=wait(service,job['job_id'])

    assert result['state']=='failed',result
    if order=='source_first':assert reason in result['error'],result

    assert not result.get('artifact')
    assert not result.get('artifact_present',False)
    assert not result.get('media_written',False)

    # No source transfer can resume after terminal failure.
    with pytest.raises(HTTPException) as denied:
        sources.binary_chunk(owner,key,len(partial),b'x')

    assert denied.value.status_code in (404,410)

    assert not sources.sessions
    assert not list(sources.root.iterdir())
    assert not list(service.root.glob('.work-*'))

    with native.r.db() as db:
        assert db.execute(
            'SELECT count(*) FROM render_source_buffers'
        ).fetchone()[0]==0

        rows={
            row[0]:(row[1],row[2])
            for row in db.execute(
                'SELECT id,state,actual FROM acquisition_leases')
        }

        assert rows[first_lease['id']]==(
            'completed',
            paths[first['asset_id']].stat().st_size)

        assert rows[second_lease['id']]==(
            'failed',
            paths[second['asset_id']].stat().st_size)

        assert db.execute(
            "SELECT count(*) FROM acquisition_leases "
            "WHERE state IN ('active','retained')"
        ).fetchone()[0]==0

    assert before=={
        asset:file_digest(path)
        for asset,path in paths.items()
    }
