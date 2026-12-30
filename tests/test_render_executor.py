"""Actual generated-media execution in temporary storage; no Photos or model calls."""
import hashlib
import tempfile
import json
from pathlib import Path
import subprocess
import time
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.assets import Runtime
from bridge.inventory import Inventory
from bridge.native_agents import NativeAgents, Discovery, VirtualClip
from bridge.production import Composition, Output, install
from bridge.render_executor import RenderExecutor, probe, file_digest


@pytest.fixture
def studio(tmp_path,monkeypatch):
    monkeypatch.setenv('VECTOR_INDEX','sqlite')
    runtime=Runtime(Inventory(tmp_path/'catalog.sqlite3'))
    native=NativeAgents(runtime);runtime.native=native
    agent=native.pair('Synthetic studio')['agent_id']
    paths={};clips=[]
    for i,color in enumerate(('red','blue')):
        path=tmp_path/(color+'.mp4')
        command=['ffmpeg','-v','error','-y','-f','lavfi','-i',f'color=c={color}:s=320x180:r=30:d=2']
        if i==0:command += ['-f','lavfi','-i','sine=frequency=440:sample_rate=48000:duration=2']
        command += ['-c:v','libx264','-threads','1','-pix_fmt','yuv420p']
        if i==0:command += ['-c:a','aac','-shortest']
        subprocess.run(command+[str(path)],check=True,capture_output=True)
        body=Discovery(assets=[dict(local_identifier=color,revision='r1',filename=path.name,duration=2,width=320,height=180)])
        asset=native.discover(agent,body)['assets'][0]['asset_id'];paths[asset]=path
        clips.append(native.clip(VirtualClip(asset_id=asset,revision='r1',start=.5,end=1.5,name=color))['clip_id'])
    composition=native.production.compose(Composition(name='Red then blue',selection_ids=clips,output=Output(container='mp4',width=320,height=180,fit='contain'),captions=[{'start_us':0,'end_us':1000000,'text':'Synthetic red','provenance':'operator_authored'}]))
    output=tmp_path/'outputs';output.mkdir()
    allowed={'value':True}
    def resolver(source):
        assert source['revision']=='r1'
        return paths[source['asset_id']]
    service=RenderExecutor(native.production,output,resolver,lambda plan,request:allowed['value'])
    native.production.rendering=service
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-test')!='owner':raise HTTPException(401)
    install(app,native.production,auth)
    yield native,composition,service,app,allowed,paths
    for task in list(service.tasks.values()):task.join(timeout=30)


def wait(service,key):
    deadline=time.monotonic()+40
    while time.monotonic()<deadline:
        job=service.status(key)
        if job['state'] in ('completed','failed','cancelled'):return job
        time.sleep(.05)
    pytest.fail('Render did not finish')


