"""Native authorization, leases, revisions, inference persistence and compatible retrieval."""
import asyncio
import base64
import io
import json
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from bridge.inventory import Inventory
from bridge.assets import Runtime
from bridge.native_agents import NativeAgents, Discovery, Frames, VirtualClip, install

@pytest.fixture
def native(tmp_path,monkeypatch):
    r=Runtime(Inventory(tmp_path/'catalog.sqlite3'));n=NativeAgents(r);r.native=n
    monkeypatch.setenv('OLLAMA_MODEL','vision:local')
    monkeypatch.setenv('PHOTOS_VISION_PROFILE','container')
    monkeypatch.delenv('OLLAMA_QUERY_URL',raising=False)
    monkeypatch.delenv('VECTOR_INDEX',raising=False)
    def model(endpoint,body=None,**kwargs):
        if endpoint=='/api/tags':return {'models':[{'name':'vision:local','digest':'vision1'},{'name':'all-minilm:22m','digest':'text1'}]}
        if endpoint=='/api/chat':return {'message':{'content':json.dumps({'description':'A tool moves across a workbench','frames':[{'description':'A tool on a workbench'}]*3,'keywords':['tool'],'uncertainty':'Motion between samples unobserved'})}}
        if endpoint=='/api/embed':return {'embeddings':[[1.,0.]]*(len(body['input']) if isinstance(body['input'],list) else 1)}
        raise AssertionError(endpoint)
    monkeypatch.setattr(r,'ollama',model)
    monkeypatch.setattr(n,'embed_service',model)
    return n

def reference(rev='r1'):
    return Discovery(assets=[dict(local_identifier='local1',cloud_identifier='cloud1',revision=rev,filename='clip.mov',duration=10,width=1920,height=1080)])

def frames():
    output=io.BytesIO();Image.new('RGB',(640,360),'blue').save(output,format='JPEG')
    jpeg=base64.b64encode(output.getvalue()).decode()
    return Frames(revision='r1',frames=[dict(requested_seconds=t,actual_seconds=t,jpeg=jpeg) for t in [1.4,5,8.4]],sampling_seconds=1,native_peak_memory_bytes=90000000)

def test_scoped_token_cannot_pair_or_read_operator_data(native):
    app=FastAPI()
    def operator(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native,operator)
    with TestClient(app) as c:
        assert c.post('/api/media/agents/pair',json={'name':'Mac'}).status_code==401
        pair=c.post('/api/media/agents/pair',json={'name':'Mac'},headers={'x-owner':'yes'}).json()
        auth={'authorization':'Bearer '+pair['token']}
        assert c.get('/api/media/agents',headers=auth).status_code==401
        assert c.post('/api/media/agent/discover',headers=auth,json=reference().model_dump()).status_code==200
        assert c.post('/api/media/agent/discover',json=reference().model_dump()).status_code==401
        assert c.delete('/api/media/agents/'+pair['agent_id'],headers={'x-owner':'yes'}).status_code==200
        assert c.post('/api/media/agent/claim',headers=auth).status_code==401

def test_studio_fuses_visual_ranks_without_bypassing_agent_scope(native,monkeypatch):
    owner=native.pair('Mac')['agent_id'];other=native.pair('Other')['agent_id']
    own=native.discover(owner,reference())['assets'][0]['asset_id']
    ref=reference().model_dump();ref['assets'][0].update(local_identifier='other',cloud_identifier='other')
    foreign=native.discover(other,Discovery.model_validate(ref))['assets'][0]['asset_id']
    def hit(asset):return {'node_id':'asset:'+asset,'asset_id':asset,'revision':'r1','signals':{'semantic':.8}}
    monkeypatch.setattr(native,'search',lambda *a,**k:{'matches':[hit(own)],'space':{'dimensions':384},'metrics':{},'degraded_reason':None})
    monkeypatch.setattr(native.perception,'search_available',lambda *a,**k:{'matches':[hit(foreign),hit(own)],'space':{'dimensions':256},'metrics':{},'degraded_reason':None})
    result=native.studio_search(owner,'workshop')
    assert len(result['matches'])==1
    item=result['matches'][0]
    assert item['localIdentifier']=='local1' and set(item['routes'])=={'text','visual'}
    assert item['score']==pytest.approx(1/61+1/62)
    assert result['routes']['text']['space']['dimensions']==384
    assert result['routes']['visual']['space']['dimensions']==256
    assert not result['degraded']
    monkeypatch.setattr(native.perception,'search_available',lambda *a,**k:(_ for _ in ()).throw(TimeoutError()))
    fallback=native.studio_search(owner,'workshop')
    assert fallback['degraded'] and len(fallback['matches'])==1
    assert set(fallback['matches'][0]['routes'])=={'text'}


def test_studio_visual_route_defers_when_encoder_busy(native,monkeypatch):
    import time
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    hit={'node_id':'asset:'+asset,'asset_id':asset,'revision':'r1','signals':{}}
    monkeypatch.setattr(native,'search',lambda *a,**k:{'matches':[hit],'space':{'dimensions':384},'metrics':{},'degraded_reason':None})
    monkeypatch.setattr(native.perception,'_call',lambda *a,**k:pytest.fail('busy encoder must not receive a query'))
    with native.perception.encoder_admission.acquire():
        began=time.monotonic();result=native.studio_search(owner,'tool')
        assert time.monotonic()-began<1
    assert result['degraded'] and len(result['matches'])==1


def test_studio_search_uses_existing_index_and_enforces_agent_scope(native,monkeypatch):
    monkeypatch.setattr(native.perception,'search_available',lambda *a,**k:(_ for _ in ()).throw(TimeoutError()))
    owner=native.pair('Mac')
    other=native.pair('Other')
    asset=native.discover(owner['agent_id'],reference())['assets'][0]['asset_id']
    different=reference().model_dump()
    different['assets'][0].update(local_identifier='other-local',cloud_identifier='other-cloud',filename='clip-private.mov')
    native.discover(other['agent_id'],Discovery.model_validate(different))
    async def run():
        job=await native.analyze(asset)
        assert native.claim(owner['agent_id'])['job']['key']==job['key']
        native.accept(owner['agent_id'],job['key'],frames())
        await asyncio.gather(*native.r.tasks)
    asyncio.run(run())
    app=FastAPI()
    def operator(req):raise HTTPException(401)
    install(app,native,operator)
    path='/api/media/agent/intelligence/v1/search'
    auth={'authorization':'Bearer '+owner['token']}
    other_auth={'authorization':'Bearer '+other['token']}
    with TestClient(app) as c:
        assert c.post(path,json={'query':'tool'}).status_code==401
        response=c.post(path,headers=auth,json={'query':'tool','level':'L3'})
        assert response.status_code==200
        assert response.headers['cache-control']=='private, no-store'
        hits=response.json()['matches']
        assert hits and all(x['localIdentifier']=='local1' and x['revision']=='r1' and x['level']=='L3' for x in hits)
        assert c.post(path,headers=other_auth,json={'query':'tool','level':'L3'}).json()['matches']==[]
        assert c.get('/api/media/search',headers=auth,params={'query':'tool'}).status_code==401
        assert c.post(path,headers=auth,json={'query':'clip','agent_id':other['agent_id']}).status_code==422
        native.discover(owner['agent_id'],reference('r2'))
        assert c.post(path,headers=auth,json={'query':'tool','level':'L3'}).json()['matches']==[]
        with native.r.db() as db:db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(owner['agent_id'],))
        assert c.post(path,headers=auth,json={'query':'tool'}).status_code==401


def test_atomic_claim_real_frame_contract_and_persistent_knowledge(native):
    pair=native.pair('Mac');agent=pair['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    async def run():
        jobs=await asyncio.gather(*(native.analyze(asset) for _ in range(8)))
        key=jobs[0]['key'];assert len({j['key'] for j in jobs})==1
        assert native.claim('other')['job'] is None
        assert native.claim(agent)['job']['key']==key
        assert native.claim(agent)['job'] is None
        batch=frames();native.accept(agent,key,batch)
        with pytest.raises(ValueError):native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        job=native.r.job(key)
        assert job['state']=='completed' and job['result']['retrieval']['state']=='indexed'
        assert len(native.r.observations.list(asset))==4
        assert 'jpeg' not in json.dumps(job['result']).replace('jpeg_bytes','')
        assert (await native.analyze(asset))['key']==key
        assert native.search('workshop equipment')['matches'][0]['asset_id']==asset
        clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=2,end=7,name='select'))
        assert not clip['media_written'] and not clip['production_approved']
        native.discover(agent,reference('r2'))
        assert all(m['observation']['coverage']=='metadata_only' for m in native.search('workshop equipment')['matches'])
        assert len(native.r.observations.list(asset))==4
        with pytest.raises(ValueError):native.clip(VirtualClip(asset_id=asset,revision='r1',start=2,end=7,name='stale'))
    asyncio.run(run())

def test_reject_payload_revision_and_cancelled_work(native):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    async def run():
        key=(await native.analyze(asset))['key'];native.claim(agent)
        batch=frames();batch.frames[0].jpeg=base64.b64encode(b'not JPEG').decode()
        with pytest.raises(ValueError):native.accept(agent,key,batch)
        assert native.r.job(key)['state']=='sampling'
        batch=frames();batch.frames.reverse()
        with pytest.raises(ValueError):native.accept(agent,key,batch)
        native.fail(key,'cancelled','Cancelled')
        with pytest.raises(ValueError):native.accept(agent,key,frames())
        assert native.r.job(key)['state']=='cancelled'
    asyncio.run(run())

def test_embedding_spaces_are_not_interchangeable(native):
    for v in ([0,0],[float('nan'),1],[float('inf'),0]):
        with pytest.raises(ValueError):native.normalized(v)
    assert native.normalized([3,4])==[.6,.8]
    assert native.search('any')['matches']==[]


def test_local_inference_profile_is_explicit(native):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    async def run():
        with pytest.raises(ValueError):await native.analyze(asset,'https://arbitrary.invalid')
    asyncio.run(run())


def test_cancel_does_not_admit_another_transient_batch(native):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    async def run():
        key=(await native.analyze(asset))['key'];native.claim(agent)
        native.accept(agent,key,frames())
        native.fail(key,'cancelled','Cancelled')
        assert native.claim(agent)['job'] is None
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(key)['state']=='cancelled'
        assert native.r.observations.list(asset)==[]
        assert not native.inflight
    asyncio.run(run())


