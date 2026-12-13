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