def test_actual_render_registration_playback_download_and_lineage(studio):
    native,composition,service,app,allowed,paths=studio
    before={key:file_digest(path) for key,path in paths.items()}
    revision=composition['revision_id'];plan=native.production.render_plan(revision)
    with TestClient(app) as client:
        headers={'x-test':'owner'}
        route='/api/media/destination-delivery'
        assert client.get(route).status_code==401
        status=client.get(route,headers=headers).json()
        assert status['commissioned'] is False
        assert status['publication_authorized'] is False
        assert status['supported_staging']==['configured_ftps_staging']
        endpoint=f'/api/media/compositions/{revision}/renders'
        assert client.post(endpoint,json={'plan_id':plan['plan_id'],'confirmed':True}).status_code==401
        response=client.post(endpoint,headers=headers,json={'plan_id':plan['plan_id'],'confirmed':True})
        assert response.status_code==200,response.text
        job=wait(service,response.json()['job_id'])
        assert job['state']=='completed',job
        repeated=client.post(endpoint,headers=headers,json={'plan_id':plan['plan_id'],'confirmed':True}).json()
        assert repeated['job_id']==job['job_id']
        path=service.output(job['job_id'],'video')
        info=probe(path)
        assert len([s for s in info['streams'] if s['codec_type']=='audio'])==1
        assert info['streams'][0]['width']==320
        # Inspect decoded pixels on both sides of the cut, not only the container.
        for stamp,channel in ((.25,0),(1.25,2)):
            pixel=subprocess.check_output(['ffmpeg','-v','error','-ss',str(stamp),'-i',str(path),'-frames:v','1','-vf','scale=1:1','-f','rawvideo','-pix_fmt','rgb24','-'])
            assert pixel[channel]>200 and sum(pixel)-pixel[channel]<60
        manifest=json.loads(service.output(job['job_id'],'metadata').read_text())
        assert manifest['artifact_verified'] is True and manifest['download_ready'] is True
        assert manifest['publishing_allowed'] is False
        assert manifest['preparation_draft']['artifact_verified'] is False
        assert len(manifest['lineage']['segments'])==2
        assert manifest['lineage']['source_content_sha256']==before
        route=f"/api/media/renders/{job['job_id']}/destination-review"
        assert client.get(route,params={'profile':'personal_story'}).status_code==401
        assert client.get(route,headers=headers,params={'profile':'unknown'}).status_code==422
        rights_route=route.replace('destination-review','destination-rights')
        review=client.get(route,headers=headers,params={'profile':'personal_story'}).json()
        decisions=[dict(s,decision='permitted',evidence_ref='fixture:owner-record') for s in review['source_lineage']]
        rights_body=dict(profile='personal_story',review_id=review['review_id'],decisions=decisions,confirmed=True)
        assert client.post(rights_route,json=rights_body).status_code==401
        assert client.post(rights_route,headers=headers,json={**rights_body,'confirmed':False}).status_code==403
        assert client.post(rights_route,headers=headers,json={**rights_body,'review_id':'0'*64}).status_code==409
        assert client.post(rights_route,headers=headers,json={**rights_body,'decisions':decisions[:1]}).status_code==422
        attested=client.post(rights_route,headers=headers,json=rights_body)
        assert attested.status_code==200 and attested.json()['state']=='owner_attested'
        reread=client.get(route,headers=headers,params={'profile':'personal_story'}).json()
        assert reread['rights_cleared'] and not reread['publication_authorized']
        assert not client.get(route,headers=headers,params={'profile':'cdaprod_youtube_long_form'}).json()['rights_cleared']
        revoked=client.delete(rights_route,headers=headers,params={'profile':'personal_story','review_id':review['review_id'],'confirmed':'true'})
        assert revoked.status_code==200 and not revoked.json()['rights_cleared']
        for profile in ('personal_story','cdaprod_youtube_long_form','cdaprod_youtube_shorts',
                        'davidcannan_facebook_reels','davidcannan_facebook_stories','blackbox_stock'):
            response=client.get(route,headers=headers,params={'profile':profile})
            assert response.status_code==200,response.text
            review=response.json()
            assert review['profile']==profile and review['artifact']==job['artifact']
            assert review['artifact_verified'] and not review['publication_authorized'] and not review['rights_cleared']
            assert not review['destination_delivery_verified'] and not review['local_review_ready']
            assert review['captions']['bytes']>0
            assert review['checks']['duration_preference_met'] is False
            if profile=='blackbox_stock':assert not review['checks']['independent_stock_interval']
        export=route.replace('destination-review','destination-export')
        def prepare(profile):
            return client.get(route,headers=headers,params={'profile':profile}).json()
        def body(profile):
            return dict(profile=profile,review_id=prepare(profile)['review_id'],confirmed=True)
        shorts=body('cdaprod_youtube_shorts')
        assert client.post(export,json=shorts).status_code==401
        assert client.post(export,headers=headers,json={**shorts,'confirmed':False}).status_code==403
        assert client.post(export,headers=headers,json={**shorts,'profile':'personal_story'}).status_code==409
        assert client.post(export,headers=headers,json=body('blackbox_stock')).status_code==409
        stock=client.get(route,headers=headers,params={'profile':'blackbox_stock','stock_segment_index':1}).json()
        assert stock['checks']['independent_stock_interval'] and len(stock['source_lineage'])==1
        assert stock['selected_stock_interval']['index']==1 and stock['captions'] is None
        stock_spec=dict(profile='blackbox_stock',review_id=stock['review_id'],stock_segment_index=1,confirmed=True)
        assert client.post(export,headers=headers,json={**stock_spec,'stock_segment_index':0}).status_code==409
        assert client.get(route,headers=headers,params={'profile':'blackbox_stock','stock_segment_index':99}).status_code==409
        import io,zipfile
        bundle=route.replace('destination-review','destination-bundle')
        spec=body('cdaprod_youtube_shorts')
        assert client.post(bundle,json=spec).status_code==401
        assert client.post(bundle,headers=headers,json={**spec,'confirmed':False}).status_code==403
        assert client.post(bundle,headers=headers,json=body('blackbox_stock')).status_code==409
        packaged=client.post(bundle,headers=headers,json=spec)
        assert packaged.status_code==200 and packaged.headers['x-review-id']==spec['review_id']
        receipt_id=packaged.headers['x-delivery-receipt']
        receipt_route='/api/media/destination-receipts/'+receipt_id
        assert client.get(receipt_route).status_code==401
        durable=client.get(receipt_route,headers=headers).json()
        assert durable['state']=='response_sent' and durable['temporary_released']
        assert not durable['download_saved_verified'] and not durable['publication_authorized']
        with zipfile.ZipFile(io.BytesIO(packaged.content)) as archive:
            assert set(archive.namelist())=={'video.mp4','captions.vtt','review.json'}
            receipt=json.loads(archive.read('review.json'))
            assert receipt['delivery_receipt_id']==receipt_id
            assert receipt['review']['review_id']==spec['review_id']
            assert receipt['local_video']['sha256']==hashlib.sha256(archive.read('video.mp4')).hexdigest()
            assert receipt['review']['captions']['sha256']==hashlib.sha256(archive.read('captions.vtt')).hexdigest()
            assert receipt['publication_authorized'] is False and receipt['rights_cleared'] is False
            assert receipt['output_validation']['full_decode'] and receipt['output_validation']['sha256']==receipt['local_video']['sha256']
            assert archive.testzip() is None
        stock_package=client.post(bundle,headers=headers,json=stock_spec)
        assert stock_package.status_code==200
        with zipfile.ZipFile(io.BytesIO(stock_package.content)) as archive:
            assert set(archive.namelist())=={'video.mp4','review.json'}
            receipt=json.loads(archive.read('review.json'))
            assert receipt['output_validation']['audio']==[]
            assert receipt['review']['stock_quality_basis']=='rendered_excerpt_original_quality_unverified'
        assert not list(service.root.glob('.work-*')) and not service.lock.locked()
        for profile in ('cdaprod_youtube_shorts','davidcannan_facebook_reels','davidcannan_facebook_stories',
                        'cdaprod_youtube_long_form','personal_story'):
            spec=body(profile)
            result=client.post(export,headers=headers,json=spec)
            assert result.status_code==200,result.text[:100] if result.status_code!=200 else ''
            assert result.headers['x-review-id']==spec['review_id']
            receipt=client.get('/api/media/destination-receipts/'+result.headers['x-delivery-receipt'],headers=headers).json()
            assert receipt['output_validation']['sha256']==result.headers['x-video-sha256']
            assert receipt['state']=='response_sent' and receipt['temporary_released']
            assert result.headers['x-video-sha256']==hashlib.sha256(result.content).hexdigest()
            assert result.headers['x-duration-preference']=='outside'
            with tempfile.TemporaryDirectory() as root:
                dest=Path(root)/'video.mp4';dest.write_bytes(result.content)
                info=probe(dest);streams=info['streams']
                assert {s['codec_type'] for s in streams}=={'video','audio'}
                video=next(s for s in streams if s['codec_type']=='video')
                assert (video['height']>video['width'])==(profile not in ('personal_story','cdaprod_youtube_long_form'))
                assert abs(float(info['format']['duration'])-2)<.04
                subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(dest),'-f','null','-'],check=True)
            assert not list(service.root.glob('.work-*')) and not service.lock.locked()
        asset=native.r.get(job['asset_id'])
        assert asset['revision']==job['artifact']['sha256']
        assert native.r.resolve(asset['asset_id'])[1].is_file()
        url=job['playback_url']
        assert client.get(url).status_code==401
        partial=client.get(url,headers={**headers,'Range':'bytes=0-99'})
        assert partial.status_code==206 and len(partial.content)==100
        assert client.get(job['download_url'],headers=headers).headers['content-disposition'].startswith('attachment')
        assert 'Synthetic red' in client.get(job['captions_url'],headers=headers).text
    assert before=={key:file_digest(path) for key,path in paths.items()}