def test_hybrid_lexical_search_works_when_models_are_offline(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    def unavailable(*args,**kwargs):raise OSError('Offline')
    monkeypatch.setattr(native,'embed_service',unavailable)
    result=native.search('clip')
    assert result['matches'][0]['asset_id']==asset
    assert result['degraded_reason'] and result['space'] is None
    assert native.search('clip',level='L3')['matches']==[]
    assert native.search('clip',provider='another')['matches']==[]


def test_query_cache_is_model_scoped_and_reuses_embedding(native):
    calls=[]
    def embed(text):calls.append(text);return [1.,0.]
    r=native.retrieval
    assert not r.query_vector('digest1','Breakfast',embed)[1]
    assert r.query_vector('digest1',' breakfast ',embed)[1]
    assert not r.query_vector('digest2','breakfast',embed)[1]
    assert len(calls)==2


def test_operator_context_reindexes_without_vision_and_respects_privacy(native,monkeypatch):
    from bridge.curation import Context
    agent=native.pair('Mac')['agent_id'];a=native.discover(agent,reference())['assets'][0];asset=a['asset_id']
    assert native.retrieval.can_access(asset,'personal_mcp')
    original=native.r.ollama;calls=[]
    def measured(endpoint,body=None):calls.append(endpoint);return original(endpoint,body)
    monkeypatch.setattr(native.r,'ollama',measured)
    body=Context(revision='r1',confirmed=True,visibility='personal',facts=[{'kind':'subjects','value':'Three people'},{'kind':'location','value':'Cafe'}])
    result=native.curation.confirm(asset,body)
    assert native.curation.confirm(asset,body)['context_id']==result['context_id']
    async def run():
        task=asyncio.create_task(native.curation.run())
        try:
            for _ in range(30):
                if native.curation.get(result['context_id'])['state']=='indexed':break
                await asyncio.sleep(.02)
            assert native.curation.get(result['context_id'])['state']=='indexed'
        finally:
            task.cancel();await asyncio.gather(task,return_exceptions=True)
    asyncio.run(run())
    assert '/api/chat' not in calls and '/api/embed' in calls
    assert native.search('cafe',audience='personal_mcp')['matches']
    assert all(o['epistemic_state']=='operator_confirmed' for o in native.r.observations.list(asset))
    native.retrieval.set_scope(asset,'private')
    assert native.search('cafe',audience='personal_mcp')['matches']==[]
    assert native.search('cafe')['matches']
    assert not native.retrieval.scope(asset)['publishing_allowed']


def test_context_corrections_supersede_old_fields_and_can_revert(native):
    from bridge.curation import Context
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    def correct(value):return native.curation.confirm(asset,Context(revision='r1',confirmed=True,facts=[{'kind':'activity','value':value}]))
    a=correct('Walking');b=correct('Running');c=correct('Walking')
    assert len({a['context_id'],b['context_id'],c['context_id']})==3
    assert correct('Walking')['context_id']==c['context_id']
    active=native.curation.list(asset)['contexts']
    assert len(active)==1 and active[0]['report']['observations'][0]['value']=='activity: Walking'
    # A late background job cannot resurrect a superseded fact into retrieval.
    native.retrieval.upsert_observations(a['report'],a['context_id'])
    with native.r.db() as db:assert not db.execute('SELECT 1 FROM retrieval_records WHERE id=?',(a['context_id']+':0',)).fetchone()


def test_model_proposal_is_never_an_operator_attestation(native):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    proposal=native.curation.propose(asset,'r1',[{'kind':'activity','value':'Walking'}])
    assert proposal['operator_confirmation_required'] and not native.r.observations.list(asset)


def test_governor_admits_bounded_background_work_during_continuous_search():
    from bridge.retrieval import ResourceGovernor,ResourcePolicy
    clock=[10.]
    governor=ResourceGovernor(ResourcePolicy(background_max_wait_seconds=2),clock=lambda:clock[0])
    governor.background_started()
    with governor.interactive():
        assert not governor.background_allowed()
        clock[0]+=2.01
        assert governor.background_allowed()
        assert governor.batch_limit()<=32
        governor.background_started()
        assert not governor.background_allowed()


def test_context_removal_keeps_history_and_allows_explicit_restore(native):
    from bridge.curation import Context
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    body=Context(revision='r1',confirmed=True,facts=[{'kind':'location','value':'Cafe: upstairs'}])
    first=native.curation.confirm(asset,body)
    assert first['report']['facts'][0]['value']=='Cafe: upstairs'
    assert native.curation.remove(asset,'r1','location')['history_preserved']
    assert native.curation.list(asset)['contexts']==[]
    assert native.curation.get(first['context_id'])['report']['facts'][0]['value']=='Cafe: upstairs'
    restored=native.curation.confirm(asset,body)
    assert restored['context_id']!=first['context_id']
    assert native.curation.list(asset)['contexts'][0]['report']['facts'][0]['value']=='Cafe: upstairs'


def test_discovery_pages_replay_resume_and_include_image_metadata(native):
    agent=native.pair('Mac')['agent_id']
    def page(offset,count,total,complete=False):
        assets=[dict(local_identifier=f'local-{i}',cloud_identifier=f'cloud-{i}',revision='r1',filename=f'asset-{i}',duration=10,width=1920,height=1080) for i in range(offset,offset+count)]
        return Discovery(assets=assets,scan_id='snapshot1',offset=offset,scanned_count=count,total=total,complete=complete)
    first=page(0,100,201)
    native.discover(agent,first);native.discover(agent,first)
    assert native.index_status()['discovered_assets']==100
    # New runtime resumes persisted acknowledgement, with no media reads or inference.
    resumed=NativeAgents(native.r);native.r.native=resumed
    assert resumed.discover(agent,page(100,100,201))['next_offset']==200
    image=dict(local_identifier='image',cloud_identifier='image',revision='r1',filename='portrait.jpg',media_type='image',duration=0,width=2160,height=3840)
    last=resumed.discover(agent,Discovery(assets=[image],scan_id='snapshot1',offset=200,scanned_count=1,total=201,complete=True))
    status=resumed.index_status()
    assert status['discovered_assets']==201 and status['discovery'][0]['complete']
    geometry=native.r.get(last['assets'][0]['asset_id'])['geometry']
    assert geometry['orientation']=='portrait' and (geometry['aspect_numerator'],geometry['aspect_denominator'])==(9,16)
    async def run():
        with pytest.raises(ValueError,match='Image discovered'):await resumed.analyze(last['assets'][0]['asset_id'])
    asyncio.run(run())
    with pytest.raises(ValueError):resumed.discover(agent,page(300,1,301,True))


def test_progressive_indexing_is_opt_in_resumes_and_preserves_results(native):
    from bridge.progressive import IndexingPolicy,ProgressiveIndexing
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    import time
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    async def run():
        await native.indexer.step()
        assert native.indexer.status()['states']=={}
        native.indexer.configure(IndexingPolicy(enabled=True,asset_ids=[asset],mode='understanding'))
        await native.indexer.step()
        claim=native.claim(agent);assert claim['job']
        key=claim['job']['key'];native.accept(agent,key,frames())
        await asyncio.gather(*native.r.tasks)
        # A replacement scheduler uses persisted job/analysis state, without new vision work.
        resumed=ProgressiveIndexing(native)
        await resumed.step()
        assert resumed.status()['states']=={'indexed':1}
        with native.r.db() as db:assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==1
        resumed.configure(IndexingPolicy(enabled=False))
        native.discover(agent,reference('r2'));await resumed.step()
        assert resumed.status()['states']=={} # old revision is stale, not silently rebased
        with native.r.db() as db:assert db.execute('SELECT state FROM indexing_progress').fetchone()[0]=='stale'
    asyncio.run(run())


def test_progressive_retries_are_bounded(native,monkeypatch):
    from bridge.progressive import IndexingPolicy
    import time
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    calls=[]
    async def unavailable(*args,**kwargs):calls.append(args);raise OSError('Model offline')
    monkeypatch.setattr(native,'analyze',unavailable)
    native.indexer.configure(IndexingPolicy(enabled=True,mode='understanding'))
    async def run():
        for _ in range(5):
            await native.indexer.step()
            with native.r.db() as db:db.execute('UPDATE indexing_progress SET next_attempt=0')
        assert len(calls)==3
        assert native.indexer.status()['states']=={'failed':1}
    asyncio.run(run())


def test_recipe_revisions_pin_selection_and_require_explicit_framing(native):
    from bridge.production import Recipe,Output
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1.25,end=7.5,name='select'))
    body=Recipe(clip_id=clip['clip_id'],name='Stock select')
    first=native.production.create(body)
    assert native.production.create(body)['revision_id']==first['revision_id']
    assert first['content']['interval']=={'start':1250000,'end':7500000,'rate':1000000}
    assert first['preview']['duration_seconds']==6.25 and not first['render_authorized']
    with pytest.raises(ValueError,match='aspect'):native.production.create(body.model_copy(update={'output':Output(width=1080,height=1920)}))
    with pytest.raises(ValueError):Output(width=1080,height=1920,fit='crop')
    changed=body.model_copy(update={'recipe_id':first['recipe_id'],'expected_revision':first['revision_id'],'remove_audio':True,'output':Output(width=1080,height=1920,fit='crop',crop_confirmed=True)})
    second=native.production.create(changed)
    assert second['parent_revision_id']==first['revision_id']
    assert second['content']['operations']==[{'operation':'remove_audio'}]
    assert not native.production.get(first['revision_id'])['content']['operations']
    with pytest.raises(ValueError,match='changed'):native.production.create(changed)
    native.discover(agent,reference('r2'))
    assert native.production.get(first['revision_id'])['source_stale']
    with pytest.raises(ValueError,match='stale'):native.production.create(body)


def test_indexing_and_recipe_endpoints_require_operator(native):
    from bridge.progressive import install as install_indexing
    from bridge.production import install as install_production
    app=FastAPI()
    def operator(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_indexing(app,native.indexer,operator)
    install_production(app,native.production,operator)
    with TestClient(app) as client:
        assert client.post('/api/media/index/policy',json={'enabled':True}).status_code==401
        assert client.get('/api/media/recipes').status_code==401
        assert client.post('/api/media/recipes',json={'clip_id':'test','name':'test'}).status_code==401
        assert client.get('/api/media/recipes/missing').status_code==401
        assert client.get('/api/media/recipes',headers={'x-owner':'yes'}).json()=={'recipes':[]}


def test_orientation_filters_use_indexed_source_geometry(native):
    agent=native.pair('Mac')['agent_id']
    landscape=reference().assets[0].model_dump()
    portrait={**landscape,'local_identifier':'portrait','cloud_identifier':'portrait','width':2160,'height':3840}
    records=native.discover(agent,Discovery(assets=[landscape,portrait]))['assets']
    land_id,portrait_id=[r['asset_id'] for r in records]
    assert {r['asset_id'] for r in native.search('clip',orientation='portrait')['matches']}=={portrait_id}
    assert {r['asset_id'] for r in native.search('clip',orientation='landscape')['matches']}=={land_id}
    assert native.search('clip',orientation='square')['matches']==[]
    native.retrieval.set_scope(portrait_id,'personal')
    assert native.search('clip',orientation='portrait',audience='personal_mcp')['matches']
    native.retrieval.set_scope(portrait_id,'private')
    assert native.search('clip',orientation='portrait',audience='personal_mcp')['matches']==[]
    with pytest.raises(ValueError):native.search('clip',orientation='rotate-anything')


def test_direct_perception_indexes_frames_without_qwen(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    space={'model':'visual-local','revision':'pinned1','runtime':'fixture','dimensions':2,'normalization':'l2','modality':'shared_text_visual'}
    calls=[]
    def encoder(path,body=None):
        calls.append(path)
        if path=='/space':return space
        return {'space':space,'vectors':[[1.,0.]]*(len(body['frames']) if path=='/images' else 1)}
    monkeypatch.setattr(native.perception,'call',encoder)
    def no_vision(*args):raise AssertionError('Qwen must not run')
    monkeypatch.setattr(native,'vision',no_vision)
    async def run():
        job=await native.analyze(asset,purpose='perception');key=job['key']
        native.claim(agent);native.accept(agent,key,frames());await asyncio.gather(*native.r.tasks)
        result=native.r.job(key)
        assert result['state']=='completed' and result['result']['qwen_invoked'] is False
        assert result['result']['concept_tags']['state']=='candidate_tags_indexed'
        assert result['result']['concept_tags']['vectors']==3
        assert (await native.analyze(asset,purpose='perception'))['key']==key
        assert native.r.observations.list(asset)==[]
        assert native.perception.search('tool')['matches'][0]['asset_id']==asset
        assert native.perception.search('tool',audience='personal_mcp')['matches']
        native.retrieval.set_scope(asset,'private')
        assert native.perception.search('tool',audience='personal_mcp')['matches']==[]
        assert native.index_status()['capabilities']['perceptually_indexed']==1
        with native.r.db() as db:
            payloads=[json.loads(row[0]) for row in db.execute('SELECT payload FROM retrieval_records WHERE vector IS NOT NULL')]
        assert len(payloads)==3 and all('jpeg' not in json.dumps(p) for p in payloads)
    asyncio.run(run())
    assert calls.count('/images')==1


def test_image_perception_uses_one_local_representation(native,monkeypatch):
    agent=native.pair('Mac')['agent_id']
    image=dict(local_identifier='still',cloud_identifier='still',revision='image1',filename='still.jpg',media_type='image',duration=0,width=1080,height=1920)
    asset=native.discover(agent,Discovery(assets=[image]))['assets'][0]['asset_id']
    space={'model':'visual-local','revision':'v1','runtime':'fixture','dimensions':2,'modality':'shared_text_visual'}
    def encoder(path,body=None):return space if path=='/space' else {'space':space,'vectors':[[1.,0.]]}
    monkeypatch.setattr(native.perception,'call',encoder)
    async def run():
        job=await native.analyze(asset,purpose='perception');claim=native.claim(agent)['job']
        assert claim['sampling']['network_access'] is False and claim['sampling']['fractions']==[0]
        batch=frames();batch.revision='image1';batch.frames=batch.frames[:1]
        batch.frames[0].requested_seconds=0;batch.frames[0].actual_seconds=0
        native.accept(agent,job['key'],batch);await asyncio.gather(*native.r.tasks)
        assert native.r.job(job['key'])['state']=='completed'
        assert native.perception.search('a photograph')['matches'][0]['asset_id']==asset
    asyncio.run(run())


def test_native_library_page_context_is_agent_and_revision_scoped(native):
    app=FastAPI()
    def deny_operator(req):
        raise HTTPException(401)
    install(app,native,deny_operator)
    owner=native.pair('Mac')
    other=native.pair('Other Mac')
    asset=native.discover(owner['agent_id'],reference())['assets'][0]['asset_id']
    async def run():
        key=(await native.analyze(asset))['key']
        assert native.claim(owner['agent_id'])['job']['key']==key
        native.accept(owner['agent_id'],key,frames())
        await asyncio.gather(*native.r.tasks)
        assert native.r.job(key)['state']=='completed'
    asyncio.run(run())
    # Even another agent with the same cloud asset may not read the first agent's analysis.
    native.discover(other['agent_id'],reference())
    request={'assets':[{'local_identifier':'local1','revision':'r1'}]}
    owner_auth={'Authorization':'Bearer '+owner['token']}
    other_auth={'Authorization':'Bearer '+other['token']}
    with TestClient(app) as c:
        path='/api/media/agent/inspect'
        assert c.post(path,json=request).status_code==401
        response=c.post(path,json=request,headers=owner_auth)
        assert response.status_code==200
        assert response.headers['cache-control']=='private, no-store'
        row=response.json()['assets'][0]
        assert row['asset_id']==asset
        assert row['understanding_state']=='completed'
        assert row['description']=='A tool moves across a workbench'
        assert 'observations' not in row and 'vector' not in row
        other_row=c.post(path,json=request,headers=other_auth).json()['assets'][0]
        assert 'description' not in other_row and other_row['understanding_state']=='paused'
        assert c.post(path,json={'assets':request['assets']*51},headers=owner_auth).status_code==422
        native.discover(owner['agent_id'],reference('r2'))
        stale=c.post(path,json=request,headers=owner_auth).json()['assets'][0]
        assert 'asset_id' not in stale and 'description' not in stale
        with native.r.db() as db:
            db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(owner['agent_id'],))
        assert c.post(path,json=request,headers=owner_auth).status_code==401


def test_inspect_recovers_existing_current_revision_retrieval_without_rerunning_inference(native):
    """The native page can project previously indexed evidence without a completed job payload."""
    from bridge.native_agents import InspectPage
    owner=native.pair('Mac')
    other=native.pair('Other Mac')
    asset=native.discover(owner['agent_id'],reference())['assets'][0]['asset_id']
    key=asyncio.run(native.analyze(asset))['key']
    evidence={
        'analysis_key':key,'asset_id':asset,'content_revision':'r1',
        'value':'Existing indexed description','coverage':'sampled_frames',
        'epistemic_state':'inferred','level':'L0',
        'predicate':'sampled_video_description','representation':'fast','representation_revision':'r1',
        'start_seconds':1,'end_seconds':2,'producer':'fixture:model','evidence_ids':['sha256:'+'a'*64]
    }
    # Synthetic persisted evidence, not a model or Photos invocation.
    with native.r.db() as db:
        db.execute('''INSERT INTO retrieval_records
            (id,asset_id,revision,space,level,provider,payload,vector,synced)
            VALUES(?,?,?,?,?,?,?,?,0)''',
            ('existing:evidence',asset,'r1','','L0','apple_photos',json.dumps(evidence),None))
    request=InspectPage(assets=[{'local_identifier':'local1','revision':'r1'}])
    matched=native.inspect_page(owner['agent_id'],request)['assets'][0]
    assert matched['description']=='Existing indexed description'
    assert matched['semantic_source']=='persisted_current_revision_observation'
    assert 'observations' not in matched and 'vector' not in matched
    # This agent did not produce or own the source. No cross-agent exposure.
    assert 'description' not in native.inspect_page(other['agent_id'],request)['assets'][0]
    native.discover(owner['agent_id'],reference('r2'))
    assert 'description' not in native.inspect_page(owner['agent_id'],request)['assets'][0]


def test_perception_scheduler_uses_encoder_and_includes_images(native,monkeypatch):
    from bridge.progressive import IndexingPolicy
    import time
    agent=native.pair('Mac')['agent_id']
    image=dict(local_identifier='scheduler-image',revision='img1',filename='photo.jpg',media_type='image',duration=0,width=100,height=100)
    asset=native.discover(agent,Discovery(assets=[image]))['assets'][0]['asset_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    space={'model':'visual','revision':'v1','dimensions':256}
    monkeypatch.setattr(native.perception,'call',lambda path:space)
    calls=[]
    async def enqueue(asset_id,**kwargs):calls.append((asset_id,kwargs));return {'key':'test-key','state':'queued'}
    monkeypatch.setattr(native,'analyze',enqueue)
    native.indexer.configure(IndexingPolicy(enabled=True,asset_ids=[asset]))
    asyncio.run(native.indexer.step())
    assert calls==[(asset,{'purpose':'perception','expected_revision':'img1'})]
    assert native.indexer.status()['stage']=='direct_visual_indexing'


def test_scheduler_defers_screen_media_but_keeps_unknown_eligible(native,monkeypatch):
    from bridge.progressive import IndexingPolicy
    import time
    agent=native.pair('Mac')['agent_id']
    assets=[]
    for kind in ['screenshot','screen_recording','unknown']:
        assets.append(dict(local_identifier=kind,revision='r1',filename=kind,media_type='image',duration=0,width=100,height=100,capture_kind=kind,classification_evidence={'provider':'fixture'}))
    registered=native.discover(agent,Discovery(assets=assets))['assets']
    unknown=registered[-1]['asset_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    monkeypatch.setattr(native.perception,'call',lambda path:{'model':'visual','revision':'v1','dimensions':256})
    calls=[]
    async def enqueue(asset_id,**kwargs):calls.append(asset_id);return {'key':'test-key','state':'queued'}
    monkeypatch.setattr(native,'analyze',enqueue)
    native.indexer.configure(IndexingPolicy(enabled=True,include_images=True))
    asyncio.run(native.indexer.step())
    assert calls==[unknown]
    assert native.indexer.status()['policy']['include_screen_media'] is False


def test_preview_quality_policy_preserves_actual_time_and_unknowns(native):
    from bridge.quality import measure_frames,proposed_interval
    evidence=measure_frames(frames().frames)
    assert [p['actual_seconds'] for p in evidence]==[1.4,5,8.4]
    assert all(p['edge_variance']==0 for p in evidence) # Solid frames are not sharpness evidence.
    assert proposed_interval(evidence,10) is None
    good=[{'actual_seconds':t,'edge_variance':30,'dark_clipping_fraction':0,'bright_clipping_fraction':0,'histogram_change':0} for t in [1.25,4.5,7.75]]
    assert proposed_interval(good,10)==(1.25,7.75)
    good[1]['histogram_change']=.8
    assert proposed_interval(good,10) is None


def test_quality_jobs_do_not_call_models_and_preview_is_revision_pinned(native,monkeypatch):
    import time
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    def no_model(*args,**kwargs):raise AssertionError('Quality must not invoke a model')
    monkeypatch.setattr(native,'vision',no_model)
    monkeypatch.setattr(native.perception,'call',no_model)
    async def run():
        job=await native.analyze(asset,purpose='quality');key=job['key']
        assert native.claim(agent)['job']['purpose']=='quality'
        native.accept(agent,key,frames());await asyncio.gather(*native.r.tasks)
        report=native.r.job(key)['result']
        assert report['qwen_invoked'] is False and 'continuous_shot_integrity' in report['unknown']
        assert (await native.analyze(asset,purpose='quality'))['key']==key
        clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1.25,end=7.75,name='Review'))
        preview=native.perception.quality.preview(clip['clip_id'])
        assert native.claim('other')['job'] is None
        claimed=native.claim(agent)['job']
        assert claimed['purpose']=='preview' and claimed['start']==1.25 and claimed['end']==7.75
        assert native.perception.quality.finish_preview(agent,preview['preview_id'],True)['state']=='ready'
        native.discover(agent,reference('r2'))
        with pytest.raises(ValueError):native.perception.quality.preview(clip['clip_id'])
    asyncio.run(run())


def test_quality_window_keeps_absolute_source_timestamps(native):
    agent=native.pair('Mac')['agent_id'];body=reference();body.assets[0].duration=100
    asset=native.discover(agent,body)['assets'][0]['asset_id']
    async def run():
        with pytest.raises(ValueError):await native.analyze(asset,purpose='quality',quality_start=30,quality_end=80)
        job=await native.analyze(asset,purpose='quality',quality_start=30,quality_end=50)
        claimed=native.claim(agent)['job'];assert claimed['sampling']['window_start']==30
        batch=frames()
        for frame,t in zip(batch.frames,[32.8,40,46.8]):frame.requested_seconds=t;frame.actual_seconds=t
        native.accept(agent,job['key'],batch);await asyncio.gather(*native.r.tasks)
        result=native.r.job(job['key'])['result']
        assert [p['actual_seconds'] for p in result['evidence']]==[32.8,40,46.8]
    asyncio.run(run())


def test_enrichment_requires_perception_and_is_rate_limited(native,monkeypatch):
    from bridge.progressive import IndexingPolicy
    import time
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True)
    calls=[]
    async def analyze(asset_id,**kwargs):calls.append(kwargs);return {'key':'semantic-key','state':'queued'}
    monkeypatch.setattr(native,'analyze',analyze)
    async def run():
        assert not await native.indexer.enrich(policy)
        with native.r.db() as db:db.execute('INSERT INTO media_analysis VALUES(?,?,?,?,?,?,?)',('visual',asset,'r1','completed',time.time(),json.dumps({'purpose':'direct_perception'}),None))
        assert await native.indexer.enrich(policy)
        assert calls==[{'purpose':'understanding','hydrate':True,'expected_revision':'r1'}]
        assert not await native.indexer.enrich(policy)
    asyncio.run(run())


