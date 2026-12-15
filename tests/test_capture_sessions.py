import json, sqlite3
from datetime import datetime
import pytest
from bridge.discovery_plans import capture_sessions, capture_timestamp
from bridge.native_agents import NativeAsset

def db_fixture():
    db=sqlite3.connect(':memory:')
    db.executescript("""
        CREATE TABLE media_assets(id,source,revision);
        CREATE TABLE media_agents(id,revoked);
        CREATE TABLE native_assets(asset_id,agent_id,local_id,payload);
        CREATE TABLE indexing_policy(id,payload);
        INSERT INTO indexing_policy VALUES(1,'{}');
        INSERT INTO media_agents VALUES('owner',0),('revoked',1),('other',0);
    """)
    return db

def add(db,asset,stamp,*,agent='owner',revision='r1',current='r1',capture='unknown',typed=None,existing=False):
    if not existing:db.execute("INSERT INTO media_assets VALUES(?,'apple_photos',?)",(asset,current))
    payload={'local_identifier':asset+'-'+agent,'revision':revision,'media_type':'video','duration':10,
             'filename':stamp+' · clip.mov','capture_kind':capture}
    if typed is not None:payload['creation_date_ms']=typed
    db.execute("INSERT INTO native_assets VALUES(?,?,?,?)",(asset,agent,payload['local_identifier'],json.dumps(payload)))

def ms(stamp):
    return int(datetime.fromisoformat(stamp.replace('Z','+00:00')).timestamp()*1000)

def test_unindexed_dates_form_chronological_candidates():
    db=db_fixture()
    a='2024-12-25T10:00:00Z';b='2024-12-25T10:12:00Z';c='2024-12-25T15:00:00Z'
    add(db,'one',a,typed=ms(a)+123);add(db,'two',b);add(db,'solo',c)
    add(db,'stale',a,revision='r0');add(db,'revoked',a,agent='revoked');add(db,'screen',a,capture='screen_recording')
    add(db,'unknown','Photos')
    result=capture_sessions(db,ms('2024-12-25T00:00:00Z'),ms('2024-12-26T00:00:00Z'))
    assert result['eligible_videos']==4 and result['unknown_capture_time']==1
    assert result['dated_in_range']==3 and result['session_count']==1
    assert [x['asset_id'] for x in result['sessions'][0]['sources']]==['one','two']
    assert result['sessions'][0]['sources'][0]['time_basis']=='typed_provider_creation_date'
    assert result['sessions'][0]['sources'][1]['time_basis']=='legacy_provider_display_prefix'
    assert result['sessions'][0]['requires_review'] and not result['execution_authorized']
    assert result==capture_sessions(db,ms('2024-12-25T00:00:00Z'),ms('2024-12-26T00:00:00Z'))

def test_conflicting_sources_and_bounds():
    db=db_fixture()
    a='2024-12-25T10:00:00Z';b='2024-12-25T10:12:00Z'
    add(db,'one',a);add(db,'one',b,agent='other',existing=True);add(db,'two',b)
    result=capture_sessions(db,ms('2024-12-25T00:00:00Z'),ms('2024-12-26T00:00:00Z'))
    assert result['conflicting_capture_time']==1 and result['sessions']==[]
    with pytest.raises(ValueError):capture_sessions(db,0,400*86400000)
    assert capture_timestamp({'filename':a+' · clip.mov','creation_date_ms':True}) is None
    assert capture_timestamp({'filename':'2024-02-30T10:00:00Z · clip.mov'}) is None
    with pytest.raises(ValueError):NativeAsset(local_identifier='x',revision='r1',filename='x',duration=1,width=1,height=1,creation_date_ms=True)