def test_execution_gate_and_cancellation(studio):
    native,composition,service,app,allowed,paths=studio
    plan=native.production.render_plan(composition['revision_id'])
    allowed['value']=False
    with pytest.raises(PermissionError):service.submit(composition['revision_id'],plan['plan_id'],True)
    assert not list(service.root.iterdir())
    allowed['value']=True
    original=service.resolve
    def cancel_on_resolve(source):
        for event in service.cancellations.values():event.set()
        return original(source)
    service.resolve=cancel_on_resolve
    job=service.submit(composition['revision_id'],plan['plan_id'],True)
    assert wait(service,job['job_id'])['state']=='cancelled'
    assert not list(service.root.iterdir())


def test_default_application_has_no_execution_authority(studio):
    native,composition,service,app,allowed,paths=studio
    native.production.rendering=None
    with TestClient(app) as client:
        assert client.get('/api/media/rendering',headers={'x-test':'owner'}).json()['executor_available'] is False
        response=client.post(f"/api/media/compositions/{composition['revision_id']}/renders",headers={'x-test':'owner'},json={'plan_id':'a'*64,'confirmed':True})
        assert response.status_code==403



def test_render_admission_busy_releases_mutex_and_has_no_job(studio):
    native,composition,service,app,allowed,paths=studio
    revision=composition['revision_id']
    plan=native.production.render_plan(revision)
    with native.r.db() as writer:
        writer.execute('BEGIN IMMEDIATE')
        with pytest.raises(ValueError,match='Render admission busy'):
            service.submit(revision,plan['plan_id'],True)
        assert not service.lock.locked()
        assert not service.tasks and not service.cancellations and not service._workers
        assert writer.execute('SELECT count(*) FROM render_jobs').fetchone()[0]==0
    job=service.submit(revision,plan['plan_id'],True)
    assert wait(service,job['job_id'])['state']=='completed'


def test_render_admission_waits_for_short_writer_contention(studio,monkeypatch):
    import threading
    native,composition,service,app,allowed,paths=studio
    revision=composition['revision_id']
    plan=native.production.render_plan(revision)
    locked=threading.Event()
    start=threading.Event()
    admission=[]
    def occupy_writer():
        assert start.wait(10)
        with native.r.db() as writer:
            writer.execute('BEGIN IMMEDIATE')
            locked.set()
            time.sleep(2.5)
    owner=threading.Thread(target=occupy_writer)
    owner.start()
    original=service._save
    def save(job,**changes):
        if not start.is_set():
            admission.append(changes.get('_busy_ms'))
            start.set()
            assert locked.wait(5)
        return original(job,**changes)
    monkeypatch.setattr(service,'_save',save)
    try:
        job=service.submit(revision,plan['plan_id'],True)
        assert wait(service,job['job_id'])['state']=='completed'
        assert admission==[10000]
    finally:
        owner.join(timeout=5)


def test_registration_cleanup_contention_releases_mutex(studio,monkeypatch):
    import sqlite3
    native,composition,service,app,allowed,paths=studio
    revision=composition['revision_id']
    plan=native.production.render_plan(revision)
    original=service._save
    def save(job,**changes):
        if changes.get('state')=='cancelled':
            raise sqlite3.OperationalError('database is locked')
        return original(job,**changes)
    def fail_registration(*args):
        raise RuntimeError('registration interrupted')
    monkeypatch.setattr(service,'_save',save)
    monkeypatch.setattr(service,'_register_worker',fail_registration)
    with pytest.raises(RuntimeError,match='registration interrupted'):
        service.submit(revision,plan['plan_id'],True)
    assert not service.lock.locked()
    assert not service.tasks and not service.cancellations and not service._workers


@pytest.mark.parametrize('temporary',[False,True])
def test_browser_composition_render_and_continuous_review(studio,temporary):
    """Real HTML -> actual API -> generated inputs -> encoder -> browser video."""
    import os
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright, expect
    native,composition,service,app,allowed,paths=studio
    service.ephemeral=temporary
    html=(Path(__file__).resolve().parents[1]/'blackbox-portable-dashboard.html').read_text()
    with TestClient(app) as client, sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True,executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
        page=browser.new_page(viewport={'width':390,'height':844})
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        def respond(route):
            request=route.request;url=urlsplit(request.url)
            if url.path.startswith('/api/media/compositions') or url.path.startswith('/api/media/renders') or url.path=='/api/media/rendering':
                headers={'x-test':'owner'}
                if request.headers.get('range'):headers['Range']=request.headers['range']
                result=client.request(request.method,url.path+('?' + url.query if url.query else ''),content=request.post_data,headers={**headers,'Content-Type':'application/json'})
                return route.fulfill(status=result.status_code,body=result.content,headers={k:v for k,v in result.headers.items() if k.lower() not in ('content-length','transfer-encoding')})
            if url.path=='/':return route.fulfill(body=html,content_type='text/html')
            if url.path=='/auth/operator/check':return route.fulfill(json={'authenticated':True})
            if url.path=='/auth/status':return route.fulfill(json={'state':'authenticated','enabled':True,'last_success':'2026-12-06'})
            if url.path=='/api/media/relationships':return route.fulfill(json={'relationships':[]})
            if url.path=='/api/media/production-opportunities':return route.fulfill(json={'opportunities':[]})
            if url.path=='/api/assets':return route.fulfill(json={'assets':[],'sources':[]})
            if url.path=='/api/media/index/status':return route.fulfill(json={'analyzed_assets':0,'discovered_assets':2})
            return route.fulfill(json={})
        page.route('https://companion.test/**',respond)
        page.goto('https://companion.test/')
        page.locator('#open-media-library').evaluate('(button)=>button.click()')
        # V07 deliberately shows one collection at a time: open Projects.
        page.locator('#view-assets .asset-nav a[href="#asset-workbench"]').click()
        page.locator('#assets-compositions > details > summary').click()
        page.get_by_text('Render & deliver',exact=True).click()
        page.get_by_label('Render this saved revision using its separate execution grant.').check()
        page.get_by_role('button',name='Render saved composition',exact=True).click()
        expect(page.locator('#assets-compositions')).to_contain_text('Validated derivative',timeout=30000)
        video=page.locator('#assets-compositions video').last
        expect(video).to_be_visible()
        video.evaluate('(video)=>video.load()')
        page.wait_for_function("document.querySelector('#assets-compositions details details video:not([hidden])')?.readyState>=2")
        duration=video.evaluate('(video)=>video.duration')
        assert abs(duration-2)<.04
        video.evaluate('(video)=>{video.currentTime=1.25}')
        expect(page.get_by_role('link',name='Download video',exact=True)).to_be_visible()
        receipt=page.get_by_text('Output validation receipt',exact=True)
        receipt.click()
        expect(page.locator('#assets-compositions')).to_contain_text('SHA-256:')
        expect(page.locator('#assets-compositions')).to_contain_text('Browser receipt and publication are not verified')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        # Recovery is authoritative even in a fresh browser context.
        page.evaluate('sessionStorage.clear()')
        page.reload()
        page.locator('#open-media-library').evaluate('(button)=>button.click()')
        page.locator('#view-assets .asset-nav a[href="#asset-workbench"]').click()
        page.locator('#assets-compositions > details > summary').click()
        page.get_by_text('Render & deliver',exact=True).click()
        expect(page.get_by_label('Saved render history')).to_be_visible()
        expect(page.get_by_role('link',name='Download video',exact=True)).to_be_visible(timeout=15000)
        release=page.get_by_role('button',name='Discard temporary video',exact=True)
        if temporary:
            expect(release).to_be_enabled()
            release.click()
            expect(page.locator('#assets-compositions')).to_contain_text('Temporary copy released',timeout=10000)
            expect(page.get_by_role('link',name='Download video',exact=True)).to_have_count(0)
            recorded=service.list_jobs(composition['revision_id'])['jobs'][0]
            assert recorded['temporary'] and not recorded['artifact_present']
            assert native.production.render_plan(composition['revision_id'])['plan_id']
        else:
            expect(release).to_be_disabled()
        assert not errors,errors
        browser.close()