def test_asset_level_semantics_do_not_fabricate_missing_frame_observations(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    original=native.r.ollama
    def model(endpoint,body=None,**kwargs):
        if endpoint=='/api/chat':return {'message':{'content':json.dumps({'description':'A tool on a workbench','keywords':['tool','workbench'],'uncertainty_explanation':'Actions between frames unverified'})}}
        return original(endpoint,body,**kwargs)
    monkeypatch.setattr(native.r,'ollama',model)
    async def run():
        job=await native.analyze(asset);native.claim(agent);native.accept(agent,job['key'],frames());await asyncio.gather(*native.r.tasks)
        result=native.r.job(job['key'])
        assert result['state']=='completed'
        assert result['result']['frame_observation_count']==0
        assert len(result['result']['observations'])==1 and result['result']['observations'][0]['level']=='L0'
        assert result['result']['uncertainty']=='Actions between frames unverified'
    asyncio.run(run())


def test_zero_shot_candidates_reuse_vectors_and_preserve_privacy(native,monkeypatch):
    from bridge.semantic_tags import VOCABULARY
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    space={'model':'visual','revision':'v1','runtime':'fixture','dimensions':2,'modality':'shared_text_visual'}
    calls=[]
    def encoder(path,body=None):
        calls.append(path)
        return space if path=='/space' else {'space':space,'vectors':[[1.,0.]]}
    monkeypatch.setattr(native.perception,'call',encoder)
    native.retrieval.upsert_many(json.dumps(space,sort_keys=True),[{'id':'visual-node','asset_id':asset,'revision':'r1','level':'L3','provider':'apple_photos','payload':{'value':'Visual evidence','level':'L3','start_seconds':2,'end_seconds':2,'coverage':'sampled_frames'},'vector':[1.,0.]}])
    first=native.tags.classify(persist=True)
    assert first['vectors_scored']==1 and first['media_accessed'] is False and first['qwen_invoked'] is False
    assert calls.count('/query')==len(VOCABULARY)
    assert native.tags.classify()['vocabulary_cache_hit']
    assert calls.count('/query')==len(VOCABULARY)
    native.retrieval.set_scope(asset,'private')
    assert native.search('candidate',audience='personal_mcp')['matches']==[]
    assert native.r.observations.list(asset)==[]


def test_dense_refinement_resumes_bounded_batches_without_models(native,monkeypatch):
    from bridge.quality import Quality
    from PIL import ImageDraw
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Promising'))
    def no_model(*args,**kwargs):raise AssertionError('No model for temporal refinement')
    monkeypatch.setattr(native,'vision',no_model);monkeypatch.setattr(native.perception,'call',no_model)
    async def run():
        quality=native.perception.quality;plan=quality.refine(clip['clip_id'])
        assert quality.refine(clip['clip_id'])['id']==plan['id']
        assert len(plan['windows'])==6 and plan['next_window']==0
        image=Image.new('RGB',(640,360),(180,180,180));draw=ImageDraw.Draw(image)
        for x in range(0,640,16):draw.rectangle((x,0,x+7,359),fill=(80,80,80))
        out=io.BytesIO();image.save(out,format='JPEG');jpeg=base64.b64encode(out.getvalue()).decode()
        for i in range(6):
            with native.r.db() as db:db.execute('UPDATE quality_refinements SET updated=0')
            assert await quality.advance()
            claim=native.claim(agent)['job'];assert len(claim['sampling']['fractions'])==3
            assert claim['sampling']['window_end']-claim['sampling']['window_start']<=1
            batch=frames()
            for frame,fraction in zip(batch.frames,claim['sampling']['fractions']):
                frame.requested_seconds=10*fraction;frame.actual_seconds=frame.requested_seconds;frame.jpeg=jpeg
            if i==0:batch.frames[0].actual_seconds=.8
            if i==5:batch.frames[-1].actual_seconds=7.2
            native.accept(agent,claim['key'],batch);await asyncio.gather(*native.r.tasks)
            # Reconstruct the quality facade as after restart; progress lives in SQLite.
            if i==2:quality=Quality(native.r);native.perception.quality=quality
        with native.r.db() as db:db.execute('UPDATE quality_refinements SET updated=0')
        await quality.advance();result=quality.refinement(plan['id'])
        assert result['state']=='completed' and result['summary']['samples']==16
        assert result['summary']['motion_pairs']==10
        assert result['summary']['max_sample_gap_seconds']<.4
        assert result['summary']['original_quality_validated'] is False
        assert result['refined_suggestion_id']
        refined=next(x for x in quality.suggestions()['suggestions'] if x['suggestion_id']==result['refined_suggestion_id'])
        assert 1<=refined['start']<refined['end']<=7
        with native.r.db() as db:
            saved=json.loads(db.execute('SELECT payload FROM virtual_clips WHERE id=?',(clip['clip_id'],)).fetchone()[0])
        assert saved['start']==1 and saved['end']==7 # Immutable operator interval retained.
        native.discover(agent,reference('r2'))
        with pytest.raises(ValueError):quality.refine(clip['clip_id'])
    asyncio.run(run())


def test_motion_proxy_preserves_sampling_and_texture_uncertainty():
    from bridge.quality import motion_cue
    flat=Image.new('L',(64,48),100)
    assert motion_cue(flat,flat,.3)['reason']=='insufficient_texture'
    assert motion_cue(flat,flat,3)['reason']=='sample_gap'
    assert motion_cue(flat,flat,0)['reason']=='sample_gap'


def test_motion_proxy_measures_translation_without_claiming_stability():
    from bridge.quality import motion_cue
    from PIL import ImageChops
    image=Image.new('L',(64,48));image.putdata([(x*17+y*23)%256 for y in range(48) for x in range(64)])
    result=motion_cue(image,ImageChops.offset(image,2,1),.3)
    assert result['translation_x_fraction']==2/64 and result['translation_y_fraction']==1/48
    assert result['residual_luma']==0 and result['camera_stability']=='unknown'


def test_refinement_api_requires_operator_and_stale_plan_stops(native):
    from bridge.quality import install as install_quality
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Review'))
    quality=native.perception.quality;plan=quality.refine(clip['clip_id'])
    app=FastAPI()
    def deny(req):raise HTTPException(401)
    install_quality(app,quality,deny)
    with TestClient(app) as client:
        assert client.post('/api/media/clips/'+clip['clip_id']+'/refine').status_code==401
        assert client.get('/api/media/quality-refinements/'+plan['id']).status_code==401
    native.discover(agent,reference('r2'))
    asyncio.run(quality.advance())
    assert quality.refinement(plan['id'])['state']=='stale'
    with native.r.db() as db:assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0


def test_opportunity_projection_reuses_recipe_and_enforces_commercial_scope(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Reviewed interval'))
    refinement={'state':'completed','refined_suggestion_id':'suggestion','summary':{'samples':21,'camera_stability':'unknown'}}
    monkeypatch.setattr(native.perception.quality,'refinement',lambda key:refinement)
    with native.r.db() as db:db.execute('INSERT INTO interval_suggestions VALUES(?,?,?,?,?)',('suggestion',asset,'r1',clip['clip_id'],json.dumps({'clip_id':clip['clip_id'],'asset_id':asset,'revision':'r1','start':1,'end':7})))
    production=native.production;first=production.propose_refinement('quality-result')
    assert production.propose_refinement('quality-result')==first
    assert len(production.opportunities()['opportunities'])==1
    native.retrieval.set_scope(asset,'commercial_candidate')
    assert len(production.propose_refinement('quality-result'))==2
    opportunities=production.opportunities()['opportunities'];assert len(opportunities)==2
    stock=next(x for x in opportunities if x['profile']=='blackbox_stock')
    recipe=production.get(stock['recipe_revision'])
    assert recipe['content']['operations']==[{'operation':'remove_audio'}]
    assert stock['metadata']['publication_keywords']==[] and stock['submission_ready'] is False
    assert stock['render_authorized'] is False and stock['media_written'] is False
    native.retrieval.set_scope(asset,'private')
    assert all(x['profile']=='personal' for x in production.opportunities()['opportunities'])
    native.discover(agent,reference('r2'))
    assert production.opportunities()['opportunities'][0]['source_stale']
    with pytest.raises(ValueError):production.propose_refinement('quality-result')


def test_storyboard_cache_is_bounded_and_expires(monkeypatch):
    from bridge.preview_cache import PreviewCache
    import bridge.preview_cache as module
    cache=PreviewCache();cache.limit=2_000_000
    batch=frames().frames;cache.put('asset','r1',batch)
    assert len(cache.get('asset','r1',0,10))==3
    assert cache.get('asset','r2',0,10)==[]
    assert cache.get('asset','r1',2,6)[0]['seconds']==5
    now=module.time.monotonic();monkeypatch.setattr(module.time,'monotonic',lambda:now+cache.ttl+1)
    assert cache.get('asset','r1',0,10)==[] and not cache.items


def test_storyboard_is_operator_only_and_revision_pinned(native):
    from bridge.quality import install as quality_install
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=9,name='Review'))
    native.perception.previews.put(asset,'r1',frames().frames)
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    quality_install(app,native.perception.quality,auth)
    path='/api/media/clips/'+clip['clip_id']+'/storyboard'
    with TestClient(app) as client:
        assert client.get(path).status_code==401
        response=client.get(path,headers={'x-owner':'yes'})
        assert len(response.json()['frames'])==3 and response.headers['cache-control']=='no-store'
        assert response.json()['continuous_video'] is False
        native.discover(agent,reference('r2'))
        assert client.get(path,headers={'x-owner':'yes'}).status_code==409