def test_capture_gap_uses_end_of_long_recording_and_prior_coverage():
    db=db_fixture()
    for asset,stamp in [('long','2024-12-25T10:00:00Z'),('overlap','2024-12-25T10:05:00Z'),
                        ('resume','2024-12-25T10:42:00Z'),('later','2024-12-25T11:20:00Z')]:
        add(db,asset,stamp)
    db.execute("UPDATE native_assets SET payload=json_set(payload,'$.duration',2400) WHERE asset_id='long'")
    result=capture_sessions(db,ms('2024-12-25T00:00:00Z'),ms('2024-12-26T00:00:00Z'),gap_minutes=5)
    assert [[s['asset_id'] for s in g['sources']] for g in result['sessions']]==[['long','overlap','resume']]
    from bridge.discovery_plans import geographic_groups
    sources=[dict(asset_id=str(i),revision='r1',capture_time_ms=i*60000,duration_seconds=d,
                  _location=(0,0,10)) for i,d in [(0,2400),(5,10),(42,10),(80,10)]]
    groups=geographic_groups(sources)['sessions']
    assert [[s['asset_id'] for s in g['sources']] for g in groups]==[['0','5','42']]


def test_context_fuses_distinct_current_assets_across_years():
    from bridge.discovery_plans import contextual_candidates
    db=db_fixture()
    add(db,'old','2021-04-03T10:00:00Z')
    add(db,'new','2026-04-03T10:00:00Z')
    add(db,'revoked','2026-04-03T10:01:00Z',agent='revoked')
    add(db,'screen','2026-04-03T10:02:00Z',capture='screen_recording')
    db.executescript("""CREATE TABLE retrieval_records(id,asset_id,revision,provider,payload,vector);
        CREATE TABLE context_nodes(node_id,active);""")
    hits=[]
    for asset,node,rev,predicate in [('new','n1','r1','sampled_video_description'),('new','n2','r1','visible_frame_description'),
            ('old','o1','r1','visible_frame_description'),('old','old-stale','r0','visible_frame_description'),
            ('revoked','r1','r1','visible_frame_description'),('screen','s1','r1','visible_frame_description'),
            ('new','metadata','r1','metadata')]:
        db.execute("INSERT INTO retrieval_records VALUES(?,?,?,'apple_photos',?,?)",(node,asset,rev,json.dumps({'predicate':predicate,'value':'Fabricating a bracket','start_seconds':1,'end_seconds':2}),b'fixture'))
        hits.append({'asset_id':asset,'revision':rev,'node_id':node})
    db.execute("INSERT INTO retrieval_records VALUES('o:visual:0','old','r1','apple_photos','{}',?)",(b'fixture',))
    result=contextual_candidates(db,{'text':{'matches':hits},'visual':{'matches':[{'asset_id':'old','revision':'r1','node_id':'o:visual:0'}]}})
    assert [x['asset_id'] for x in result['sources']]==['old','new']
    assert len(result['sources'][0]['evidence'])==2
    assert len(result['sources'][1]['evidence'])==2
    assert result['sources'][0]['rank_signals']=={'text':3,'visual':1}
    assert not result['event_verified'] and not result['execution_authorized']
    # Nearest neighbors alone must not turn unrelated scenes into a named project.
    db.execute("UPDATE retrieval_records SET payload=json_set(payload,'$.value','A kitchen guest wearing a gaming controller shirt') WHERE asset_id='new'")
    db.execute("UPDATE retrieval_records SET payload=json_set(payload,'$.value','Wiring a CNC controller cabinet') WHERE id='o1'")
    grounded=contextual_candidates(db,{'text':{'matches':hits},'visual':{'matches':[{'asset_id':'new','revision':'r1','node_id':'n1'}]}},discovery_type='project',query='CNC controller')
    assert [s['asset_id'] for s in grounded['sources']]==['old']
    assert contextual_candidates(db,{'text':{'matches':hits}},discovery_type='project',query='recital')['sources']==[]
    db.execute("INSERT INTO context_nodes VALUES('o1',0),('o:visual:0',0)")
    result=contextual_candidates(db,{'text':{'matches':hits},'visual':{'matches':[{'asset_id':'old','revision':'r1','node_id':'o:visual:0'}]}})
    assert [x['asset_id'] for x in result['sources']]==['new']