def test_transcript_evidence_retrieval_and_caption_mapping(studio,tmp_path):
    """Synthetic recognizer wire fixture; does not claim acoustic recognition accuracy."""
    import sys
    from bridge.transcription import Transcription
    native,composition,service,app,allowed,paths=studio
    # An executable deterministic adapter exercises persistence/alignment. Apple engine
    # commissioning is separate; no fabricated text is attached to personal media.
    script=tmp_path/'fixture-recognizer'
    payload={'state':'completed','words':[{'start_us':600000,'end_us':900000,'text':'Synthetic'},{'start_us':1000000,'end_us':1300000,'text':'narration'}]}
    script.write_text('#!'+sys.executable+'\nimport json\nprint('+repr(json.dumps(payload))+')\n');script.chmod(0o700)
    speech=Transcription(native.production,script,service.resolve,lambda asset,rev:allowed['value'])
    native.production.transcription=speech
    asset=list(paths)[0];record=speech.start(asset,True)
    deadline=time.monotonic()+5
    while speech.get(asset)['state']=='processing' and time.monotonic()<deadline:time.sleep(.02)
    result=speech.get(asset)
    assert result['state']=='completed',result
    assert result['operator_verified'] is False and result['publication_keywords']==[]
    with native.r.db() as db:
        assert db.execute("SELECT count(*) FROM retrieval_fts WHERE retrieval_fts MATCH 'narration'").fetchone()[0]>0
    cues=speech.composition_captions(composition['revision_id'])
    assert cues['requires_operator_review'] is True
    assert cues['cues'][0]['start_us']==100000 and cues['cues'][0]['end_us']==800000
    assert cues['cues'][0]['provenance']=='machine_transcript'
    # Machine transcript evidence must be bound to this exact source revision.
    current_get=speech.get
    speech.get=lambda source:{**current_get(source),'revision':'stale-revision'}
    try:assert speech.composition_captions(composition['revision_id'])['cues']==[]
    finally:speech.get=current_get
    with TestClient(app) as client:
        assert client.get('/api/media/narratives',headers={'x-test':'owner'}).json()['narratives'][0]['operator_verified'] is False
        assert client.get('/api/media/narratives').status_code==401
    allowed['value']=False
    with pytest.raises(PermissionError):speech.start(asset,True)


def test_render_grant_requires_explicit_boolean(studio):
    native,composition,service,app,allowed,paths=studio
    plan=native.production.render_plan(composition['revision_id'])
    for malformed in ('denied', {'allowed':False}, 1):
        allowed['value']=malformed
        with pytest.raises(PermissionError):
            service.submit(composition['revision_id'],plan['plan_id'],True)
    assert not list(service.root.iterdir())


def test_revocation_during_source_resolution_prevents_probe(studio,monkeypatch):
    native,composition,service,app,allowed,paths=studio
    plan=native.production.render_plan(composition['revision_id'])
    original=service.resolve
    probes=[]
    def revoke(source):
        path=original(source)
        allowed['value']=False
        return path
    def observe(path):
        probes.append(path)
        return probe(path)
    service.resolve=revoke
    monkeypatch.setattr('bridge.render_executor.probe',observe)
    job=service.submit(composition['revision_id'],plan['plan_id'],True)
    result=wait(service,job['job_id'])
    assert result['state']=='failed' and 'authorization' in result['error']
    for task in list(service.tasks.values()):task.join(timeout=5)
    assert probes==[]
    assert not list(service.root.iterdir())


@pytest.mark.parametrize('mode',['complete','cancel','release_failure'])
def test_managed_render_source_lease_lifecycle(studio,tmp_path,mode):
    """Leased temporary representations are released on every terminal path."""
    from contextlib import contextmanager
    import shutil
    native,composition,service,app,allowed,paths=studio
    events=[]
    staged=tmp_path/'leased'
    staged.mkdir()
    @contextmanager
    def lease(source):
        asset=source['asset_id']
        path=staged/(asset+'.mp4')
        shutil.copyfile(paths[asset],path)
        events.append(('enter',asset))
        try:
            if mode=='cancel':
                for event in service.cancellations.values():event.set()
            yield path
        finally:
            path.unlink()
            events.append(('exit',asset))
            if mode=='release_failure':raise ValueError('Source lease final validation failed')
    service.resolve=lease
    plan=native.production.render_plan(composition['revision_id'])
    job=service.submit(composition['revision_id'],plan['plan_id'],True)
    terminal=wait(service,job['job_id'])
    for task in list(service.tasks.values()):task.join(timeout=10)
    assert not list(staged.iterdir())
    assert sorted(a for kind,a in events if kind=='enter')==sorted(a for kind,a in events if kind=='exit')
    if mode=='complete':
        assert terminal['state']=='completed',terminal
        assert service.output(job['job_id'],'video').is_file()
    else:
        assert terminal['state']==('cancelled' if mode=='cancel' else 'failed'),terminal
        assert not list(service.root.iterdir())
        assert not terminal['media_written']