def test_default_scheduler_video_only_and_context_states(native,monkeypatch):
    from bridge.progressive import IndexingPolicy
    from bridge.native_agents import InspectPage
    import time
    agent=native.pair('Mac')['agent_id']
    base=dict(revision='r1',width=100,height=100,capture_kind='unknown')
    records=native.discover(agent,Discovery(assets=[
        dict(base,local_identifier='still',filename='still.jpg',media_type='image',duration=0),
        dict(base,local_identifier='video',filename='video.mov',duration=10),
        dict(base,local_identifier='screen',filename='screen.mov',duration=10,capture_kind='screen_recording'),
    ]))['assets']
    with native.r.db() as db:db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
    monkeypatch.setattr(native.perception,'call',lambda path:{'model':'visual','revision':'v1','dimensions':256})
    calls=[]
    async def enqueue(asset_id,**kwargs):calls.append(asset_id);return {'key':'test-key','state':'queued'}
    monkeypatch.setattr(native,'analyze',enqueue)
    native.indexer.configure(IndexingPolicy(enabled=True))
    asyncio.run(native.indexer.step())
    assert calls==[records[1]['asset_id']]
    assert native.indexer.status()['eligible_asset_count']==1
    rows=native.inspect_page(agent,InspectPage(assets=[
        dict(local_identifier=local,revision='r1') for local in ('still','video','screen')
    ]))['assets']
    assert [r['perception_state'] for r in rows]==['still image deferred','eligible','deferred screen media']
    assert rows[1]['understanding_state']=='deep reasoning off'
    assert 'description' not in rows[1]


def test_delta_preserves_baseline_and_historical_catalog(native):
    agent=native.pair('Mac')['agent_id']
    other=native.pair('Other')['agent_id']
    base=reference()
    item=base.assets[0]
    result=native.discover(agent,Discovery(assets=[item],scan_id='baseline',offset=0,scanned_count=1,total=1,complete=True))
    asset=result['assets'][0]['asset_id']
    native.discover(other,base)
    before=native.discovery_status(agent)
    update=reference('r2').assets[0]
    with pytest.raises(ValueError):
        native.discover(agent,Discovery(assets=[update],baseline_scan_id='wrong'))
    native.discover(agent,Discovery(assets=[update],baseline_scan_id='baseline'))
    assert native.r.get(asset)['revision']=='r2'
    assert {k:v for k,v in native.discovery_status(agent).items() if k!='eligible_asset_count'}=={k:v for k,v in before.items() if k!='eligible_asset_count'}
    removed=Discovery(assets=[],baseline_scan_id='baseline',removed_local_identifiers=['local1'])
    native.discover(agent,removed);native.discover(agent,removed)
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM native_assets WHERE asset_id=? AND agent_id=?',(asset,agent)).fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM native_assets WHERE asset_id=? AND agent_id=?',(asset,other)).fetchone()[0]==1
    assert native.r.get(asset)['revision']=='r2'
    assert {k:v for k,v in native.discovery_status(agent).items() if k!='eligible_asset_count'}=={k:v for k,v in before.items() if k!='eligible_asset_count'}


def test_unchanged_discovery_reuses_metadata_and_filename_update_keeps_revision(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];calls=[]
    monkeypatch.setattr(native.retrieval,'upsert_metadata',lambda asset:calls.append(asset['asset_id']))
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    native.discover(agent,reference());assert calls==[asset]
    renamed=reference();renamed.assets[0].filename='New title.mov'
    native.discover(agent,renamed);assert calls==[asset,asset]
    assert native.r.get(asset)['revision']=='r1'


def test_concept_backfill_reuses_existing_vectors_and_finishes(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    space={'model':'visual','revision':'v1','runtime':'fixture','dimensions':2,'modality':'shared_text_visual'}
    calls=[]
    def encoder(path,body=None):
        calls.append(path);return space if path=='/space' else {'space':space,'vectors':[[1.,0.]]}
    monkeypatch.setattr(native.perception,'call',encoder)
    native.retrieval.upsert_many(json.dumps(space,sort_keys=True),[{'id':'backfill-node','asset_id':asset,'revision':'r1','level':'L3','provider':'apple_photos','payload':{'value':'Visual evidence','level':'L3','start_seconds':2,'end_seconds':2},'vector':[1.,0.]}])
    assert native.tags.backfill() is True
    count=len(calls);assert native.tags.backfill() is False and len(calls)==count
    assert '/images' not in calls and native.r.observations.list(asset)==[]


def test_semantic_mixed_evidence_isolation_and_repair(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    space={'model':'visual','revision':'v1','runtime':'fixture','dimensions':2,'modality':'shared_text_visual'}
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:
        space if path=='/space' else {'space':space,'vectors':[[1.,0.]]})
    cases=[
        ('legacy','L0',{'value':'Poster','coverage':'poster_only'}),
        ('asset','L0',{'value':'Asset','level':'L0'}),
        ('temporal','L3',{'value':'Frame','level':'L3','start_seconds':2,'end_seconds':2}),
        ('partial','L2',{'value':'Broken','level':'L2','start_seconds':2}),
        ('reversed','L1',{'value':'Broken','level':'L1','start_seconds':3,'end_seconds':1}),
        ('missing','L3',{'value':'Broken','level':'L3'}),
    ]
    native.retrieval.upsert_many(json.dumps(space,sort_keys=True),[
        dict(id=k,asset_id=asset,revision='r1',level=level,provider='apple_photos',
             payload=payload,vector=[1.,0.]) for k,level,payload in cases])
    assert native.tags.backfill()
    with native.r.db() as db:
        rows={key:json.loads(payload) for key,payload in db.execute(
            "SELECT id,payload FROM retrieval_records WHERE id LIKE 'concepts:%'")}
        assert 'start_seconds' not in rows['concepts:legacy']
        assert 'end_seconds' not in rows['concepts:asset']
        assert rows['concepts:temporal']['start_seconds']==2
        assert {r[0] for r in db.execute('SELECT id FROM semantic_evidence_quarantine')}=={'partial','reversed','missing'}
        db.execute("UPDATE retrieval_records SET payload=? WHERE id='partial'",
                   (json.dumps({'value':'Repaired','level':'L2','start_seconds':1,'end_seconds':2}),))
    assert native.tags.backfill()
    assert not native.tags.backfill()


def test_concept_filter_abstains_and_rejects_distant_runners_up():
    from bridge.semantic_tags import select_candidates
    assert select_candidates([{'label':'software','cosine':.5},{'label':'food','cosine':.49}])==[]
    assert select_candidates([{'label':'software','cosine':.75},{'label':'food','cosine':.74}])==[] # Little separation from background.
    ranked=[{'label':'software','cosine':.8},{'label':'cooking','cosine':.7},{'label':'food','cosine':.4},{'label':'travel','cosine':.3}]
    chosen=select_candidates(ranked)
    assert [x['label'] for x in chosen]==['software'] and chosen[0]['category']=='object'


def test_browser_preview_samples_without_models_and_does_not_mark_indexed(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    def no_model(*args,**kwargs):raise AssertionError('Browser previews must not invoke models')
    monkeypatch.setattr(native.perception,'call',no_model);monkeypatch.setattr(native,'vision',no_model)
    async def run():
        job=await native.analyze(asset,purpose='perception',browser_only=True)
        assert (await native.analyze(asset,purpose='perception',browser_only=True))['key']==job['key']
        assert native.claim(agent)['job']['sampling']['browser_only']
        native.accept(agent,job['key'],frames());await asyncio.gather(*native.r.tasks)
        assert native.r.job(job['key'])['result']['purpose']=='browser_preview'
        assert len(native.perception.previews.get(asset,'r1',0,10))==3
        assert native.r.observations.list(asset)==[]
        assert native.index_status()['capabilities']['perceptually_indexed']==0
        native.perception.previews.items.clear()
        refreshed=await native.analyze(asset,purpose='perception',browser_only=True)
        assert refreshed['key']==job['key'] and refreshed['state']=='queued'
    asyncio.run(run())


def test_image_browser_preview_needs_no_embedding_encoder(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];body=reference();body.assets[0].media_type='image';body.assets[0].duration=0
    asset=native.discover(agent,body)['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda *args:(_ for _ in ()).throw(AssertionError('No encoder')))
    async def run():
        job=await native.analyze(asset,purpose='perception',browser_only=True)
        claimed=native.claim(agent)['job'];assert claimed['sampling']['network_access'] is False
        batch=frames();batch.frames=batch.frames[:1];batch.frames[0].actual_seconds=0;batch.frames[0].requested_seconds=0
        native.accept(agent,job['key'],batch);await asyncio.gather(*native.r.tasks)
        assert native.r.job(job['key'])['state']=='completed'
        assert len(native.perception.previews.get(asset,'r1',0,0))==1
    asyncio.run(run())


def test_asset_preview_api_is_private_and_revision_checked(native):
    from bridge.perception import install as install_perception
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    native.perception.previews.put(asset,'r1',frames().frames)
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_perception(app,native.perception,auth)
    path='/api/assets/'+asset+'/preview-frames?revision=r1'
    with TestClient(app) as client:
        assert client.get(path).status_code==401
        response=client.get(path,headers={'x-owner':'yes'})
        assert len(response.json()['frames'])==3 and response.headers['cache-control']=='no-store'
        native.discover(agent,reference('r2'))
        assert client.get(path,headers={'x-owner':'yes'}).status_code==409
        assert client.post(path,headers={'x-owner':'yes'}).status_code==409


def test_content_review_ranking_excludes_bare_intervals_and_deduplicates_assets():
    from bridge.quality import rank_review_candidates
    def item(asset,description=None,concepts=None,samples=3):
        return {'asset_id':asset,'start':1,'stale':False,'sample_count':samples,'context':{'description':description,'concept_candidates':concepts or []}}
    bare=item('bare');old=item('old','Known subject',samples=21);recent=item('recent',concepts=['machinery'])
    ranked=rank_review_candidates([recent,bare,old,dict(old,start=2)])
    assert [r['asset_id'] for r in ranked]==['old','recent']
    assert [r['asset_id'] for r in rank_review_candidates([old,recent],{'recent':0})]==['recent']
    assert rank_review_candidates([dict(old,stale=True)])==[]


def test_visible_card_context_reads_new_evidence_without_media(native,monkeypatch):
    from bridge.perception import install as install_perception
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda *args:(_ for _ in ()).throw(AssertionError('Context refresh must not read media or encode')))
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_perception(app,native.perception,auth)
    path='/api/media/card-context?asset_ids='+asset
    with TestClient(app) as client:
        assert client.get(path).status_code==401
        assert client.get(path,headers={'x-owner':'yes'}).json()['assets'][0]['context']['concept_candidates']==[]
        with native.r.db() as db:native.retrieval._write(db,'concepts:test',asset,'r1','','L3','apple_photos',{'value':'Candidate concepts: machinery','level':'L3','start_seconds':2,'end_seconds':2,'candidates':[{'label':'machinery'}]},None)
        updated=client.get(path,headers={'x-owner':'yes'}).json()['assets'][0]
        assert updated['revision']=='r1' and updated['context']['concept_candidates']==['machinery']


def test_query_review_does_not_promote_unrelated_dense_neighbors(native,monkeypatch):
    agent=native.pair('Mac')['agent_id'];first=native.discover(agent,reference())['assets'][0]['asset_id']
    second_body=reference();second_body.assets[0].local_identifier='pump';second_body.assets[0].cloud_identifier='pump';second_body.assets[0].filename='AirPump.MOV'
    second=native.discover(agent,second_body)['assets'][0]['asset_id']
    for asset,text in [(first,'People eating pancakes at breakfast'),(second,'An outdoor air pump')]:
        clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Review'))
        with native.r.db() as db:
            db.execute('INSERT INTO interval_suggestions VALUES(?,?,?,?,?)',(asset,asset,'r1',clip['clip_id'],json.dumps({'asset_id':asset,'revision':'r1','start':1,'end':7,'clip_id':clip['clip_id']})))
            native.retrieval._write(db,'description:'+asset,asset,'r1','','L0','apple_photos',{'value':text,'level':'L0','start_seconds':1,'end_seconds':7,'coverage':'sampled_frames'},None)
    monkeypatch.setattr(native,'search',lambda query:{'matches':[{'asset_id':first},{'asset_id':second}]})
    quality=native.perception.quality
    assert [s['asset_id'] for s in quality.suggestions(curated=True,query='pancakes')['suggestions']]==[first]
    assert [s['asset_id'] for s in quality.suggestions(curated=True,query='AirPump.MOV')['suggestions']]==[second]
    assert quality.suggestions(curated=True,query='astronauts')['suggestions']==[]


def test_relationships_and_compositions_are_nonexclusive_private_and_revision_pinned(native):
    from bridge.production import Composition
    agent=native.pair('Mac')['agent_id'];ids=[];clips=[]
    for i in range(3):
        body=reference();body.assets[0].local_identifier='related'+str(i);body.assets[0].cloud_identifier='related'+str(i)
        asset=native.discover(agent,body)['assets'][0]['asset_id'];ids.append(asset)
        clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Selected'));clips.append(clip['clip_id'])
        with native.r.db() as db:
            db.execute('INSERT INTO interval_suggestions VALUES(?,?,?,?,?)',(asset,asset,'r1',clip['clip_id'],json.dumps({'asset_id':asset,'revision':'r1','start':1,'end':7,'clip_id':clip['clip_id']})))
            for stamp in [2,5]:
                native.retrieval._write(db,'concepts:'+asset+str(stamp),asset,'r1','','L3','apple_photos',{'value':'Candidate concepts','level':'L3','start_seconds':stamp,'end_seconds':stamp,'candidates':[{'label':'machinery'},{'label':'fabrication'}]},None)
    production=native.production;assert production.discover_related()
    relationships=production.relationships()['relationships'];assert len(relationships)==3
    assert all(x['continuous_footage'] is False and x['speech_evidence']=='unavailable' for x in relationships)
    relationship=relationships[0];selections=[x['selection_id'] for x in relationship['sources']]
    draft=production.compose(Composition(name='Personal combination',selection_ids=selections,relationship_id=relationship['relationship_id']))
    assert draft['content']['duration']==12000000 and draft['content']['timeline'][1]['timeline_start']==6000000
    assert draft['content']['relationship_evidence']['shared_concepts']==['fabrication','machinery']
    assert draft['render_authorized'] is False and draft['media_written'] is False
    production.discoveries.reconcile(force=True)
    feed=production.cut_feed()['cuts']
    discovered=next(c for c in feed if c['manifest']['producer']=='discovery')
    assert len(discovered['manifest']['beats'])==2
    production.keep_cut('discovery',discovered['manifest']['producer_key'],discovered['cut_id'])
    cut=next(c for c in feed if c['manifest']['producer']=='composition')
    assert len(cut['manifest']['beats'])==2
    kept=production.keep_cut('composition',draft['revision_id'],cut['cut_id'])
    assert kept['manifest']['settings']==draft['content']
    assert kept['manifest']['duration_us']==12_000_000
    revised=production.compose(Composition(name=draft['name'],selection_ids=list(reversed(selections)),composition_id=draft['composition_id'],expected_revision=draft['revision_id'],remove_audio=True))
    assert revised['parent_revision']==draft['revision_id'] and revised['content']['audio']=='remove'
    assert revised['content']['relationship_evidence']==draft['content']['relationship_evidence']
    shelf=production.cut_shelf()['cuts']
    assert len(shelf)==2
    original=next(c for c in shelf if c['cut_id']==cut['cut_id'])
    assert original['manifest']==kept['manifest']
    assert original['manifest']['settings']['audio']=='preserve'
    with pytest.raises(ValueError):production.compose(Composition(name='Lost update',selection_ids=selections,composition_id=draft['composition_id'],expected_revision=draft['revision_id']))
    changed=reference('r2');changed.assets[0].local_identifier='related0';changed.assets[0].cloud_identifier='related0';native.discover(agent,changed)
    assert all(all(x['asset_id']!=ids[0] for x in r['sources']) for r in production.relationships()['relationships'])
    assert all(a['privacy']['visibility']=='private' for r in relationships for a in r['assets'])



def test_composition_inline_trims_captions_and_saved_export(native):
    from bridge.production import Composition, install as install_production
    agent=native.pair('Mac')['agent_id'];selections=[];assets=[]
    for i in range(2):
        body=reference();body.assets[0].local_identifier='edit'+str(i);body.assets[0].cloud_identifier='edit'+str(i)
        asset=native.discover(agent,body)['assets'][0]['asset_id'];assets.append(asset)
        selections.append(native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='Original interval'))['clip_id'])
    production=native.production
    draft=production.compose(Composition(name='Trim and caption',selection_ids=selections))
    version=dict(name=draft['name'],composition_id=draft['composition_id'],expected_revision=draft['revision_id'])
    cue={'start_us':500000,'end_us':2500000,'text':'Operator note & <example>'}
    revised=production.compose(Composition(**version,selection_ids=list(reversed(selections)),source_trims=[{'start':2000000,'end':5000000},None],captions=[cue]))
    timeline=revised['content']['timeline']
    assert revised['parent_revision']==draft['revision_id']
    assert revised['content']['duration']==9000000 and timeline[1]['timeline_start']==3000000
    assert timeline[0]['trim_origin_selection_id']==selections[1]
    assert production.get(timeline[0]['recipe_revision'])['content']['interval']==timeline[0]['source_interval']
    assert production.composition(draft['revision_id'])['content']['duration']==12000000
    assert production.composition(draft['revision_id'])['content']['captions']==[]
    assert revised['content']['captions'][0]['provenance']=='operator_authored'
    assert not revised['render_authorized'] and not revised['media_written']
    with native.r.db() as db:
        clip=json.loads(db.execute('SELECT payload FROM virtual_clips WHERE id=?',(timeline[0]['selection_id'],)).fetchone()[0])
        assert (clip['start'],clip['end'])==(2,5)
    next_version={**version,'expected_revision':revised['revision_id']}
    ordered=list(reversed(selections))
    same=[{'start':2000000,'end':5000000},None]
    with pytest.raises(ValueError,match='review and confirm'):
        production.compose(Composition(**next_version,selection_ids=ordered,source_trims=[None,None]))
    with pytest.raises(ValueError,match='review and confirm'):
        production.compose(Composition(**next_version,selection_ids=ordered,source_trims=[None,None],captions=[]))
    with pytest.raises(ValueError,match='within the saved'):
        production.compose(Composition(**next_version,selection_ids=ordered,source_trims=[{'start':0,'end':5000000},None]))
    with pytest.raises(ValueError,match='overlap'):
        production.compose(Composition(**next_version,selection_ids=ordered,source_trims=same,captions=[cue,{**cue,'start_us':1000000}]))
    with pytest.raises(ValueError,match='past composition'):
        production.compose(Composition(**next_version,selection_ids=ordered,source_trims=same,captions=[{**cue,'end_us':10000000}]))
    app=FastAPI()
    def owner(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_production(app,production,owner)
    path='/api/media/compositions/'+revised['revision_id']+'/captions'
    with TestClient(app) as client:
        assert client.get(path).status_code==401
        headers={'x-owner':'yes'}
        vtt=client.get(path+'?format=vtt',headers=headers).json()
        assert vtt['content'].startswith('WEBVTT\n\n00:00:00.500 --> 00:00:02.500')
        assert 'Operator note &amp; &lt;example&gt;' in vtt['content']
        assert not vtt['transcript_verified']
        srt=client.get(path+'?format=srt',headers=headers).json()
        assert srt['content'].startswith('1\n00:00:00,500 --> 00:00:02,500')
        assert client.get('/api/media/compositions/'+draft['revision_id']+'/captions',headers=headers).status_code==409
    # A legacy settings-only update must retain manual cues.
    legacy=production.compose(Composition(**next_version,selection_ids=[x['selection_id'] for x in timeline],remove_audio=True))
    assert legacy['content']['captions']==revised['content']['captions']
    assert legacy['content']['timeline'][0]['trim_origin_selection_id']==selections[1]
    restored=production.compose(Composition(**{**next_version,'expected_revision':legacy['revision_id']},selection_ids=ordered,source_trims=[None,None],captions=[],confirm_caption_timing=True))
    assert restored['content']['duration']==12000000 and restored['content']['captions']==[]
    changed=reference('r2');changed.assets[0].local_identifier='edit1';changed.assets[0].cloud_identifier='edit1';native.discover(agent,changed)
    with pytest.raises(ValueError,match='stale'):
        production.compose(Composition(name='Stale trim',selection_ids=ordered,source_trims=same))
    with TestClient(app) as client:
        assert client.get(path,headers={'x-owner':'yes'}).status_code==409


def test_render_plan_endpoint_is_read_only_and_rejects_revoked_sources(native):
    from bridge.production import Composition, install as install_production
    agent=native.pair('Mac')['agent_id'];selections=[]
    for i in range(2):
        body=reference();body.assets[0].local_identifier='plan'+str(i);body.assets[0].cloud_identifier='plan'+str(i)
        asset=native.discover(agent,body)['assets'][0]['asset_id']
        selections.append(native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=4,name='Plan interval'))['clip_id'])
    composition=native.production.compose(Composition(name='Preflight',selection_ids=selections))
    app=FastAPI()
    def owner(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_production(app,native.production,owner)
    path='/api/media/compositions/'+composition['revision_id']+'/render-plan'
    with TestClient(app) as client:
        assert client.get(path).status_code==401
        headers={'x-owner':'yes'}
        response=client.get(path,headers=headers)
        assert response.status_code==200
        assert response.headers['cache-control']=='private, no-store'
        plan=response.json()
        assert plan['plan']['duration']==6000000
        assert not plan['render_authorized'] and not plan['media_written']
        assert client.get(path,headers=headers).json()==plan
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM composition_revisions').fetchone()[0]==1
            db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(agent,))
        assert client.get(path,headers=headers).status_code==409


