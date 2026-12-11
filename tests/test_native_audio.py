"""Native local-only audio lease and evidence regression."""
import time
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from test_native_agents import native,reference
from bridge.native_agents import install
from bridge.progressive import IndexingPolicy

def test_native_audio_opt_in_idle_lease_and_revocation(native):
    owner=native.pair('Mac')
    other=native.pair('Other')
    asset=native.discover(owner['agent_id'],reference())['assets'][0]['asset_id']
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native,auth)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
    base='/api/media/agent/audio'
    headers={'authorization':'Bearer '+owner['token']}
    foreign={'authorization':'Bearer '+other['token']}
    with TestClient(app) as c:
        assert c.post(base+'/claim').status_code==401
        assert c.post(base+'/claim',headers=headers).json()['reason']=='authorization_required'
        assert c.get('/api/media/audio/status',headers=headers).status_code==401
        assert c.post(base+'/grant',headers=headers,json={'enabled':True}).status_code==200
        native.keyword_busy=True
        assert c.post(base+'/claim',headers=headers).json()['reason']=='visual_or_interactive_busy'
        native.keyword_busy=False
        job=c.post(base+'/claim',headers=headers).json()['job']
        assert job['asset_id']==asset and job['network_allowed'] is False
        assert job['start_us']==0 and job['end_us']==10_000_000
        assert c.post(base+'/claim',headers=headers).json()['reason']=='capacity'
        url=base+'/'+job['lease']+'/receipt'
        sample={'state':'completed','bins':[{'start_us':0,'end_us':1_000_000,'rms':.3,'zero_crossing':.2,'bands':[.125]*8}]}
        assert c.post(url,headers=foreign,json=sample).status_code==409
        assert c.post(url,headers=headers,json={**sample,'bins':[dict(sample['bins'][0],end_us=11_000_000)]}).status_code==422
        assert c.post(url,headers=headers,json=sample).status_code==200
        assert c.post(url,headers=headers,json=sample).status_code==409
        result=c.get('/api/media/audio/status',headers={'x-owner':'yes'}).json()
        assert result['states']['completed']['chunks']==1 and not result['vectorization_required']
        assert c.post(base+'/grant',headers=headers,json={'enabled':False}).status_code==200
        assert c.get('/api/media/audio/status',headers={'x-owner':'yes'}).json()['states']=={}
        assert c.post(base+'/claim',headers=headers).json()['reason']=='authorization_required'

def test_audio_revision_and_stopped_work(native):
    from bridge.transcription import NativeAudio,AudioGrant,AudioReceipt
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    lane=NativeAudio(native)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True).model_dump_json(),))
    lane.grant(owner,AudioGrant(enabled=True))
    job=lane.claim(owner)['job']
    native.discover(owner,reference('r2'))
    with pytest.raises(HTTPException) as err:lane.receive(owner,job['lease'],AudioReceipt(state='no_track'))
    assert err.value.status_code==409
    with native.r.db() as db:
        db.execute("UPDATE audio_chunks SET lease_until=0")
        db.execute("UPDATE audio_admission SET updated=0")
        db.execute("INSERT INTO semantic_enrichment(asset_id,revision,state) VALUES(?,?,'stopped')",(asset,'r2'))
    assert lane.claim(owner)['job'] is None


def test_native_speech_receipt_and_event_audio_evidence(native):
    from bridge.transcription import NativeAudio,AudioGrant,AudioReceipt,event_audio_evidence,repair_speech_vectors,speech_record_active
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    lane=NativeAudio(native)
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True)
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(policy.model_dump_json(),))
    lane.grant(owner,AudioGrant(enabled=True,speech=True))
    job=lane.claim(owner)['job']
    assert job['speech'] and job['classify']
    assert lane.active(owner,job['lease'])
    native.keyword_busy=True
    assert not lane.active(owner,job['lease'])
    native.keyword_busy=False
    receipt=AudioReceipt(state='completed',bins=[
        dict(start_us=0,end_us=1_000_000,rms=.3,zero_crossing=.2,bands=[1]+[0]*7),
        dict(start_us=1_000_000,end_us=2_000_000,rms=.3,zero_crossing=.2,bands=[0,1]+[0]*6)],
        classification_state='completed',classifications=[dict(start_us=0,end_us=4_000_000,label='speech',confidence=.9)],
        speech_state='completed',words=[dict(start_us=0,end_us=1_000_000,text='Precision'),dict(start_us=1_000_000,end_us=2_500_000,text='machining')])
    lane.receive(owner,job['lease'],receipt)
    sources=[dict(asset_id=asset,revision='r1',capture_time_ms=0,duration_seconds=10)]
    with native.r.db() as db:
        evidence=event_audio_evidence(db,sources)
        assert evidence['observed_sources']==1 and len(evidence['boundaries'])==1
        assert not evidence['continuity_verified']
        identity,payload=db.execute("SELECT id,payload FROM retrieval_records WHERE id LIKE '%:speech:%'").fetchone()
        assert speech_record_active(db,identity,asset,'r1',__import__('json').loads(payload))
    assert repair_speech_vectors(native,policy)==1
    lane.grant(owner,AudioGrant(enabled=False))
    with native.r.db() as db:
        assert not speech_record_active(db,identity,asset,'r1',__import__('json').loads(payload))
        assert event_audio_evidence(db,sources)['observed_sources']==0