@pytest.mark.parametrize('mode',['complete','revoked','cancelled','unmanaged'])
def test_scoped_source_resolution_contract(studio,tmp_path,mode):
    from contextlib import contextmanager
    native,composition,service,app,allowed,paths=studio
    seen=[];released=[]
    revision=composition['revision_id'];plan=native.production.render_plan(revision)
    def resolve(scope,check):
        seen.append(dict(scope))
        assert scope['composition_revision']==revision
        assert scope['plan_id']==plan['plan_id']
        assert scope['revision']=='r1'
        assert scope['intervals_us']==((500000,1500000),)
        with pytest.raises(TypeError):scope['revision']='changed'
        if mode=='unmanaged':return paths[scope['asset_id']]
        @contextmanager
        def lease():
            try:
                check()
                if mode=='revoked':allowed['value']=False
                if mode=='cancelled':service.cancellations[scope['job_id']].set()
                check()
                yield paths[scope['asset_id']]
            finally:released.append(scope['asset_id'])
        return lease()
    service.resolve_scoped=resolve
    job=wait(service,service.submit(revision,plan['plan_id'],True)['job_id'])
    assert seen and all(s['job_id']==job['job_id'] and s['request_id']==job['request_id'] for s in seen)
    if mode=='complete':
        assert job['state']=='completed',job
        assert len(seen)==2 and len(released)==2
    else:
        assert job['state']==('cancelled' if mode=='cancelled' else 'failed'),job
        assert not job['media_written']
        assert not list(service.root.glob('[!.]*'))
        assert len(released)==(0 if mode=='unmanaged' else 1)


def test_render_job_recall_is_private_revision_scoped_and_restart_safe(studio):
    native,composition,service,app,allowed,paths=studio
    revision=composition['revision_id'];plan=native.production.render_plan(revision)
    job=wait(service,service.submit(revision,plan['plan_id'],True)['job_id'])
    assert job['state']=='completed',job
    for task in list(service.tasks.values()):task.join(timeout=10)
    recovered=RenderExecutor(native.production,service.root,service.resolve,service.authorize)
    native.production.rendering=recovered
    route=f'/api/media/compositions/{revision}/renders'
    owner={'x-test':'owner'}
    with TestClient(app) as client:
        assert client.get(route).status_code==401
        result=client.get(route,headers=owner).json()
        assert result['execution_authorized'] is False
        assert len(result['jobs'])==1
        row=result['jobs'][0]
        assert row['job_id']==job['job_id'] and row['artifact_present'] is True
        assert row['playback_url']==job['playback_url']
        assert 'error' not in row
        assert client.get('/api/media/compositions/'+'a'*64+'/renders',headers=owner).json()['jobs']==[]
        assert client.get(route+'?limit=51',headers=owner).status_code==422
        assert client.get(route+'?offset=-1',headers=owner).status_code==422
        assert client.get(route+'?offset=1',headers=owner).json()['jobs']==[]
        recovered.output(job['job_id'],'video').unlink()
        missing=client.get(route,headers=owner).json()['jobs'][0]
        assert missing['artifact_present'] is False and 'playback_url' not in missing
        native.production.rendering=None
        unavailable=client.get(route,headers=owner).json()
        assert unavailable['executor_available'] is False and unavailable['execution_authorized'] is False

def test_ephemeral_review_release_and_recreation(studio):
    """Render bytes are disposable, while original media and exact plan persist."""
    native,composition,service,app,allowed,paths=studio
    service.ephemeral=True
    service.retention_seconds=1800
    revision=composition['revision_id']
    plan=native.production.render_plan(revision)
    originals={asset:file_digest(path) for asset,path in paths.items()}
    with native.r.db() as db:
        durable_before=db.execute("SELECT count(*) FROM media_assets WHERE source='productions'").fetchone()[0]
    with TestClient(app) as client:
        headers={'x-test':'owner'}
        route=f'/api/media/compositions/{revision}/renders'
        job=client.post(route,headers=headers,json={'plan_id':plan['plan_id'],'confirmed':True}).json()
        first=wait(service,job['job_id'])
        assert first['state']=='completed',first
        assert first['temporary'] and first['artifact_present'] and first['media_written']
        assert service.output(first['job_id'],'video').is_file()
        assert client.get(first['playback_url'],headers=headers).status_code==200
        key=first['job_id']
        with service.artifact_lease(key,'video') as path:
            with service.artifact_lease(key,'video'):
                service._expire_temporary(key)
                assert path.is_file()
                assert client.post(f'/api/media/renders/{key}/release',headers=headers).status_code==409
                partial=client.get(first['playback_url'],headers={**headers,'Range':'bytes=0-15'})
                assert partial.status_code==206 and len(partial.content)==16
            assert service._artifact_leases[key]==1
        assert key not in service._artifact_leases
        with pytest.raises(RuntimeError):
            with service.artifact_lease(key,'video'):
                raise RuntimeError('transfer interrupted')
        assert key not in service._artifact_leases
        assert client.post(f"/api/media/renders/{first['job_id']}/release").status_code==401
        released=client.post(f"/api/media/renders/{first['job_id']}/release",headers=headers)
        assert released.status_code==200,released.text
        assert released.json()['recipe_retained'] is True
        assert not (service.root/first['job_id']).exists()
        status=client.get(f"/api/media/renders/{first['job_id']}",headers=headers).json()
        assert status['state']=='completed' and status['temporary']
        assert not status['artifact_present'] and not status['media_written']
        assert 'playback_url' not in status
        assert client.get(first['playback_url'],headers=headers).status_code==404
        listing=client.get(f'/api/media/compositions/{revision}/renders',headers=headers).json()
        assert listing['jobs'][0]['temporary'] and not listing['jobs'][0]['artifact_present']
        assert native.production.render_plan(revision)['plan_id']==plan['plan_id']
        subsequent=client.post(route,headers=headers,json={'plan_id':plan['plan_id'],'confirmed':True}).json()
        assert subsequent['job_id']!=first['job_id']
        second=wait(service,subsequent['job_id'])
        assert second['state']=='completed' and second['artifact']['sha256']==first['artifact']['sha256']
        assert client.post(f"/api/media/renders/{second['job_id']}/release",headers=headers).status_code==200
    with native.r.db() as db:
        assert db.execute("SELECT count(*) FROM media_assets WHERE source='productions'").fetchone()[0]==durable_before
    assert originals=={asset:file_digest(path) for asset,path in paths.items()}