def test_sampled_frame_review_context_is_explicit_and_speech_is_not_extended():
    from bridge.discovery_plans import contextual_delivery
    sources=[dict(asset_id='a',revision='r1',duration_seconds=10,evidence=[
        dict(record_id='frame',channel='text',modality='visual',start_seconds=2,end_seconds=2,excerpt='CNC controller',provenance='sampled_frame'),
        dict(record_id='speech',channel='text',modality='speech',start_seconds=6,end_seconds=8,excerpt='Original words',provenance='apple_speech_on_device')])]
    sources[0]['evidence'].reverse()  # Retrieval rank can return later speech first.
    scenes=contextual_delivery(sources)['scene_intervals']
    assert (scenes[0]['start_us'],scenes[0]['end_us'])==(500000,3500000)
    assert scenes[0]['interval_basis']=='sampled_frame_review_context'
    assert scenes[0]['evidence_start_seconds']==scenes[0]['evidence_end_seconds']==2
    assert (scenes[1]['start_us'],scenes[1]['end_us'])==(6000000,8000000)
    assert scenes[1]['interval_basis']=='observed_interval'


def test_durable_capture_collections_revalidate_on_read(tmp_path):
    from contextlib import contextmanager
    from bridge.discovery_plans import RelationshipLedger
    path=tmp_path/'relationships.sqlite'
    class Runtime:
        @contextmanager
        def db(self):
            db=sqlite3.connect(path)
            try:
                with db:yield db
            finally:db.close()
    r=Runtime()
    with r.db() as db:
        fixture=db_fixture()
        fixture.backup(db);fixture.close()
        add(db,'a','2024-12-25T10:00:00Z')
        add(db,'b','2024-12-25T10:12:00Z')
        add(db,'c','2024-12-25T10:15:00Z')
    ledger=RelationshipLedger(r)
    assert ledger.reconcile_capture_year(2024)['candidates']==1
    first=ledger.list()['relationships'][0]
    assert len(first['sources'])==3 and not first['event_verified']
    assert ledger.reconcile_capture_year(2024)['candidates']==1
    assert RelationshipLedger(r).list()['relationships'][0]['relationship_id']==first['relationship_id']
    with r.db() as db:
        db.execute("UPDATE media_assets SET revision='r2' WHERE id='c'")
    assert ledger.list()['relationships']==[]
    assert ledger.reconcile_capture_year(2024)['candidates']==1
    updated=ledger.list()['relationships'][0]
    assert len(updated['sources'])==2 and updated['relationship_id']!=first['relationship_id']
    with r.db() as db:
        assert db.execute("SELECT count(*) FROM contextual_relationships WHERE state='superseded'").fetchone()[0]==1
        db.execute("UPDATE media_agents SET revoked=1 WHERE id='owner'")
    assert ledger.list()['relationships']==[]

def test_context_collection_rejects_changed_evidence(tmp_path):
    from contextlib import contextmanager
    from bridge.discovery_plans import RelationshipLedger,contextual_candidates
    path=tmp_path/'context.sqlite'
    class Runtime:
        @contextmanager
        def db(self):
            db=sqlite3.connect(path)
            try:
                with db:yield db
            finally:db.close()
    r=Runtime()
    with r.db() as db:
        fixture=db_fixture();fixture.backup(db);fixture.close()
        add(db,'old','2021-04-03T10:00:00Z')
        add(db,'new','2026-04-03T10:00:00Z')
        db.executescript("CREATE TABLE retrieval_records(id,asset_id,revision,provider,payload,vector);CREATE TABLE context_nodes(node_id,active);")
        for asset in ('old','new'):
            db.execute("INSERT INTO retrieval_records VALUES(?,?,'r1','apple_photos',?,?)",
                       (asset,asset,json.dumps({'predicate':'sampled_video_description','value':'fixture project'}),b'fixture'))
    ledger=RelationshipLedger(r)
    with r.db() as db:
        hits=[{'asset_id':asset,'revision':'r1','node_id':asset} for asset in ('new','old')]
        result=contextual_candidates(db,{'text':{'matches':hits}})
        key=ledger.save_context(db,result,'fixture project')
        assert ledger.save_context(db,result,'fixture project')==key
    group=RelationshipLedger(r).list('contextual_collection_candidate')['relationships'][0]
    assert group['relationship_id']==key
    assert [x['asset_id'] for x in group['sources']]==['old','new']
    assert group['sources'][0]['evidence'][0]['excerpt']=='fixture project'
    assert group['sources'][0]['scene_intervals']==[]  # No timestamp means no invented scene.
    with r.db() as db:
        db.execute("UPDATE retrieval_records SET vector=? WHERE id='old'",(b'changed',))
    assert ledger.list()['relationships']==[]


