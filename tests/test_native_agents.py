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
    assert not native.retrieval.can_access(asset,'personal_mcp')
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