def test_ephemeral_startup_reclaims_staged_outputs_and_rejects_symlinks(studio,tmp_path):
    native,composition,service,app,allowed,paths=studio
    completed=service.root/('a'*32)
    incomplete=service.root/('.work-'+'b'*32)
    completed.mkdir();incomplete.mkdir()
    (completed/'video.mp4').write_bytes(b'previous disposable output')
    (incomplete/'video.mp4').write_bytes(b'partial output')
    restored=RenderExecutor(native.production,service.root,service.resolve,service.authorize,ephemeral=True)
    assert restored.ephemeral is True
    assert not completed.exists() and not incomplete.exists()
    suspicious=service.root/('c'*32)
    suspicious.symlink_to(tmp_path,target_is_directory=True)
    with pytest.raises(ValueError,match='Unexpected entry'):
        RenderExecutor(native.production,service.root,service.resolve,service.authorize,ephemeral=True)
    assert suspicious.is_symlink()
    suspicious.unlink()

def test_asgi_interrupted_send_releases_artifact(studio):
    import asyncio
    native,composition,service,app,allowed,paths=studio
    service.ephemeral=True
    revision=composition['revision_id']
    plan=native.production.render_plan(revision)
    with TestClient(app) as client:
        job=client.post(f'/api/media/compositions/{revision}/renders',
                        headers={'x-test':'owner'},
                        json={'plan_id':plan['plan_id'],'confirmed':True}).json()
        first=wait(service,job['job_id'])
    key=first['job_id']
    assert first['state']=='completed'
    async def exercise():
        async def receive():
            return {'type':'http.disconnect'}
        async def send(message):
            if message['type']=='http.response.body':
                assert service._artifact_leases.get(key)==1
                service._expire_temporary(key)
                assert service.output(key,'video').exists()
                raise OSError('client disconnected')
        scope={'type':'http','asgi':{'version':'3.0','spec_version':'2.4'},
               'http_version':'1.1','method':'GET','scheme':'http',
               'path':first['playback_url'],'raw_path':first['playback_url'].encode(),
               'query_string':b'','root_path':'','headers':[(b'x-test',b'owner')],
               'client':('127.0.0.1',12345),'server':('localhost',80)}
        with pytest.raises(OSError,match='client disconnected'):
            await app(scope,receive,send)
    asyncio.run(exercise())
    assert key not in service._artifact_leases
    assert service.release_temporary(key)['released']

def test_fragmented_mp4_pipe_actual_audiovisual_backpressure(studio):
    """FFmpeg produces valid AV fragments without ever writing an output file."""
    import io
    import tempfile
    native,composition,service,app,allowed,paths=studio
    media=list(paths.values())
    output=io.BytesIO()
    batches=[]
    checks=[]
    cancelled=False
    def gate():
        checks.append(1)
        if not allowed['value']:
            raise PermissionError('Execution grant revoked')
    def consume(chunk):
        assert 0<len(chunk)<=65536
        batches.append(len(chunk))
        output.write(chunk)
        time.sleep(.005)
    command=['ffmpeg','-hide_banner','-nostdin','-loglevel','error',
             '-i',str(media[0]),'-t','1','-map','0:v:0','-map','0:a:0',
             '-c:v','libx264','-preset','ultrafast','-threads','1',
             '-c:a','aac']
    receipt=service._render_fragmented(command,consume,gate,
                                        maximum_bytes=1024*1024,
                                        deadline=time.monotonic()+30)
    data=output.getvalue()
    assert b'moof' in data and b'mdat' in data and b'moov' in data
    assert receipt['container']=='fragmented_mp4'
    assert receipt['sha256']==hashlib.sha256(data).hexdigest()
    assert receipt['bytes']==len(data)>0
    assert len(checks)>2 and batches
    decoded=subprocess.run(['ffprobe','-v','error','-show_streams',
                            '-of','json','pipe:0'],input=data,capture_output=True,check=True)
    streams=json.loads(decoded.stdout)['streams']
    assert {stream['codec_type'] for stream in streams}=={'audio','video'}
    assert not (service.root/'video.mp4').exists()
    # Twelve non-frame-aligned intervals expose cumulative rounding drift.
    from bridge.render_executor import encoding_command
    segments=[{'duration':1650417,'source_interval':{'start':100000,'end':1750417}} for _ in range(12)]
    plan={'segments':segments,'duration':sum(s['duration'] for s in segments),
          'output':{'width':320,'height':180},'audio':'preserve'}
    inputs=[media[i%2] for i in range(12)]
    command=encoding_command(plan,inputs,[probe(path) for path in inputs])
    output=io.BytesIO()
    service._render_fragmented(command,output.write,gate,maximum_bytes=4*1024*1024,
                               deadline=time.monotonic()+60)
    decoded=subprocess.run(['ffmpeg','-v','error','-xerror','-i','pipe:0',
                            '-map','0:v:0','-map','0:a:0','-f','framemd5','pipe:1'],
                           input=output.getvalue(),capture_output=True,check=True)
    from fractions import Fraction
    bases={};bounds={}
    for line in decoded.stdout.decode().splitlines():
        if line.startswith('#tb '):
            key,value=line[4:].split(':',1);bases[int(key)]=Fraction(value.strip())
        elif line and not line.startswith('#'):
            fields=line.split(',');key=int(fields[0]);pts=int(fields[2]);end=pts+int(fields[3])
            lo,hi=bounds.get(key,(pts,end));bounds[key]=(min(lo,pts),max(hi,end))
    assert len(bounds)==2
    for key,(lo,hi) in bounds.items():
        assert abs(float(lo*bases[key]))<=.05
        assert abs(float(hi*bases[key])-plan['duration']/1e6)<=.12

def test_fragmented_mp4_pipe_fail_closed_capacity_and_revocation(studio):
    import io
    native,composition,service,app,allowed,paths=studio
    media=list(paths.values())
    command=['ffmpeg','-hide_banner','-nostdin','-loglevel','error',
             '-i',str(media[0]),'-t','1','-map','0:v:0','-map','0:a:0',
             '-c:v','libx264','-preset','ultrafast','-threads','1','-c:a','aac']
    with pytest.raises(ValueError,match='admitted capacity'):
        service._render_fragmented(command,lambda chunk:None,lambda:None,
                                   maximum_bytes=128,deadline=time.monotonic()+30)
    allowed['value']=False
    with pytest.raises(PermissionError,match='revoked'):
        service._render_fragmented(command,lambda chunk:None,
                                   lambda: (_ for _ in ()).throw(PermissionError('Execution grant revoked')),
                                   maximum_bytes=1024*1024,deadline=time.monotonic()+30)