def test_render_preparation_request_lifecycle(native):
    from bridge.production import Composition, install as install_production
    agent=native.pair('Mac')['agent_id'];selections=[]
    for i in range(2):
        body=reference();body.assets[0].local_identifier='request'+str(i);body.assets[0].cloud_identifier='request'+str(i)
        asset=native.discover(agent,body)['assets'][0]['asset_id']
        selections.append(native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=4,name='Request interval'))['clip_id'])
    composition=native.production.compose(Composition(name='Prepare',selection_ids=selections))
    revision=composition['revision_id']
    app=FastAPI()
    def owner(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_production(app,native.production,owner)
    path='/api/media/compositions/'+revision+'/render-request'
    with TestClient(app) as client:
        headers={'x-owner':'yes'}
        assert client.get(path).status_code==401
        assert client.get(path,headers=headers).json()['state']=='not_prepared'
        plan=native.production.render_plan(revision)
        body={'plan_id':plan['plan_id'],'profile':'personal-h264-30-v1','caption_delivery':'none','confirmed':True}
        assert client.post(path,json=body).status_code==401
        assert client.post(path,headers=headers,json={**body,'confirmed':False}).status_code==409
        assert client.post(path,headers=headers,json={**body,'plan_id':'0'*64}).status_code==409
        result=client.post(path,headers=headers,json=body).json()
        assert result['state']=='awaiting_media_preflight' and not result['render_authorized']
        assert client.post(path,headers=headers,json=body).json()==result
        assert client.get(path,headers=headers).json()==result
        assert client.delete(path,headers=headers,params={'request_id':'wrong'}).status_code==409
        assert client.delete(path,params={'request_id':result['request_id']}).status_code==401
        assert client.delete(path,headers=headers,params={'request_id':result['request_id']}).json()['state']=='cancelled'
        assert client.get(path,headers=headers).json()['state']=='cancelled'
        assert client.post(path,headers=headers,json=body).json()==result
        native.production.compose(Composition(name=composition['name'],selection_ids=list(reversed(selections)),composition_id=composition['composition_id'],expected_revision=revision))
        assert client.get(path,headers=headers).json()['state']=='superseded'
        assert client.post(path,headers=headers,json=body).status_code==409
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM render_requests').fetchone()[0]==1


def test_media_execution_evidence_is_read_only(native):
    from bridge.production import Composition, install as install_production
    import time
    agent=native.pair('Mac')['agent_id'];selections=[]
    for i in range(2):
        body=reference();body.assets[0].local_identifier='evidence'+str(i);body.assets[0].cloud_identifier='evidence'+str(i)
        asset=native.discover(agent,body)['assets'][0]['asset_id']
        selections.append(native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=4,name='Evidence interval'))['clip_id'])
        native.r.record_representation(asset,'fast','r1','verified',['frame_sampling'],{'original_network_required_after':False})
    composition=native.production.compose(Composition(name='Evidence',selection_ids=selections))
    revision=composition['revision_id']
    app=FastAPI()
    def owner(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install_production(app,native.production,owner)
    path='/api/media/compositions/'+revision
    with TestClient(app) as client:
        headers={'x-owner':'yes'}
        assert client.get(path+'/media-preflight').status_code==401
        assert client.get(path+'/media-preflight',headers=headers).status_code==409
        plan=native.production.render_plan(revision)
        body={'plan_id':plan['plan_id'],'profile':'personal-h264-30-v1','caption_delivery':'none','confirmed':True}
        result=client.post(path+'/render-request',headers=headers,json=body).json()
        with native.r.db() as db:
            db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent))
            before=db.execute('SELECT count(*) FROM native_jobs').fetchone()[0]
        response=client.get(path+'/media-preflight',headers=headers)
        assert response.status_code==200 and response.headers['cache-control']=='private, no-store'
        report=response.json()
        assert report['state']=='blocked' and report['common_connected_agent_count']==1
        assert not report['render_authorized'] and not report['media_written']
        assert all(s['original_access']=='unverified' for s in report['sources'])
        assert agent not in response.text
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM native_jobs').fetchone()[0]==before
        client.delete(path+'/render-request',headers=headers,params={'request_id':result['request_id']})
        assert client.get(path+'/media-preflight',headers=headers).status_code==409


@pytest.mark.parametrize('outside,forged_boolean',[(True,False),(False,True)])
def test_actual_relationship_validation_rejects_outside_selection_and_boolean_cache(native,outside,forged_boolean):
    agent=native.pair('Mac')['agent_id']
    for i in range(2):
        body=reference();body.assets[0].local_identifier='rc'+str(i);body.assets[0].cloud_identifier='rc'+str(i)
        asset=native.discover(agent,body)['assets'][0]['asset_id']
        clip=native.clip(VirtualClip(asset_id=asset,revision='r1',start=1,end=7,name='RC selection'))
        with native.r.db() as db:
            db.execute('INSERT INTO interval_suggestions VALUES(?,?,?,?,?)',(asset,asset,'r1',clip['clip_id'],json.dumps({'asset_id':asset,'revision':'r1','start':1,'end':7,'clip_id':clip['clip_id']})))
            for stamp in ([8,9] if outside else [1,5]):
                native.retrieval._write(db,'concepts:'+asset+str(stamp),asset,'r1','','L3','apple_photos',{'value':'Candidates','level':'L3','start_seconds':stamp,'candidates':[{'label':'machinery'},{'label':'fabrication'}]},None)
    native.production.discover_related()
    if forged_boolean:
        with native.r.db() as db:
            key,raw=db.execute('SELECT id,payload FROM media_relationships').fetchone();payload=json.loads(raw)
            for source in payload['sources']:
                for label in payload['shared_concepts']:source['concept_sample_times'][label]=[True,5]
            db.execute('UPDATE media_relationships SET payload=? WHERE id=?',(json.dumps(payload),key))
    assert native.production.relationships()['relationships']==[]


def test_photokit_posters_use_scoped_memory_queue_and_never_schedule_analysis(native):
    from bridge.photo_thumbnails import PhotoThumbnailBroker
    import time
    app=FastAPI()
    def owner(req):
        if req.headers.get('x-owner') != 'yes':
            raise HTTPException(401)
    install(app,native,owner)
    pair=native.pair('Authorized Mac')
    agent_id=pair['agent_id']
    auth={'Authorization':'Bearer '+pair['token']}
    owner_headers={'x-owner':'yes'}
    asset_id=native.discover(agent_id,reference())['assets'][0]['asset_id']
    uri=f'/api/assets/{asset_id}/thumbnail?revision=r1'
    jpeg_io=io.BytesIO()
    Image.new('RGB',(240,140),'teal').save(jpeg_io,format='JPEG')
    jpeg=base64.b64encode(jpeg_io.getvalue()).decode()
    with TestClient(app) as client:
        assert client.get(uri).status_code==401
        assert client.get(uri,headers=auth).status_code==401
        with native.r.db() as db:
            db.execute('UPDATE media_agents SET last_seen=? WHERE id=?',(time.time(),agent_id))
        queued=client.get(uri,headers=owner_headers).json()
        assert queued['state']=='queued' and queued['retry_after']>0
        assert client.get(uri,headers=owner_headers).json()['state']=='queued'
        assert client.post('/api/media/agent/thumbnails/claim',headers=owner_headers).status_code==401
        claimed=client.post('/api/media/agent/thumbnails/claim',headers=auth).json()['items']
        assert len(claimed)==1 and claimed[0]['asset_id']==asset_id
        assert client.post('/api/media/agent/thumbnails/claim',headers=auth).json()['items']==[]
        payload={'items':[{'key':claimed[0]['key'],'asset_id':asset_id,'revision':'r1','jpeg':jpeg}]}
        assert client.post('/api/media/agent/thumbnails/result',json=payload).status_code==401
        response=client.post('/api/media/agent/thumbnails/result',json=payload,headers=auth)
        assert response.status_code==200,response.text
        assert response.json()=={'accepted':1,'stored_on_disk':False}
        assert client.post('/api/media/agent/thumbnails/result',json=payload,headers=auth).json()['accepted']==0
        ready=client.get(uri,headers=owner_headers).json()
        assert ready['state']=='ready' and ready['source']=='photokit_thumbnail'
        assert base64.b64decode(ready['jpeg'])==jpeg_io.getvalue()
        assert ready['continuous_video'] is False
        assert client.get(uri.replace('r1','r2'),headers=owner_headers).status_code==409
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        native.discover(agent_id,reference('r2'))
        assert client.get(uri,headers=owner_headers).status_code==409
        assert client.get(uri.replace('r1','r2'),headers=owner_headers).json()['state']=='queued'
        assert client.delete(f'/api/media/agents/{agent_id}',headers=owner_headers).json()['revoked']
        assert not native.thumbnails.images and not native.thumbnails.requests
        assert client.post('/api/media/agent/thumbnails/claim',headers=auth).status_code==401