@pytest.mark.parametrize('start,end,duration',[(True,2,10),(1,float('nan'),10),(1,11,10),(1,2,None)])
def test_context_scenes_require_valid_source_bounded_intervals(start,end,duration):
    from bridge.discovery_plans import contextual_evidence,contextual_delivery
    source={'asset_id':'a','revision':'r1','duration_seconds':duration,'evidence':[contextual_evidence(
        {'modality':'audio','start_seconds':start,'end_seconds':end,'value':'An authentic complete passage'},'receipt:speech:0','text')]}
    delivered=contextual_delivery([source])
    assert delivered['scene_intervals']==[] and source['scene_intervals']==[]
    assert source['evidence'][0]['excerpt']=='An authentic complete passage'


def test_location_contract_rejects_invalid_or_nonvideo_metadata():
    from bridge.native_agents import LocationObservation
    loc=LocationObservation(state='observed',latitude=1.123456,longitude=2.987654,accuracy_m=10)
    assert loc.latitude==1.1235 and loc.longitude==2.9877
    for kwargs in ({'state':'observed','latitude':91,'longitude':0},
                   {'state':'observed','latitude':True,'longitude':0},
                   {'state':'observed','latitude':0},
                   {'state':'observed','latitude':0,'longitude':0,'accuracy_m':-1},
                   {'state':'unavailable','latitude':0,'longitude':0}):
        with pytest.raises(ValueError):LocationObservation(**kwargs)
    with pytest.raises(ValueError):
        NativeAsset(local_identifier='x',revision='r1',filename='x',duration=0,width=1,height=1,
                    media_type='image',location_observation=loc)

def test_spatiotemporal_candidates_and_location_invalidation(tmp_path):
    from contextlib import contextmanager
    from bridge.discovery_plans import RelationshipLedger
    path=tmp_path/'geo.sqlite'
    class Runtime:
        @contextmanager
        def db(self):
            db=sqlite3.connect(path)
            try:
                with db:yield db
            finally:db.close()
    r=Runtime()
    with r.db() as db:
        fixture=db_fixture();fixture.backup(db);fixture.close()
        for asset,stamp,lat,lon,accuracy in (
            ('a','2024-12-25T10:00:00Z',0,179.999,10),
            ('b','2024-12-25T10:04:00Z',0,-179.999,10),
            ('c','2024-12-25T10:05:00Z',1,1,10),
            ('d','2024-12-25T10:06:00Z',0,179.999,600),
            ('e','2024-12-25T11:00:00Z',0,179.999,10),
            ('f','2024-12-25T10:01:00Z',None,None,None)):
            add(db,asset,stamp)
            if lat is not None:
                obs={'state':'observed','latitude':lat,'longitude':lon,'accuracy_m':accuracy}
                db.execute("UPDATE native_assets SET payload=json_set(payload,'$.location_observation',json(?)) WHERE asset_id=?",(json.dumps(obs),asset))
    ledger=RelationshipLedger(r)
    result=ledger.reconcile_capture_year(2024)
    assert result['located_videos']==5 and result['usable_locations']==4 and result['geo_candidates']==1
    group=ledger.list('spatiotemporal_session_candidate')['relationships'][0]
    assert [x['asset_id'] for x in group['sources']]==['a','b']
    assert group['radius_m']==500 and group['gap_minutes']==5
    assert 'location_fingerprint' not in json.dumps(group) and 'latitude' not in json.dumps(group)
    assert ledger.list('recording_session_candidate')['relationships']
    with r.db() as db:
        db.execute("UPDATE native_assets SET payload=json_remove(payload,'$.location_observation') WHERE asset_id='b'")
    assert ledger.list('spatiotemporal_session_candidate')['relationships']==[]
    assert ledger.reconcile_capture_year(2024)['geo_candidates']==0
    assert ledger.list('recording_session_candidate')['relationships']