def test_stream_saved_revision_no_derivative_file(studio):
    import io
    native,composition,service,app,allowed,paths=studio
    revision=composition['revision_id']
    plan=native.production.render_plan(revision)
    original={a:file_digest(path) for a,path in paths.items()}
    stream=io.BytesIO()
    job=service.stream_saved(revision,plan['plan_id'],True,stream.write)
    assert job['state']=='completed'
    assert job['artifact']['container']=='fragmented_mp4'
    assert job['artifact']['sha256']==hashlib.sha256(stream.getvalue()).hexdigest()
    assert b'moof' in stream.getvalue()
    assert not list(service.root.iterdir())
    assert original=={a:file_digest(path) for a,path in paths.items()}
    assert service.status(job['job_id'])['media_written'] is False
    with pytest.raises(ValueError,match='Saved render plan changed'):
        service.stream_saved(revision,'a'*64,True,stream.write)

def test_stream_saved_revocation_fails_closed(studio):
    import io
    native,composition,service,app,allowed,paths=studio
    revision=composition['revision_id'];plan=native.production.render_plan(revision)
    chunks=[]
    def revoke(chunk):
        chunks.append(chunk)
        allowed['value']=False
    with pytest.raises(PermissionError):
        service.stream_saved(revision,plan['plan_id'],True,revoke)
    with native.r.db() as db:
        row=db.execute("SELECT payload FROM render_jobs ORDER BY rowid DESC LIMIT 1").fetchone()
    assert json.loads(row[0])['state']=='failed'
    assert not list(service.root.iterdir())

def test_private_review_stream_route_enforces_auth_and_writes_no_output(studio):
    native,composition,service,app,allowed,paths=studio
    revision=composition['revision_id']
    plan=native.production.render_plan(revision)
    path=f'/api/media/compositions/{revision}/stream-review'
    before={key:file_digest(value) for key,value in paths.items()}
    body={'plan_id':plan['plan_id'],'confirmed':True,'maximum_bytes':1048576}
    with TestClient(app) as client:
        assert client.post(path,json=body).status_code==401
        assert client.post(path,headers={'x-test':'owner'},json={**body,'confirmed':False}).status_code==403
        with client.stream('POST',path,headers={'x-test':'owner'},json=body) as response:
            assert response.status_code==200,response.text
            assert response.headers['x-publishing-allowed']=='false'
            raw=b''.join(response.iter_bytes())
        assert b'moof' in raw and b'mdat' in raw and b'moov' in raw
        assert raw
    assert not list(service.root.iterdir())
    assert before=={key:file_digest(value) for key,value in paths.items()}
    with native.r.db() as db:
        rows=[json.loads(row[0]) for row in db.execute("SELECT payload FROM render_jobs")]
    streamed=[row for row in rows if row.get('kind')=='fragmented_stream']
    assert len(streamed)==1 and streamed[0]['state']=='completed'
    assert streamed[0]['artifact']['sha256']==hashlib.sha256(raw).hexdigest()

def test_stream_external_cancel_during_scoped_acquisition(studio):
    import threading
    from contextlib import contextmanager
    from bridge.render_executor import RenderCancelled
    native,composition,service,app,allowed,paths=studio
    revision=composition['revision_id']
    plan=native.production.render_plan(revision)
    stop=threading.Event()
    released=[]
    @contextmanager
    def acquire(scope,check):
        try:
            stop.set()
            check()
            yield next(iter(paths.values()))
        finally:
            released.append(True)
    service.resolve_scoped=acquire
    with pytest.raises(RenderCancelled):
        service.stream_saved(revision,plan['plan_id'],True,lambda chunk:None,
                             cancel_event=stop)
    assert released==[True]
    assert not service.lock.locked()
    assert not list(service.root.iterdir())


def test_output_capacity_is_checked_after_encoder_exit(studio,monkeypatch):
    native,composition,service,_,_,_=studio
    monkeypatch.setattr(service,'_reserve_output',lambda key:1)
    plan=native.production.render_plan(composition['revision_id'])
    job=wait(service,service.submit(composition['revision_id'],plan['plan_id'],True)['job_id'])
    assert job['state']=='failed'
    assert 'admitted capacity' in job['error']
    assert not (service.root/job['job_id']).exists()
    assert not list(service.root.glob('.work-*'))


def test_accounting_cleanup_failure_does_not_strand_execution_mutex(studio,monkeypatch):
    import threading
    native,composition,service,_,_,_=studio
    plan=native.production.render_plan(composition['revision_id'])
    request={'request_id':'a'*64}
    key='f'*32
    job=dict(job_id=key,revision=composition['revision_id'],state='queued')
    event=threading.Event();event.set()
    service.lock.acquire();service.cancellations[key]=event
    def unavailable(key):raise RuntimeError('Accounting persistence unavailable')
    monkeypatch.setattr(service,'_release_output_reservation',unavailable)
    with pytest.raises(RuntimeError,match='Accounting persistence'):
        service._run(job,plan,request,event)
    assert not service.lock.locked()
    assert key not in service.cancellations and key not in service.tasks
    assert not list(service.root.glob('.work-*'))

