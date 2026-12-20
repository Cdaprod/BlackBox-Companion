"""Synchronized picture/dialogue acceptance on generated local media only."""
import copy
import json
import math
import struct
import subprocess
import pytest
from test_render_executor import studio, wait
from bridge.multitrack_render import build_track_render_plan
from bridge.render_executor import file_digest, RenderExecutor


def draft(paths):
    red,blue=list(paths)
    def scene(asset,start,end,timeline,evidence):
        return dict(asset_id=asset,revision='r1',start_us=start,end_us=end,timeline_start_us=timeline,duration_us=end-start,evidence_id=evidence)
    base=scene(red,0,2000000,0,'speech1')
    return dict(draft_id='draft1',revision_id='revision1',content=dict(kind='editorial_multitrack_draft',rate=1000000,duration_us=2000000,tracks=dict(picture=[base],dialogue=[dict(base,receipt_text='Synthetic spoken passage')],broll=[dict(scene(blue,0,1000000,500000,'visual1'),supports_evidence_id='speech1')])) )


def test_independent_dialogue_survives_broll_and_exact_picture_timing(studio,monkeypatch):
    native,_,executor,_,allowed,paths=studio
    d=draft(paths)
    monkeypatch.setattr(native.production,'get_track_draft',lambda key,revision:d)
    output=dict(container='mp4',width=320,height=180,fit='contain')
    plan=build_track_render_plan(d,output)
    assert [s['duration'] for s in plan['plan']['segments']]==[500000,1000000,500000]
    before={k:file_digest(p) for k,p in paths.items()}
    resolutions=[];original=executor.resolve
    def resolve(source):
        resolutions.append(source);return original(source)
    executor.resolve=resolve
    job=wait(executor,executor.submit_tracks('draft1','revision1',plan['plan_id'],True,output)['job_id'])
    assert job['state']=='completed',job
    assert job['request_id']==plan['request_id']
    rendered=executor.output(job['job_id'],'video')
    for timestamp,channel in ((.25,0),(.75,2),(1.75,0)):
        pixel=subprocess.check_output(['ffmpeg','-v','error','-ss',str(timestamp),'-i',str(rendered),'-frames:v','1','-vf','scale=1:1','-f','rawvideo','-pix_fmt','rgb24','-'])
        assert pixel[channel]>200 and sum(pixel)-pixel[channel]<60
    # The blue B-roll source is silent. The original 440Hz dialogue must remain.
    pcm=subprocess.check_output(['ffmpeg','-v','error','-ss','0.65','-t','0.5','-i',str(rendered),'-vn','-ac','1','-ar','48000','-f','s16le','-'])
    samples=struct.unpack('<'+'h'*(len(pcm)//2),pcm)
    assert math.sqrt(sum(x*x for x in samples)/len(samples))>1000
    crossings=sum((a>=0)!=(b>=0) for a,b in zip(samples,samples[1:]))
    frequency=crossings*48000/(2*len(samples))
    assert 420<frequency<460
    manifest=json.loads(executor.output(job['job_id'],'metadata').read_text())
    from bridge.destination_rights import source_lineage
    assert {s['asset_id'] for s in source_lineage(manifest['lineage'])}==set(paths)
    assert manifest['lineage']['audio_policy']=='independent_dialogue_only'
    assert manifest['lineage']['tracks']['broll'][0]['asset_id']==list(paths)[1]
    assert 'Synthetic spoken passage' in executor.output(job['job_id'],'captions').read_text()
    assert manifest['publishing_allowed'] is False
    assert executor.submit_tracks('draft1','revision1',plan['plan_id'],True,output)['job_id']==job['job_id']
    assert before=={k:file_digest(p) for k,p in paths.items()}
    assert len(resolutions)==2
    assert not list(executor.root.glob('.work-*'))


def test_multitrack_authority_stale_plan_and_restart_cleanup(studio,monkeypatch):
    native,_,executor,_,allowed,paths=studio
    d=draft(paths);monkeypatch.setattr(native.production,'get_track_draft',lambda *args:d)
    plan=build_track_render_plan(d)
    allowed['value']=False
    with pytest.raises(PermissionError):executor.submit_tracks('draft1','revision1',plan['plan_id'],True)
    assert not list(executor.root.iterdir())
    allowed['value']=True
    with pytest.raises(ValueError,match='confirmation'):executor.submit_tracks('draft1','revision1',plan['plan_id'],False)
    d['content']['tracks']['broll'][0]['timeline_start_us']=600000
    with pytest.raises(ValueError,match='changed'):executor.submit_tracks('draft1','revision1',plan['plan_id'],True)
    key='interrupted';work=executor.root/('.work-'+key);work.mkdir();(work/'partial').write_bytes(b'fixture')
    with native.r.db() as db:db.execute('INSERT INTO render_jobs VALUES(?,?,?,?)',(key,'revision1','rendering',json.dumps(dict(job_id=key,state='rendering'))))
    recovered=RenderExecutor(native.production,executor.root,executor.resolve,executor.authorize)
    assert recovered.status(key)['state']=='failed' and not work.exists()


def test_track_lowering_fails_closed_on_gaps_bounds_and_unsupported_overlay():
    d=draft({'red':None,'blue':None})
    for mutate in [lambda x:x['content']['tracks']['picture'][0].update(timeline_start_us=1),lambda x:x['content']['tracks']['broll'][0].update(supports_evidence_id='missing'),lambda x:x['content']['tracks']['broll'][0].update(timeline_start_us=1500000)]:
        bad=copy.deepcopy(d);mutate(bad)
        with pytest.raises(ValueError):build_track_render_plan(bad)
    with pytest.raises(ValueError):build_track_render_plan(d,dict(container='mp4',width=321,height=180,fit='contain'))


def test_multitrack_plan_keeps_long_timeline_and_all_intervals():
    d=draft({'red':None,'blue':None})
    rows=[dict(asset_id='asset'+str(i),revision='r1',start_us=0,end_us=10000000,
        timeline_start_us=i*10000000,duration_us=10000000,evidence_id='scene'+str(i))
        for i in range(65)]
    d['content'].update(duration_us=650000000,tracks=dict(picture=rows,dialogue=[],broll=[]))
    plan=build_track_render_plan(d)['plan']
    assert plan['duration']==650000000
    assert [s['source']['asset_id'] for s in plan['segments']]==[r['asset_id'] for r in rows]
    assert plan['audio']=='remove'
    d['content']['tracks']['picture'][1]['timeline_start_us']+=1
    with pytest.raises(ValueError,match='timing'):build_track_render_plan(d)


def test_overlay_crossing_picture_cut_preserves_source_offsets():
    d=draft({'red':None,'blue':None})
    picture=d['content']['tracks']['picture'][0]
    d['content']['tracks']['picture']=[dict(picture,end_us=1000000,duration_us=1000000),
        dict(picture,asset_id='green',start_us=500000,end_us=1500000,
             timeline_start_us=1000000,duration_us=1000000)]
    plan=build_track_render_plan(d)['plan']['segments']
    assert [(s['source']['asset_id'],s['timeline_start'],s['duration']) for s in plan]==[
        ('red',0,500000),('blue',500000,500000),('blue',1000000,500000),('green',1500000,500000)]
    assert plan[2]['source_interval']==dict(start=500000,end=1000000)
    assert plan[3]['source_interval']==dict(start=1000000,end=1500000)


def test_fidelity_samples_use_bounded_verified_stage(tmp_path):
    from bridge.render_executor import ScopedTrackFidelity
    plan={'output':{'width':320,'height':180},'segments':[],'dialogue_segments':[]}
    (tmp_path/'0.mkv').write_bytes(b'x'*10)
    with (tmp_path/'fidelity.bin').open('w+b') as spool:
        fidelity=ScopedTrackFidelity(plan,spool=spool,stage=tmp_path,budget=32)
        picture=fidelity._stash((b'picture',123),'picture')
        audio=fidelity._stash([.25,.5],'dialogue')
        assert fidelity._restore(picture,'picture')==(b'picture',123)
        assert fidelity._restore(audio,'dialogue')==(.25,.5)
        spool.seek(0,2)
        with pytest.raises(ValueError,match='capacity'):fidelity._stash((b'x'*8,0),'picture')
        spool.seek(0);spool.write(b'!')
        with pytest.raises(ValueError,match='changed'):fidelity._restore(picture,'picture')


def test_multitrack_cancellation_and_missing_dialogue_audio_fail_closed(studio,monkeypatch):
    native,_,executor,_,allowed,paths=studio
    d=draft(paths);monkeypatch.setattr(native.production,'get_track_draft',lambda *args:d)
    plan=build_track_render_plan(d)
    original=executor.resolve
    def cancel(source):
        for event in executor.cancellations.values():event.set()
        return original(source)
    executor.resolve=cancel
    job=wait(executor,executor.submit_tracks('draft1','revision1',plan['plan_id'],True)['job_id'])
    assert job['state']=='cancelled' and not job['media_written']
    executor.resolve=original
    # Source evidence may identify a visual-only file; measured audio is still required.
    d['content']['tracks']['dialogue'][0]['asset_id']=list(paths)[1]
    plan=build_track_render_plan(d)
    failed=wait(executor,executor.submit_tracks('draft1','revision1',plan['plan_id'],True)['job_id'])
    assert failed['state']=='failed' and 'audio stream' in failed['error']
    assert not list(executor.root.glob('.work-*'))


def test_authenticated_track_render_routes_preserve_execution_gate(studio,monkeypatch):
    from fastapi.testclient import TestClient
    native,_,executor,app,allowed,paths=studio
    d=draft(paths);d['draft_id']='a'*64;d['revision_id']='b'*64
    monkeypatch.setattr(native.production,'get_track_draft',lambda *args:d)
    endpoint='/api/media/editorial/track-drafts/'+d['draft_id']
    owner={'x-test':'owner'}
    with TestClient(app) as client:
        assert client.get(endpoint+'/render-plan',params={'revision':d['revision_id']}).status_code==401
        proposed=client.get(endpoint+'/render-plan',params={'revision':d['revision_id']},headers=owner)
        assert proposed.status_code==200,proposed.text
        plan=proposed.json();assert plan['execution_authorized'] is False
        body=dict(revision=d['revision_id'],plan_id=plan['plan_id'],confirmed=True)
        assert client.post(endpoint+'/renders',json=body).status_code==401
        allowed['value']=False
        assert client.post(endpoint+'/renders',json=body,headers=owner).status_code==403
        allowed['value']=True
        assert client.post(endpoint+'/renders',json=dict(body,confirmed=False),headers=owner).status_code==409
        assert client.post(endpoint+'/renders',json=dict(body,network_allowed=True),headers=owner).status_code==422
        native.production.rendering=None
        assert client.post(endpoint+'/renders',json=body,headers=owner).status_code==403
        native.production.rendering=executor
        created=client.post(endpoint+'/renders',json=body,headers=owner)
        assert created.status_code==200,created.text
        completed=wait(executor,created.json()['job_id'])
        assert completed['state']=='completed',completed
        assert client.get(completed['metadata_url'],headers=owner).json()['lineage']['draft_id']==d['draft_id']


def test_fragmented_and_staged_share_independent_dialogue_graph(studio):
    """The stream transport must preserve the same silent B-roll/dialogue edit."""
    import io
    import time
    from bridge.render_executor import encoding_command
    native,_,executor,_,_,paths=studio
    plan=build_track_render_plan(draft(paths),dict(container='mp4',width=320,height=180,fit='contain'))['plan']
    segments=plan['segments']+plan['dialogue_segments']
    inputs=[paths[s['source']['asset_id']] for s in segments]
    from bridge.render_executor import probe
    command=encoding_command(plan,inputs,[probe(p) for p in inputs])
    output=io.BytesIO()
    executor._render_fragmented(command,output.write,lambda:None,maximum_bytes=1024*1024,deadline=time.monotonic()+30)
    data=output.getvalue()
    subprocess.run(['ffmpeg','-v','error','-xerror','-i','pipe:0','-f','null','-'],input=data,capture_output=True,check=True)
    # Decode through stdin, so the assertion does not create an output artifact.
    pcm=subprocess.check_output(['ffmpeg','-v','error','-i','pipe:0','-ss','0.65','-t','0.5','-vn','-ac','1','-ar','48000','-f','s16le','-'],input=data)
    samples=struct.unpack('<'+'h'*(len(pcm)//2),pcm)
    assert math.sqrt(sum(x*x for x in samples)/len(samples))>1000
    crossings=sum((a>=0)!=(b>=0) for a,b in zip(samples,samples[1:]))
    assert 420<crossings*48000/(2*len(samples))<460
    assert not list(executor.root.iterdir())


def test_fractional_multitrack_cuts_preserve_source_offsets_and_dialogue(studio,tmp_path):
    import io
    import time
    from bridge.render_executor import encoding_command,probe
    native,_,executor,_,_,paths=studio
    red,blue=list(paths)
    # Distinct source-time colors: selecting the wrong offset gives yellow.
    pattern=tmp_path/'offset-pattern.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=yellow:s=320x180:r=30:d=1',
                    '-f','lavfi','-i','color=blue:s=320x180:r=30:d=1',
                    '-filter_complex','[0:v][1:v]concat=n=2:v=1:a=0[v]','-map','[v]',
                    '-c:v','libx264','-threads','1','-pix_fmt','yuv420p',str(pattern)],
                   check=True,capture_output=True)
    d=draft(paths)
    overlays=[]
    for i in range(6):
        start=1_100_000+i*140_000
        length=113_333
        overlays.append(dict(asset_id=blue,revision='r1',start_us=start,end_us=start+length,
                             duration_us=length,timeline_start_us=150_000+i*300_000,
                             evidence_id='visual'+str(i),supports_evidence_id='speech1'))
    d['content']['tracks']['broll']=overlays
    plan=build_track_render_plan(d,dict(container='mp4',width=320,height=180,fit='contain'))['plan']
    assert len(plan['segments'])==13
    sources={red:paths[red],blue:pattern}
    inputs=[sources[s['source']['asset_id']] for s in plan['segments']+plan['dialogue_segments']]
    command=encoding_command(plan,inputs,[probe(p) for p in inputs])
    stream=io.BytesIO()
    executor._render_fragmented(command,stream.write,lambda:None,maximum_bytes=1024*1024,
                                deadline=time.monotonic()+60)
    data=stream.getvalue()
    raw=subprocess.check_output(['ffmpeg','-v','error','-xerror','-i','pipe:0','-map','0:v:0',
                                 '-vf','scale=1:1','-fps_mode','passthrough','-f','rawvideo','-pix_fmt','rgb24','pipe:1'],input=data)
    assert len(raw)==60*3
    for i in range(60):
        # Absolute cut boundaries rounded to nearest 30 fps frame.
        broll=any((s['timeline_start_us']*30+500000)//1000000<=i<
                  ((s['timeline_start_us']+s['duration_us'])*30+500000)//1000000 for s in overlays)
        pixel=raw[i*3:i*3+3];channel=2 if broll else 0
        assert pixel[channel]>200 and sum(pixel)-pixel[channel]<60,(i,pixel)
    pcm=subprocess.check_output(['ffmpeg','-v','error','-xerror','-i','pipe:0','-vn','-ac','1',
                                 '-ar','48000','-f','s16le','pipe:1'],input=data)
    assert abs(len(pcm)/96000-2)<=.12
    samples=struct.unpack('<'+'h'*(len(pcm)//2),pcm)
    crossings=sum((a>=0)!=(b>=0) for a,b in zip(samples,samples[1:]))
    assert 420<crossings*48000/(2*len(samples))<460
    assert not list(executor.root.iterdir())