def test_photokit_broker_drops_invalid_jpegs_and_limits_memory():
    from bridge.photo_thumbnails import PhotoThumbnailBroker
    broker=PhotoThumbnailBroker(budget=2500,max_pending=2)
    ids=['a'*64,'b'*64,'c'*64]
    for asset_id in ids[:2]:
        assert broker.request(agent='native',asset_id=asset_id,revision='rev',local_id=asset_id)['state']=='queued'
    assert broker.request(agent='native',asset_id=ids[2],revision='rev',local_id=ids[2])['state']=='capacity'
    claimed=broker.claim('native')
    assert len(claimed['items'])==2
    assert broker.claim('native')['items']==[]
    bad=base64.b64encode(b'not-a-jpeg').decode()
    results=[{**claimed['items'][0],'jpeg':bad},{**claimed['items'][1],'jpeg':None}]
    assert broker.complete('native',results,lambda agent,pending: True)['accepted']==0
    assert not broker.images
    # Claim order is viewport-prioritized, not insertion order. Assert the actual missing identity.
    missing=claimed['items'][1]['asset_id']
    assert broker.request(agent='native',asset_id=missing,revision='rev',local_id=missing)['state']=='not_local'
    assert broker.request(agent='native',asset_id=ids[2],revision='rev',local_id=ids[2])['state']=='queued'
    claimed=broker.claim('native')['items']
    jpeg_io=io.BytesIO()
    Image.new('RGB',(70,40),'olive').save(jpeg_io,format='JPEG')
    assert broker.complete('native',[{**claimed[0],'jpeg':base64.b64encode(jpeg_io.getvalue()).decode()}],
                           lambda a,p:False)['accepted']==0
    # Invalid ownership may not expose or cache the submitted frame.
    assert not broker.images
    broker.revoke('native')
    assert not broker.requests and not broker.images

def test_temporal_depth_windows_and_revision_bound_completion(native,monkeypatch):
    from bridge.temporal_depth import windows
    from bridge.progressive import IndexingPolicy
    import time
    assert windows(61)==[(0.,15.25),(15.25,30.5),(30.5,45.75),(45.75,61.)]
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    policy=IndexingPolicy(enabled=True,include_screen_media=True,semantic_enrichment=True,temporal_depth=True)
    depth=native.indexer.depth
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET last_seen=?',(time.time(),))
        db.execute("INSERT INTO indexing_progress VALUES(?,?,'indexed',1,0,NULL,NULL,?)",(asset,'r1',time.time()))
        db.execute("INSERT INTO semantic_enrichment VALUES(?,?,'completed',1,NULL,-1)",(asset,'r1'))
        assert depth.summary(db,policy)['expected_jobs']==2
    async def run():
        assert await depth.step(policy)
        claimed=native.claim(agent)['job']
        assert claimed['sampling']['window_start']==0
        assert claimed['sampling']['window_end']==10
        assert claimed['sampling']['temporal_depth']=='window-v1'
        # A completed job without vectors cannot be marked hydrated.
        with native.r.db() as db:
            db.execute("UPDATE media_analysis SET state='completed' WHERE key=?",(claimed['key'],))
            depth.reconcile(db)
            assert depth.summary(db,policy)['blocked_jobs']==1
            assert depth.summary(db,policy)['videos_complete']==0
        assert not (await native.analyze(asset,purpose='understanding'))['key']==claimed['key']
    # Mock local image encoder space, preserving actual durable job contracts.
    monkeypatch.setattr(native.perception,'call',lambda path,body=None: {'model':'visual-local','dimensions':2})
    asyncio.run(run())
    native.discover(agent,reference('r2'))
    with native.r.db() as db:
        assert depth.summary(db,policy)['completed_jobs']==0
        assert depth.summary(db,policy)['blocked_jobs']==0
        assert depth.summary(db,policy)['expected_jobs']==2

def test_temporal_interval_descriptions_are_not_asset_captions(native):
    from bridge.metadata_proposals import sampled_context
    agent=native.pair('Mac')['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    async def run():
        job=await native.analyze(asset,depth_window=(0,10))
        native.claim(agent);native.accept(agent,job['key'],frames())
        await asyncio.gather(*native.r.tasks)
        result=native.r.job(job['key'])['result']
        assert result['observations'][0]['level']=='L1'
        assert result['observations'][0]['predicate']=='sampled_interval_description'
        assert result['retrieval']['state']=='indexed'
        with native.r.db() as db:
            assert not sampled_context(db,asset,'r1')['description']
    asyncio.run(run())

def test_sampling_failure_is_scoped_bounded_and_cannot_cancel_accepted_inference(native):
    import time
    app=FastAPI()
    install(app,native,lambda req:None)
    owner=native.pair('owner');other=native.pair('other')
    agent=owner['agent_id'];asset=native.discover(agent,reference())['assets'][0]['asset_id']
    key=asyncio.run(native.analyze(asset))['key']
    auth={'Authorization':'Bearer '+owner['token']}
    foreign={'Authorization':'Bearer '+other['token']}
    with TestClient(app) as c:
        path='/api/media/agent/jobs/'+key+'/fail'
        assert c.post(path,headers=auth,json={'reason':'source_unavailable'}).json()=={'state':'queued','failure_recorded':False}
        assert native.claim(agent)['job']['key']==key
        assert c.post(path,headers=foreign,json={'reason':'source_unavailable'}).status_code==404
        assert c.post(path,headers=auth,json={'reason':'arbitrary private error'}).status_code==422
        assert c.post(path,headers=auth,json={'reason':'source_locality_unverified'}).json()=={'state':'error','failure_recorded':True}
        assert 'source_locality_unverified' in native.r.job(key)['error']
        with native.r.db() as db:
            db.execute("UPDATE media_analysis SET state='sampling',error=NULL WHERE key=?",(key,))
            db.execute("UPDATE native_jobs SET lease_until=? WHERE key=?",(time.time()-1,key))
        assert c.post(path,headers=auth,json={'reason':'frame_extraction'}).json()=={'state':'sampling','failure_recorded':False}
        with native.r.db() as db:
            db.execute("UPDATE media_analysis SET state='running',error=NULL WHERE key=?",(key,))
            db.execute("UPDATE native_jobs SET lease_until=? WHERE key=?",(time.time()+120,key))
        assert c.post(path,headers=auth,json={'reason':'frame_delivery_transport'}).json()=={'state':'running','failure_recorded':False}
        assert native.r.job(key)['error'] is None


def test_shared_acquisition_cooldown_defers_other_lane_and_is_revision_scoped(native,monkeypatch):
    import time
    owner=native.pair('owner')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda path,body=None: {'model':'fixture','dimensions':2})
    async def run():
        first=await native.analyze(asset,purpose='perception')
        second=await native.analyze(asset,purpose='understanding')
        assert native.claim(owner)['job']['key']==first['key']
        assert native.fail_sampling(owner,first['key'],'source_network_required')['failure_recorded']
        assert native.claim(owner)['job'] is None
        assert native.r.job(second['key'])['error']=='Source acquisition deferred by shared cooldown'
        with native.r.db() as db:
            assert tuple(db.execute('SELECT reason,attempts FROM source_acquisition_failures').fetchone())==('source_network_required',1)
            assert db.execute('SELECT next_attempt FROM source_acquisition_failures').fetchone()[0]>time.time()+21500
        native.discover(owner,reference('r2'))
        current=await native.analyze(asset,purpose='perception')
        assert native.claim(owner)['job']['key']==current['key']
    asyncio.run(run())


def test_cloud_reprobe_migration_preserves_failure_time_and_other_reasons(native):
    from bridge.native_agents import migrate_network_reprobe_cooldown,source_retry_delay
    assert [source_retry_delay('source_network_required',n) for n in (1,2,3,4)]==[21600,86400,259200,259200]
    assert [source_retry_delay('source_unavailable',n) for n in (1,2,3)]==[3600,14400,86400]
    assert source_retry_delay('unknown',1)==300
    with native.r.db() as db:
        db.execute("DELETE FROM source_acquisition_policy_migrations")
        for i,attempts,reason,deadline in [('a',1,'source_network_required',4600),('b',2,'source_network_required',15400),('c',3,'source_network_required',87400),('d',1,'source_unavailable',4600)]:
            db.execute("INSERT INTO source_acquisition_failures VALUES('owner',?,'r1',?,?,?)",(i,reason,attempts,deadline))
        migrate_network_reprobe_cooldown(db)
        expected=[('a',22600),('b',87400),('c',260200),('d',4600)]
        assert [tuple(r) for r in db.execute('SELECT asset_id,next_attempt FROM source_acquisition_failures ORDER BY asset_id')]==expected
        migrate_network_reprobe_cooldown(db)
        assert [tuple(r) for r in db.execute('SELECT asset_id,next_attempt FROM source_acquisition_failures ORDER BY asset_id')]==expected


def test_network_retry_requires_current_owner_and_failure_and_expires(native,monkeypatch):
    import time
    owner=native.pair('Mac')['agent_id']
    other=native.pair('Other')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        with pytest.raises(ValueError):
            await native.analyze(asset,purpose='perception',network_retry=True)
        with pytest.raises(ValueError):
            await native.analyze(asset,purpose='perception',expected_owner=owner,expected_revision='r1',network_retry=True)
        initial=await native.analyze(asset,purpose='perception')
        assert native.claim(owner)['job']['key']==initial['key']
        native.fail_sampling(owner,initial['key'],'source_network_required')
        with pytest.raises(ValueError):
            await native.analyze(asset,purpose='perception',expected_owner=other,expected_revision='r1',network_retry=True)
        job=await native.analyze(asset,purpose='perception',expected_owner=owner,expected_revision='r1',network_retry=True)
        assert job['key']!=initial['key']
        assert native.claim(other)['job'] is None
        assert native.claim(owner)['job'] is None
        assert native.claim(owner,'wrong-key')['job'] is None
        claimed=native.claim(owner,job['key'])['job']
        assert claimed['sampling']['network_access'] is True
        assert claimed['network_retry_expires']>time.time()
        with native.r.db() as db:
            db.execute('UPDATE native_jobs SET lease_until=? WHERE key=?',(time.time()-1,job['key']))
        native.recover_expired_work()
        assert native.r.job(job['key'])['state']=='cancelled'
        assert native.claim(owner)['job'] is None
    asyncio.run(run())


def test_manual_network_retry_recovers_lost_response_without_duplicate(native,monkeypatch):
    import time
    pair=native.pair('Mac');owner=pair['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})

    async def prepare():
        initial=await native.analyze(asset,purpose='perception')
        assert native.claim(owner)['job']['key']==initial['key']
        native.fail_sampling(owner,initial['key'],'source_network_required')
    asyncio.run(prepare())

    app=FastAPI()
    install(app,native,lambda req:None)
    auth={'authorization':'Bearer '+pair['token']}
    request={'local_identifier':'local1','revision':'r1'}
    with TestClient(app) as client:
        first=client.post('/api/media/agent/network-retry',headers=auth,json=request)
        second=client.post('/api/media/agent/network-retry',headers=auth,json=request)
        assert first.status_code==200 and second.status_code==200
        key=first.json()['key']
        assert second.json()=={'key':key,'state':'queued'}
        assert client.post('/api/media/agent/claim',headers=auth,json={}).json()['job'] is None
        assert client.post('/api/media/agent/claim',headers=auth,json={'network_grant_key':'wrong'}).json()['job'] is None
        granted=client.post('/api/media/agent/claim',headers=auth,json={'network_grant_key':key})
        assert granted.status_code==200 and granted.json()['job']['key']==key
        assert granted.json()['job']['network_retry_expires']>time.time()


def test_acknowledged_network_grant_is_visible_past_local_frontier(native,monkeypatch):
    import time
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    local=native.discover(owner,Discovery(assets=[dict(local_identifier='local-backlog',cloud_identifier='local-backlog',revision='r1',filename='local.mov',duration=10,width=1920,height=1080)]))['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        initial=await native.analyze(asset,purpose='perception')
        assert native.claim(owner)['job']['key']==initial['key']
        native.fail_sampling(owner,initial['key'],'source_network_required')
        grant=await native.analyze(asset,purpose='perception',expected_owner=owner,expected_revision='r1',network_retry=True)
        ordinary=await native.analyze(local,purpose='perception')
        with native.r.db() as db:
            for i in range(101):
                key='local-backlog-'+str(i)
                db.execute("INSERT INTO media_analysis SELECT ?,asset_id,revision,'queued',?,NULL,NULL FROM media_analysis WHERE key=?",(key,time.time()-200,ordinary['key']))
                db.execute("INSERT INTO native_jobs SELECT ?,agent_id,payload,0 FROM native_jobs WHERE key=?",(key,ordinary['key']))
        assert native.claim(owner,grant['key'])['job']['key']==grant['key']
        assert native.r.job(ordinary['key'])['state']=='queued'
    asyncio.run(run())


def test_automatic_network_frontier_is_scoped_and_bounded(native,monkeypatch):
    import time
    from bridge.progressive import IndexingPolicy
    owner=native.pair('Mac')['agent_id']
    other=native.pair('Other')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        initial=await native.analyze(asset,purpose='perception')
        native.claim(owner)
        native.fail_sampling(owner,initial['key'],'source_network_required')
        assert await native.admit_network_candidate(owner)=={'job':None}
        with native.r.db() as db:
            db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,asset_ids=[asset]).model_dump_json(),))
        assert await native.admit_network_candidate(other)=={'job':None}
        offer=(await native.admit_network_candidate(owner))['job']
        assert offer and offer['revision']=='r1'
        with native.r.db() as db:
            db.execute('UPDATE native_jobs SET lease_until=? WHERE key=?',(time.time()+120,offer['key']))
        assert await native.admit_network_candidate(owner)=={'job':offer}
        assert native.claim(owner)['job'] is None
        with native.r.db() as db:
            db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=False).model_dump_json(),))
        assert native.claim(owner)['job'] is None
        assert native.r.job(offer['key'])['state']=='cancelled'
    asyncio.run(run())