def test_waveform_review_uses_exact_leased_intervals_and_persists_receipt(studio,tmp_path):
    import numpy as np
    import wave
    from contextlib import contextmanager
    native,_,service,app,allowed,paths=studio
    rng=np.random.default_rng(83)
    pcm=rng.integers(-8000,8000,64000,dtype=np.int16)
    lag=1739
    shifted=np.r_[np.zeros(lag,dtype=np.int16),pcm[:-lag]]
    ids=[];mapped={};leases=[]
    owner=native.pair('Waveform synthetic sources')['agent_id']
    for i,raw in enumerate((pcm,shifted)):
        wav=tmp_path/f'wave-{i}.wav';video=tmp_path/f'wave-{i}.mov'
        with wave.open(str(wav),'wb') as stream:
            stream.setnchannels(1);stream.setsampwidth(2);stream.setframerate(8000);stream.writeframes(raw.astype('<i2').tobytes())
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=red:s=320x180:r=30:d=8',
                        '-i',str(wav),'-c:v','libx264','-threads','1','-c:a','pcm_s16le','-shortest',str(video)],
                       check=True,capture_output=True)
        asset=native.discover(owner,Discovery(assets=[dict(local_identifier=f'wave-{i}',revision='r1',filename=video.name,duration=8,width=320,height=180)]))['assets'][0]['asset_id']
        mapped[asset]=video
        ids.append(native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Waveform test'))['clip_id'])
    composition=native.production.compose(Composition(name='Bounded waveform review',selection_ids=ids,output=Output(container='mp4',width=320,height=180,fit='contain')))
    revision=composition['revision_id'];plan=native.production.render_plan(revision)
    @contextmanager
    def resolve(scope,check):
        assert scope['intervals_us']==((1000000,7000000),)
        assert scope['plan_id']==plan['plan_id']
        leases.append(scope['asset_id'])
        try:yield mapped[scope['asset_id']]
        finally:leases.remove(scope['asset_id'])
    service.resolve_scoped=resolve
    endpoint=f'/api/media/compositions/{revision}/stream-review'
    body={'plan_id':plan['plan_id'],'confirmed':True,'alignment_review':True}
    with TestClient(app) as client:
        assert client.post(endpoint,json=body).status_code==401
        response=client.post(endpoint,headers={'x-test':'owner'},json=body)
        assert response.status_code==200,response.text[:200]
    assert not leases and not list(service.root.iterdir())
    with native.r.db() as db:
        rows=db.execute('select payload from render_jobs where revision=?',(revision,)).fetchall()
    assert len(rows)==1
    receipt=json.loads(rows[0][0])
    evidence=receipt['audio_alignment']
    assert evidence['state']=='matched' and evidence['waveform_correspondence_verified']
    assert abs(evidence['lag_samples']-lag)<=1
    assert not evidence['musical_continuity_verified'] and not evidence['splice_authorized']
    assert all(x['interval']['start']==1000000 and x['interval']['end']==7000000 for x in evidence['sources'])
    assert {x['source_sha256'] for x in evidence['sources']}=={file_digest(x) for x in mapped.values()}
    assert receipt['artifact']['sha256']==hashlib.sha256(response.content).hexdigest()
    assert not receipt['media_written'] and not receipt['publishing_allowed']
    endpoint='/api/media/renders/'+receipt['job_id']+'/splice-review'
    headers={'x-test':'owner'}
    cut=3_000_000
    with TestClient(app) as client:
        assert client.post(endpoint,json={'cut_us':cut}).status_code==401
        assert client.post(endpoint,headers=headers,json={'cut_us':7_000_000}).status_code==409
        proposed=client.post(endpoint,headers=headers,json={'cut_us':cut}).json()
        assert proposed['state']=='proposed' and not proposed['saved']
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM editorial_track_drafts WHERE id=?',(proposed['draft_id'],)).fetchone()[0]==0
        saved=client.post(endpoint,headers=headers,json={'cut_us':cut,'confirmed':True}).json()
        assert saved['revision_id']==proposed['revision_id']
        assert not saved['content']['complete_passage_verified']
        assert saved['content']['splice_review']['second_cut_us']==cut+lag*125
        path='/api/media/editorial/track-drafts/'+saved['draft_id']
        plan=client.get(path+'/render-plan',headers=headers,params={'revision':saved['revision_id']}).json()
        assert plan['plan']['audio_policy']=='waveform_bound_splice_audition'
        assert plan['plan']['duration']==6_000_000-lag*125
        assert not plan['execution_authorized']
        assert all('expected_source_sha256' in s for s in plan['plan']['segments'])
        body={'revision':saved['revision_id'],'plan_id':plan['plan_id'],'confirmed':True}
        @contextmanager
        def splice_resolve(scope,check):
            assert scope['plan_id']==plan['plan_id']
            leases.append(scope['asset_id'])
            try:yield mapped[scope['asset_id']]
            finally:leases.remove(scope['asset_id'])
        service.resolve_scoped=splice_resolve
        allowed['value']=False
        assert client.post(path+'/renders',headers=headers,json=body).status_code==403
        allowed['value']=True
        service.ephemeral=True
        response=client.post(path+'/renders',headers=headers,json=body)
        assert response.status_code==200,response.text
        job=wait(service,response.json()['job_id'])
        assert job['state']=='completed',job
        assert not leases
        output=service.output(job['job_id'],'video')
        subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(output),'-f','null','-'],check=True)
        service.release_temporary(job['job_id'])
        # Same source revision with changed bytes must fail before encoding.
        original=mapped[next(iter(mapped))]
        with original.open('ab') as stream:stream.write(b'changed')
        job=wait(service,client.post(path+'/renders',headers=headers,json=body).json()['job_id'])
        assert job['state']=='failed' and 'differs from verified' in job['error']
        assert not leases
        with native.r.db() as db:
            db.execute("UPDATE media_assets SET revision='stale' WHERE id=?",(next(iter(mapped)),))
        assert client.get(path+'/render-plan',headers=headers,params={'revision':saved['revision_id']}).status_code==409

def test_release_writer_contention_preserves_bytes_and_retries_idempotently(studio):
    native,composition,service,app,_,_=studio
    service.ephemeral=True
    key='e'*32
    path=service.root/key;path.mkdir()
    (path/'video.mp4').write_bytes(b'fixture')
    receipt=dict(job_id=key,revision=composition['revision_id'],state='completed',
                 artifact={'sha256':'a'*64},media_written=True,artifact_present=True,
                 playback_url='/fixture')
    service._save(receipt)
    with TestClient(app) as client:
        endpoint='/api/media/renders/'+key+'/release'
        headers={'x-test':'owner'}
        with native.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            response=client.post(endpoint,headers=headers)
            assert response.status_code==409,response.text
            assert (path/'video.mp4').is_file()
            raw=json.loads(db.execute('SELECT payload FROM render_jobs WHERE id=?',(key,)).fetchone()[0])
            assert raw['media_written'] and 'released_at' not in raw
        # Simulate a prior process which removed bytes but failed to save.
        (path/'video.mp4').unlink();path.rmdir()
        assert client.post(endpoint,headers=headers).status_code==200
        with native.r.db() as db:
            raw=json.loads(db.execute('SELECT payload FROM render_jobs WHERE id=?',(key,)).fetchone()[0])
        assert not raw['media_written'] and not raw['artifact_present']
        assert 'playback_url' not in raw and raw['artifact']==receipt['artifact']
        assert raw['released_at']>0
        assert client.post(endpoint,headers=headers).status_code==200
        with native.r.db() as db:
            again=json.loads(db.execute('SELECT payload FROM render_jobs WHERE id=?',(key,)).fetchone()[0])
        assert raw==again