def test_network_offer_scan_does_not_block_http_event_loop(native,monkeypatch):
    import threading
    started=threading.Event();release=threading.Event()
    def slow_scan(agent):
        started.set()
        assert release.wait(2),'Network scan blocked the event loop'
        return None,None
    monkeypatch.setattr(native,'network_offer',slow_scan)
    async def run():
        task=asyncio.create_task(native.admit_network_candidate('owner'))
        assert await asyncio.to_thread(started.wait,1)
        release.set()
        assert await task=={'job':None}
    asyncio.run(run())

def test_historical_semantic_priority_has_bounded_database_work(native):
    # Reproduce the catalog-wide historical-priority lookup. A state-only
    # index scans every completed job for every candidate source revision.
    with native.r.db() as db:
        db.executemany('INSERT INTO media_assets(id,source,locator,filename,revision) VALUES(?,?,?,?,?)',
            [(f'asset-{i}','test',str(i),'fixture','current') for i in range(200)])
        db.executemany('INSERT INTO media_analysis(key,asset_id,revision,state,result) VALUES(?,?,?,?,?)',
            [(str(i),f'asset-{i}','old','completed',json.dumps({'observations':[{'predicate':'visible_frame_description'}]})) for i in range(200)])
        db.executemany('INSERT INTO virtual_clips VALUES(?,?)',
            [(str(i),json.dumps({'asset_id':f'other-{i}','revision':'current'})) for i in range(200)])
        db.execute("INSERT INTO virtual_clips VALUES('corrupt','invalid-json')")
        ticks=0
        def bounded():
            nonlocal ticks
            ticks+=1
            return int(ticks>100)
        db.set_progress_handler(bounded,1000)
        try:
            row=db.execute("""SELECT a.id FROM media_assets a ORDER BY CASE WHEN EXISTS(
                SELECT 1 FROM media_analysis h WHERE h.asset_id=a.id AND h.revision!=a.revision
                AND h.state='completed' AND json_extract(h.result,'$.observations[0].predicate')='sampled_video_description'
                ) THEN 0 ELSE 1 END,CASE WHEN EXISTS(SELECT 1 FROM virtual_clips c
                    WHERE json_valid(c.payload) AND CAST(json_extract(c.payload,'$.asset_id') AS TEXT)=a.id
                    AND CAST(json_extract(c.payload,'$.revision') AS TEXT)=a.revision) THEN 0 ELSE 1 END,a.id LIMIT 1""").fetchone()
        finally:db.set_progress_handler(None,0)
        assert tuple(row)==('asset-0',)
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==200
        assert db.execute('SELECT count(*) FROM virtual_clips').fetchone()[0]==201

def test_network_frontier_prioritizes_uncovered_short_sources_and_ignores_orphans(native,monkeypatch):
    import time
    from bridge.progressive import IndexingPolicy
    owner=native.pair('Mac')['agent_id']
    durations={'short':5,'long':60,'covered':2,'stopped':1}
    assets={}
    for local,duration in durations.items():
        assets[local]=native.discover(owner,Discovery(assets=[dict(local_identifier=local,cloud_identifier=local,revision='r1',filename=local+'.mov',duration=duration,width=1920,height=1080)]))['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        job=await native.analyze(assets['covered'],purpose='perception')
        with native.r.db() as db:
            db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
            db.execute("UPDATE media_analysis SET state='completed' WHERE key=?",(job['key'],))
            native.retrieval._write(db,job['key']+':visual:0',assets['covered'],'r1','fixture','L3','apple_photos',{'level':'L3','value':'Owned visual'},[1.,0.])
            native.retrieval._write(db,'orphan:visual:0',assets['short'],'r1','fixture','L3','apple_photos',{'level':'L3','value':'Unowned visual'},[1.,0.])
            for asset in assets.values():
                db.execute("INSERT INTO source_acquisition_failures(agent_id,asset_id,revision,reason,attempts,next_attempt) VALUES(?,?,?,'source_network_required',1,?)",(owner,asset,'r1',time.time()+3600))
            db.execute("INSERT INTO indexing_progress(asset_id,revision,state,attempts,next_attempt,updated) VALUES(?,?,'stopped',0,0,0)",(assets['stopped'],'r1'))
            assert native.network_candidate(db,owner,time.time())==(assets['short'],'r1','short')
            assert native.network_candidate(db,owner,time.time(),asset_id=assets['covered']) is None
            assert native.network_candidate(db,owner,time.time(),asset_id=assets['stopped']) is None
        offer=(await native.admit_network_candidate(owner))['job']
        assert offer and offer['local_identifier']=='short'
        # Evidence arriving after an offer must prevent the network lease.
        local=await native.analyze(assets['short'],purpose='perception')
        with native.r.db() as db:
            db.execute("UPDATE media_analysis SET state='completed' WHERE key=?",(local['key'],))
            native.retrieval._write(db,local['key']+':visual:0',assets['short'],'r1','fixture','L3','apple_photos',{'level':'L3','value':'New owned visual'},[1.,0.])
        assert native.claim(owner)['job'] is None
        assert native.r.job(offer['key'])['state']=='cancelled'
        assert native.r.job(offer['key'])['error']=='Automatic network gap no longer eligible'
    asyncio.run(run())


def test_editorial_frontier_uses_current_evidence_and_separates_destination(native):
    from bridge.progressive import IndexingPolicy
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    evidence={'level':'L0','predicate':'sampled_video_description','coverage':'sampled_frames','value':'A tool moves across a workbench','start_seconds':0,'end_seconds':10}
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        db.execute('INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload) VALUES(?,?,?,?,?,?,?)',
                   ('fixture-editorial',asset,'r1','fixture','L0','apple_photos',json.dumps(evidence)))
    frontier=native.production.editorial
    assert frontier.step()==1
    assert frontier.step()==0
    personal=frontier.list()['candidates'][0]
    assert personal['evidence'][0]['description']==evidence['value']
    assert personal['score_kind']=='evidence_readiness_not_creative_quality'
    assert personal['submission_ready'] is False
    assert frontier.list('blackbox_stock')['candidates']==[]
    native.retrieval.set_scope(asset,'commercial_candidate')
    assert frontier.step()==1
    stock=frontier.list('blackbox_stock')['candidates'][0]
    assert stock['destination_policy']['id']=='blackbox'
    assert 'rights_clearance' in stock['missing_evidence']
    assert not stock['publishing_allowed']
    native.retrieval.set_scope(asset,'private')
    assert not frontier.list('blackbox_stock')['candidates']
    with native.r.db() as db:db.execute("INSERT INTO context_nodes VALUES('fixture-editorial',0)")
    assert not frontier.list()['candidates']
    native.discover(owner,reference('r2'))
    assert not frontier.list()['candidates']


def test_private_destination_review_never_designates_or_publishes(native):
    from bridge.progressive import IndexingPolicy
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    evidence={'level':'L0','predicate':'sampled_video_description','coverage':'sampled_frames',
              'value':'CNC milling aluminum in a workshop','start_seconds':0,'end_seconds':10}
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        db.execute('INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload) VALUES(?,?,?,?,?,?,?)',
                   ('private-review-fixture',asset,'r1','fixture','L0','apple_photos',json.dumps(evidence)))
    frontier=native.production.editorial
    assert frontier.step()==1
    stock=frontier.review_queue('blackbox_stock')['items'][0]
    assert stock['asset']['asset_id']==asset and stock['review_scope']=='private'
    assert stock['suggested_review_window']==[0,10]
    assert stock['rights_clearance']=='unknown' and stock['continuity']=='unverified_between_samples'
    assert all(stock[k] is False for k in ('scope_change_authorized','submission_ready','render_authorized','publishing_allowed','original_quality_validated'))
    assert native.retrieval.scope(asset)['visibility']=='private'
    assert frontier.list('blackbox_stock')['candidates']==[]
    short=frontier.review_queue('cdaprod_youtube_shorts')['items'][0]
    assert short['matched_topics']==['cnc','milling','workshop']
    production=native.production
    cut=next(c for c in production.cut_feed()['cuts'] if c['manifest']['producer']=='destination_review')
    assert len(cut['manifest']['beats'])==1 and cut['manifest']['duration_us']==10_000_000
    assert cut['destination_match']['kind']=='profile_bound'
    assert cut['destination_match']['within_preferred_duration']
    with pytest.raises(ValueError):production.keep_cut('destination_review',asset,'0'*64,'blackbox_stock')
    kept=production.keep_cut('destination_review',asset,cut['cut_id'],'blackbox_stock')
    assert kept['manifest']==cut['manifest'] and not kept['render_authorized']
    assert production.keep_cut('destination_review',asset,cut['cut_id'],'blackbox_stock')==kept
    assert not any(c['cut_id']==cut['cut_id'] for c in production.cut_feed()['cuts'])
    assert production.cut_shelf()['cuts']==[kept]
    recalled=production.cut_shelf(profile='cdaprod_youtube_shorts')['cuts'][0]
    assert recalled['manifest']==kept['manifest'] and recalled['cut_id']==kept['cut_id']
    assert recalled['destination_match']['kind']=='cross_profile'
    assert recalled['destination_match']['original_profile']=='blackbox_stock'
    with pytest.raises(ValueError):production.cut_shelf(profile='unknown')
    assert native.retrieval.scope(asset)['visibility']=='private'
    with native.r.db() as db:db.execute("INSERT INTO context_nodes VALUES('private-review-fixture',0)")
    assert not frontier.review_queue('blackbox_stock')['items']
    with native.r.db() as db:db.execute("DELETE FROM context_nodes WHERE node_id='private-review-fixture'")
    native.retrieval.set_scope(asset,'commercial_candidate')
    assert not frontier.review_queue('blackbox_stock')['items']
    native.retrieval.set_scope(asset,'private')
    native.discover(owner,reference('r2'))
    assert not frontier.review_queue('blackbox_stock')['items']
    shelf=production.cut_shelf()['cuts']
    assert len(shelf)==1 and shelf[0]['manifest']==cut['manifest']
    assert shelf[0]['source_states']==['revision_changed']
    assert production.keep_cut('destination_review',asset,cut['cut_id'],'blackbox_stock')==shelf[0]



def test_creator_profiles_match_topics_without_granting_publication(native):
    from bridge.progressive import IndexingPolicy
    from bridge.production import EDITORIAL_PROFILES
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    evidence={'level':'L0','predicate':'sampled_video_description','coverage':'sampled_frames','value':'CNC milling aluminum in a workshop','start_seconds':0,'end_seconds':10}
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        db.execute('INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload) VALUES(?,?,?,?,?,?,?)',
                   ('creator-fixture',asset,'r1','fixture','L0','apple_photos',json.dumps(evidence)))
    frontier=native.production.editorial
    assert len(EDITORIAL_PROFILES)==7
    assert frontier.step()==1
    assert not frontier.list('cdaprod_youtube_shorts')['candidates']
    native.retrieval.set_scope(asset,'commercial_candidate')
    assert frontier.step()==6
    short=frontier.list('cdaprod_youtube_shorts')['candidates'][0]
    assert short['matched_topics']==['cnc','milling','workshop']
    assert short['preferred_output_seconds']==[15,60]
    assert short['account_url']=='https://www.youtube.com/@Cdaprod'
    assert short['destination_policy'] is None
    assert 'platform_requirements_review' in short['missing_evidence']
    assert not short['publishing_allowed'] and not short['render_authorized']
    native.retrieval.set_scope(asset,'private')
    assert not frontier.list('cdaprod_youtube_shorts')['candidates']


def test_editorial_ignores_generic_visual_vectors_and_reports_progress(native):
    from bridge.progressive import IndexingPolicy
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
        generic={'level':'L3','coverage':'sampled_frames','value':'Direct visual evidence; no generated description','start_seconds':1,'end_seconds':1}
        db.execute('INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload) VALUES(?,?,?,?,?,?,?)',
                   ('generic-visual',asset,'r1','fixture','L3','apple_photos',json.dumps(generic)))
    frontier=native.production.editorial
    assert frontier.step()==0
    assert frontier.status()['stored_candidates']['personal_story']==0
    assert frontier.list()['candidates']==[]
    with native.r.db() as db:
        generic.update(predicate='visible_frame_description',value='A tool cuts aluminum')
        db.execute('UPDATE retrieval_records SET payload=? WHERE id=?',(json.dumps(generic),'generic-visual'))
    assert frontier.step()==1
    assert frontier.status()['stored_candidates']['personal_story']==1
    assert frontier.list()['candidates'][0]['idea']['observed_subject']=='A tool cuts aluminum'


def test_fresh_capture_cut_is_evidence_bound_and_keep_survives_new_media(native):
    from datetime import datetime,timezone
    from bridge.progressive import IndexingPolicy
    day=datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
    owner=native.pair('Mac')['agent_id'];ids=[]
    for i in range(2):
        body=reference();ref=body.assets[0]
        ref.local_identifier='fresh'+str(i);ref.cloud_identifier='fresh'+str(i)
        ref.creation_date_ms=int(day.timestamp()*1000)+1000+i*1000
        asset=native.discover(owner,body)['assets'][0]['asset_id'];ids.append(asset)
        evidence={'level':'L0','predicate':'sampled_video_description','coverage':'sampled_frames',
                  'value':'CNC milling aluminum in a workshop','start_seconds':0,'end_seconds':8}
        with native.r.db() as db:
            db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
            db.execute('INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload) VALUES(?,?,?,?,?,?,?)',
                       ('fresh-evidence-'+str(i),asset,'r1','fixture','L0','apple_photos',json.dumps(evidence)))
    production=native.production;production.editorial.step()
    fresh=next(c for c in production.cut_feed('cdaprod_youtube_shorts')['cuts'] if c['manifest']['producer']=='fresh_capture')
    assert [b['asset_id'] for b in fresh['manifest']['beats']]==ids
    assert fresh['manifest']['duration_us']==16_000_000
    assert fresh['manifest']['provenance']['capture_day_utc']==day.date().isoformat()
    kept=production.keep_cut('fresh_capture',day.date().isoformat(),fresh['cut_id'],'cdaprod_youtube_shorts')
    assert kept['manifest']==fresh['manifest'] and not kept['publishing_allowed']
    assert not any(c['cut_id']==fresh['cut_id'] for c in production.cut_feed('cdaprod_youtube_shorts')['cuts'])
    assert all(native.retrieval.scope(a)['visibility']=='private' for a in ids)
    assert production.cut_shelf()['cuts'][0]['manifest']==fresh['manifest']
    from bridge.production import CutReaction,CutTrim
    assert fresh['role_hypotheses'][0][0]['role']=='action'
    production.react_to_cut(CutReaction(cut_id=fresh['cut_id'],preference='more_like_this'))
    assert production.cut_shelf()['cuts'][0]['preference']=='more_like_this'
    production.react_to_cut(CutReaction(cut_id=fresh['cut_id'],preference='neutral'))
    assert production.cut_shelf()['cuts'][0]['preference']=='neutral'
    with pytest.raises(ValueError):production.react_to_cut(CutReaction(cut_id='0'*64,preference='more_like_this'))
    with pytest.raises(ValueError):production.trim_keep(CutTrim(parent_cut_id=fresh['cut_id'],beat_index=0,start_us=0,end_us=9_000_000))
    remix=production.trim_keep(CutTrim(parent_cut_id=fresh['cut_id'],beat_index=0,start_us=1_000_000,end_us=7_000_000))
    assert remix['manifest']['provenance']['parent_cut_id']==fresh['cut_id']
    assert remix['manifest']['duration_us']==14_000_000
    assert remix['manifest']['beats'][1]==fresh['manifest']['beats'][1]
    assert not remix['role_hypotheses'][0]
    assert len(production.cut_shelf()['cuts'])==2
    assert next(c for c in production.cut_shelf()['cuts'] if c['cut_id']==fresh['cut_id'])['manifest']==fresh['manifest']


def test_cut_preference_rank_and_replacement(native):
    from bridge.production import CutReaction,CutReplace
    from bridge.progressive import IndexingPolicy
    owner=native.pair('Mac')['agent_id'];ids=[]
    descriptions=['CNC milling aluminum in a workshop','CNC milling metal in a workshop','Ocean waves beneath clouds']
    for i,description in enumerate(descriptions):
        body=reference();body.assets[0].local_identifier='rank'+str(i);body.assets[0].cloud_identifier='rank'+str(i)
        asset=native.discover(owner,body)['assets'][0]['asset_id'];ids.append(asset)
        evidence={'level':'L0','predicate':'sampled_video_description','coverage':'sampled_frames',
                  'value':description,'start_seconds':0,'end_seconds':10}
        with native.r.db() as db:
            db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
            db.execute('INSERT INTO retrieval_records(id,asset_id,revision,space,level,provider,payload) VALUES(?,?,?,?,?,?,?)',
                       ('rank-evidence-'+str(i),asset,'r1','fixture','L0','apple_photos',json.dumps(evidence)))
    production=native.production;production.editorial.step()
    def feed():return production.cut_feed()['cuts']
    def get(cuts,asset):return next(c for c in cuts if c['manifest']['beats'][0]['asset_id']==asset)
    original=get(feed(),ids[0]);other=get(feed(),ids[1]);unrelated=get(feed(),ids[2])
    production.keep_cut('destination_review',ids[0],original['cut_id'],'blackbox_stock')
    for preference in ('more_like_this','less_like_this','neutral'):
        production.react_to_cut(CutReaction(cut_id=original['cut_id'],preference=preference))
        ranked=feed();a=get(ranked,ids[1]);b=get(ranked,ids[2])
        assert a['cut_id']==other['cut_id'] and b['cut_id']==unrelated['cut_id']
        assert b['ranking']['preference_score']==0
        if preference=='more_like_this':assert a['ranking']['preference_score']>0 and ranked.index(a)<ranked.index(b)
        elif preference=='less_like_this':assert a['ranking']['preference_score']<0 and ranked.index(a)>ranked.index(b)
        else:assert a['ranking']['preference_score']==0
    alternatives=production.cut_alternatives(original['cut_id'],0)['alternatives']
    assert [x['beat']['asset_id'] for x in alternatives]==[ids[1]]
    chosen=alternatives[0]
    with pytest.raises(ValueError):production.replace_keep(CutReplace(parent_cut_id=original['cut_id'],beat_index=0,alternative_id='0'*64))
    request=CutReplace(parent_cut_id=original['cut_id'],beat_index=0,alternative_id=chosen['alternative_id'])
    replaced=production.replace_keep(request)
    assert replaced['manifest']['duration_us']==original['manifest']['duration_us']
    assert replaced['manifest']['beats'][0]['asset_id']==ids[1]
    assert replaced['manifest']['provenance']['parent_cut_id']==original['cut_id']
    assert not replaced['render_authorized'] and not replaced['publishing_allowed']
    assert next(c for c in production.cut_shelf()['cuts'] if c['cut_id']==original['cut_id'])['manifest']==original['manifest']
    with native.r.db() as db:db.execute("INSERT INTO context_nodes VALUES('rank-evidence-1',0)")
    assert not production.cut_alternatives(original['cut_id'],0)['alternatives']
    with pytest.raises(ValueError):production.replace_keep(request)
    assert all(native.retrieval.scope(asset)['visibility']=='private' for asset in ids)


def test_scheduler_hot_path_uses_revision_and_active_state_indexes(native):
    with native.r.db() as db:
        queries=[
            ("SELECT count(*) FROM media_analysis WHERE asset_id=? AND revision=? AND state='completed'",('fixture','r1'),('media_analysis_asset_revision_state','media_analysis_asset_state_revision')),
            ("SELECT count(*) FROM media_analysis WHERE state IN ('queued','sampling','running') AND updated>?",(0,),('media_analysis_state_updated',)),
            ("SELECT count(*) FROM editorial_candidates WHERE profile='personal_story'",(),('editorial_candidates_profile_asset',)),
        ]
        for query,args,index in queries:
            plan=' '.join(str(r[3]) for r in db.execute('EXPLAIN QUERY PLAN '+query,args))
            assert any(name in plan for name in index) and 'SEARCH' in plan,plan


def test_recent_acquisition_reprobes_are_bounded_and_reconciliation_preserves_stops(native,monkeypatch):
    import time
    from bridge.native_agents import source_retry_delay
    now=time.time();created=int((now-3600)*1000)
    assert [source_retry_delay('source_network_required',n,created,now) for n in (1,2,3,4)]==[300,1800,7200,259200]
    assert source_retry_delay('source_network_required',1,int((now-3*86400)*1000),now)==21600
    assert source_retry_delay('source_network_required',1,int((now+3600)*1000),now)==21600
    owner=native.pair('Mac')['agent_id'];ref=reference();ref.assets[0].creation_date_ms=created
    asset=native.discover(owner,ref)['assets'][0]['asset_id']
    monkeypatch.setattr(native.perception,'call',lambda path,body=None:{'model':'fixture','dimensions':2})
    async def run():
        job=await native.analyze(asset,purpose='perception');key=job['key']
        assert native.claim(owner)['job']['key']==key
        assert native.fail_sampling(owner,key,'source_network_required')['failure_recorded']
        with native.r.db() as db:
            deadline=db.execute('SELECT next_attempt FROM source_acquisition_failures').fetchone()[0]
            assert now+290<deadline<time.time()+310
            db.execute('UPDATE source_acquisition_failures SET next_attempt=?',(now+21600,))
            db.execute("INSERT OR REPLACE INTO indexing_progress VALUES(?,?,'retry_pending',1,?,?,'source deferred',?)",(asset,'r1',now+21600,key,now))
            db.execute("INSERT OR REPLACE INTO semantic_enrichment VALUES(?,?,'stopped',1,?,?)",(asset,'r1',key,now+21600))
            native.reconcile_recent_acquisition(db,now+1)
            assert db.execute('SELECT next_attempt FROM source_acquisition_failures').fetchone()[0]==deadline
            assert db.execute('SELECT next_attempt FROM indexing_progress').fetchone()[0]==deadline
            assert tuple(db.execute('SELECT state,next_attempt FROM semantic_enrichment').fetchone())==('stopped',now+21600)
            native.reconcile_recent_acquisition(db,now+62)
            assert tuple(db.execute('SELECT attempts,next_attempt FROM source_acquisition_failures').fetchone())==(1,deadline)
    asyncio.run(run())


def test_interest_is_scoped_bounded_and_never_reserves_or_clears_backoff(native):
    import time
    owner=native.pair('Mac')['agent_id'];other=native.pair('Other')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    assert not native.record_interest(other,'local1','r1','play')
    assert not native.record_interest(owner,'local1','stale','play')
    assert native.record_interest(owner,'local1','r1','search')
    assert native.record_interest(owner,'local1','r1','inspect')
    assert native.record_interest(owner,'local1','r1','search')
    with native.r.db() as db:
        r=db.execute('SELECT strength,first_requested,expires FROM intelligence_demand').fetchone()
        assert r[0]==4 and 1700<r[2]-r[1]<1810
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        db.execute('INSERT INTO source_acquisition_failures VALUES(?,?,?,?,?,?)',(owner,asset,'r1','source_network_required',1,time.time()+3600))
    assert native.record_interest(owner,'local1','r1','play')
    metrics=native.demand_metrics()
    assert metrics['retained_requests']==1
    assert metrics['ttfi_poster']['mean_seconds'] is None
    assert metrics['direct_sampled_understanding']['pending_or_unmeasured']==1
    with native.r.db() as db:
        assert db.execute('SELECT next_attempt FROM source_acquisition_failures').fetchone()[0]>time.time()+3500
        db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(owner,))
    assert not native.record_interest(owner,'local1','r1','select')



def test_interest_sqlite_contention_has_bounded_retry_and_preserves_owner(native,monkeypatch):
    import sqlite3
    owner=native.pair('Mac')['agent_id']
    native.discover(owner,reference())
    original=native.r.db
    from contextlib import contextmanager
    attempts=[]
    @contextmanager
    def contended():
        with original() as connection:
            class Db:
                def execute(self,sql,*args):
                    if sql=='BEGIN IMMEDIATE':
                        attempts.append(sql)
                        if len(attempts)<=2:raise sqlite3.OperationalError('database is locked')
                    return connection.execute(sql,*args)
            yield Db()
    monkeypatch.setattr(native.r,'db',contended)
    monkeypatch.setattr('bridge.native_agents.time.sleep',lambda seconds:None)
    assert native.record_interest(owner,'local1','r1','select')
    assert len(attempts)==3
    with original() as db:
        assert db.execute('SELECT count(*) FROM intelligence_demand').fetchone()[0]==1
    # A persistently locked writer cannot authorize or enqueue anything.
    attempts.clear()
    @contextmanager
    def fully_locked():
        with original() as connection:
            class Db:
                def execute(self,sql,*args):
                    if sql=='BEGIN IMMEDIATE':
                        attempts.append(sql)
                        raise sqlite3.OperationalError('database is busy')
                    return connection.execute(sql,*args)
            yield Db()
    monkeypatch.setattr(native.r,'db',fully_locked)
    assert not native.record_interest(owner,'local1','r1','select')
    assert len(attempts)==3
    with original() as db:
        assert db.execute('SELECT count(*) FROM intelligence_demand').fetchone()[0]==1


def test_demand_priority_retains_eligibility_and_fairness(native):
    import time
    owner=native.pair('Mac')['agent_id'];asset=native.discover(owner,reference())['assets'][0]['asset_id']
    assert native.record_interest(owner,'local1','r1','inspect')
    query="SELECT a.id,a.revision FROM media_assets a JOIN native_assets n ON n.asset_id=a.id WHERE a.id=?"
    with native.r.db() as db:
        choose=lambda:native.indexer.demand_candidate(db,query,[asset],'fixture')
        assert tuple(choose())==(asset,'r1')
        assert [choose(),choose(),choose()]==[None,None,None]
        assert tuple(choose())==(asset,'r1')
        db.execute('UPDATE intelligence_demand SET expires=0')
        native.indexer._demand_turns={}
        assert choose() is None
        db.execute('UPDATE intelligence_demand SET expires=?',(time.time()+100,))
        native.indexer._demand_turns={}
        assert native.indexer.demand_candidate(db,query+' AND 0',[asset],'fixture') is None


def test_search_interest_requires_independent_recording_support():
    from bridge.native_agents import qualified_search_interest
    def hit(local,route,score,predicate='description'):
        return {'localIdentifier':local,'revision':'r1','predicate':predicate,'routes':{route:{'signals':{'semantic':score}}}}
    rows=[hit('a','text',.7),hit('b','text',.7),hit('a','visual',.6),hit('b','visual',.1),
          hit('c','text',.9,'metadata'),hit('c','visual',.9),hit('d','text',.9),hit('d','visual',.9)]
    assert [r['localIdentifier'] for r in qualified_search_interest(rows)]==['a']


def test_capture_session_projection_connects_deferred_sources_without_analysis(native):
    from datetime import datetime,timezone
    from bridge.native_intelligence_inspection import related_evidence
    owner=native.pair('Mac')['agent_id'];foreign=native.pair('Other')['agent_id']
    stamp=int(datetime(2026,12,10,20,tzinfo=timezone.utc).timestamp()*1000)
    base=reference().model_dump()['assets'][0]
    items=[{**base,'local_identifier':f'session{i}','cloud_identifier':f'session{i}','creation_date_ms':stamp+i*60000} for i in range(3)]
    assets=native.discover(owner,Discovery(assets=items))['assets']
    ledger=native.production.relationship_ledger
    ledger.reconcile_capture_year(2026)
    a=assets[0]['asset_id']
    with native.r.db() as db:
        evidence=related_evidence(db,owner,a,'r1')
        assert len(evidence['edges'])==2
        assert all('event not confirmed' in e['predicate'] for e in evidence['edges'])
        assert {e['targetLocalIdentifier'] for e in evidence['edges']}=={'session1','session2'}
        assert related_evidence(db,foreign,a,'r1') is None
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM retrieval_records WHERE vector IS NOT NULL').fetchone()[0]==0
        db.execute("UPDATE media_assets SET revision='changed' WHERE id=?",(assets[1]['asset_id'],))
        assert related_evidence(db,owner,a,'r1') is None


def test_browser_interest_requires_operator_and_current_source(native):
    from fastapi import HTTPException
    pair=native.pair('Mac');asset=native.discover(pair['agent_id'],reference())['assets'][0]['asset_id']
    app=FastAPI()
    def owner(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native,owner)
    body={'asset_id':asset,'revision':'r1','action':'inspect'}
    with TestClient(app) as c:
        assert c.post('/api/media/interest',json=body).status_code==401
        assert c.post('/api/media/interest',json=body,headers={'Authorization':'Bearer '+pair['token']}).status_code==401
        assert c.post('/api/media/interest',json={**body,'revision':'old'},headers={'x-owner':'yes'}).json()=={'priority_recorded':False}
        assert c.post('/api/media/interest',json=body,headers={'x-owner':'yes'}).json()=={'priority_recorded':True}
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM intelligence_demand').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
