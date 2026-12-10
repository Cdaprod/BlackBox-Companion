import json
import sqlite3
from array import array
from bridge.native_intelligence_inspection import selected_evidence, overview, query_budget, InspectionBudgetExceeded

def fixture():
    db=sqlite3.connect(':memory:')
    db.executescript("""
    CREATE TABLE media_assets(id,source,revision);
    CREATE TABLE media_agents(id,revoked);
    CREATE TABLE native_assets(agent_id,local_id,asset_id,payload);
    CREATE TABLE media_analysis(key,asset_id,revision,state,updated REAL,result TEXT);
    CREATE TABLE native_jobs(key,agent_id,payload,lease_until REAL DEFAULT 0);
    CREATE TABLE retrieval_records(id,asset_id,revision,provider,level,space,vector,payload);
    CREATE TABLE context_nodes(node_id,active);
    CREATE TABLE media_relationships(id,payload);
    INSERT INTO media_assets VALUES('asset','apple_photos','r1');
    INSERT INTO media_agents VALUES('owner',0),('other',0);
    """)
    space=json.dumps({'model':'fixture','revision':'1','dimensions':3,'modality':'visual'})
    payload=json.dumps({'coverage':'sampled_frames','epistemic_state':'observed','start_seconds':2})
    for agent,local,key in [('owner','a','key1'),('other','b','key2')]:
        db.execute('INSERT INTO native_assets VALUES(?,?,?,?)',(agent,local,'asset',json.dumps({'revision':'r1','duration':10})))
        db.execute('INSERT INTO media_analysis(key,asset_id,revision,state) VALUES(?,?,?,?)',(key,'asset','r1','completed'))
        db.execute('INSERT INTO native_jobs(key,agent_id,payload) VALUES(?,?,?)',(key,agent,json.dumps({'local_identifier':local})))
        db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?,?,?,?,?)',(key+':visual:0','asset','r1','apple_photos','L3',space,array('f',[1,0,0]).tobytes(),payload))
    return db

def test_scoped_current_revision():
    db=fixture()
    result=selected_evidence(db,'owner','a','r1')
    assert result['embedding']['recordID']=='key1:visual:0'
    assert result['embedding']['coordinates']==[1,0,0]
    assert len(result['temporal']['observations'])==1
    assert result['temporal']['observations'][0]['id']=='key1:visual:0'
    assert selected_evidence(db,'owner','b','r1') is None
    assert selected_evidence(db,'owner','a','r0') is None
    db.execute("UPDATE media_agents SET revoked=1 WHERE id='owner'")
    assert selected_evidence(db,'owner','a','r1') is None

def test_inactive_invalid_and_incomplete():
    db=fixture()
    db.execute("INSERT INTO context_nodes VALUES('key1:visual:0',0)")
    assert selected_evidence(db,'owner','a','r1')['embedding'] is None
    db.execute("DELETE FROM context_nodes")
    db.execute("UPDATE media_analysis SET state='running' WHERE key='key1'")
    assert selected_evidence(db,'owner','a','r1')['embedding'] is None
    db.execute("UPDATE media_analysis SET state='completed' WHERE key='key1'")
    db.execute("UPDATE retrieval_records SET vector=? WHERE id='key1:visual:0'",(array('f',[float('nan'),0,0]).tobytes(),))
    assert selected_evidence(db,'owner','a','r1')['embedding'] is None

def test_overview_scoped_projection_and_union():
    db=fixture()
    db.execute('CREATE TABLE indexing_policy(id,payload)')
    db.execute('INSERT INTO indexing_policy VALUES(1,?)',(json.dumps({'include_screen_media':False}),))
    db.execute('UPDATE native_assets SET payload=json_set(payload,\'$.media_type\',\'video\')')
    db.execute("INSERT INTO retrieval_records SELECT 'key1:1',asset_id,revision,provider,level,space,vector,json_set(payload,'$.predicate','visible_frame_description') FROM retrieval_records WHERE id='key1:visual:0'")
    result=overview(db,'owner')
    assert result['eligibleVideos']==1
    counts={v['layer']:v['present'] for v in result['coverage']}
    assert counts['L3 visual']==counts['L3 text']==counts['L3 union']==1
    unified=result['unifiedCoverage']
    assert unified['withEvidence']==1 and unified['missing']==0
    assert sum(t['count'] for t in unified['tiers'])==1
    assert next(t['count'] for t in unified['tiers'] if t['id']=='sampled')==1
    assert len(result['projection']['points'])==1
    assert result['projection']['population']==1
    assert result['projection']['points'][0]['id']!='key1:visual:0'
    assert result['projection']['points']==overview(db,'owner')['projection']['points']
    db.execute("UPDATE media_agents SET revoked=1 WHERE id='owner'")
    result=overview(db,'owner')
    assert result['eligibleVideos']==0 and result['projection'] is None

def test_relationship_requires_both_current_owned_records():
    db=fixture()
    db.execute("INSERT INTO media_assets VALUES('target','apple_photos','r2')")
    db.execute("INSERT INTO native_assets VALUES('owner','c','target',?)",(json.dumps({'revision':'r2'}),))
    db.execute("INSERT INTO media_analysis(key,asset_id,revision,state) VALUES('key3','target','r2','completed')")
    db.execute("INSERT INTO native_jobs(key,agent_id,payload) VALUES('key3','owner',?)",(json.dumps({'local_identifier':'c'}),))
    db.execute("INSERT INTO retrieval_records SELECT 'key3:visual:0','target','r2',provider,level,space,vector,payload FROM retrieval_records WHERE id='key1:visual:0'")
    space=db.execute("SELECT space FROM retrieval_records WHERE id='key1:visual:0'").fetchone()[0]
    relation={'kind':'visual_neighbors','asset_id':'asset','revision':'r1','space':space,'node_id':'key1:visual:0',
              'neighbors':[{'asset_id':'target','revision':'r2','node_id':'key3:visual:0','similarity':.9}]}
    db.execute("INSERT INTO media_relationships VALUES('visual-neighbors:asset',?)",(json.dumps(relation),))
    edges=selected_evidence(db,'owner','a','r1')['relationships']['edges']
    assert len(edges)==1 and edges[0]['targetLocalIdentifier']=='c'
    db.execute("INSERT INTO native_assets VALUES('owner','duplicate','target',?)",(json.dumps({'revision':'r2'}),))
    assert selected_evidence(db,'owner','a','r1')['relationships']['edges'][0]['targetLocalIdentifier'] is None
    db.execute("DELETE FROM native_assets WHERE local_id='duplicate'")
    db.execute("UPDATE native_jobs SET agent_id='other' WHERE key='key3'")
    assert selected_evidence(db,'owner','a','r1')['relationships']['edges']==[]
    db.execute("UPDATE native_jobs SET agent_id='owner' WHERE key='key3'")
    db.execute("UPDATE media_assets SET revision='r3' WHERE id='target'")
    assert selected_evidence(db,'owner','a','r1')['relationships']['edges']==[]
    db.execute("INSERT INTO context_nodes VALUES('key1:visual:0',0)")
    assert selected_evidence(db,'owner','a','r1')['relationships'] is None

def test_temporal_and_historical_measurement_provenance():
    import time
    db=fixture()
    report={'asset_id':'asset','revision':'r1','purpose':'direct_perception',
            'space':{'model':'fixture','revision':'1','runtime':'test'},
            'batch_receipt':{'jobs':2,'images':6,'model_timing':{'service_ms':42}}}
    db.execute("UPDATE media_analysis SET updated=?,result=? WHERE key='key1'",(time.time(),json.dumps(report)))
    o={'asset_id':'asset','content_revision':'r1','analysis_key':'key1','coverage':'sampled_frames',
       'epistemic_state':'inferred','predicate':'sampled_visual_change','value':'Visible change between samples',
       'start_seconds':1,'end_seconds':3,'evidence_ids':['proof']}
    db.execute("INSERT INTO retrieval_records VALUES('key1:2','asset','r1','apple_photos','L2','',NULL,?)",(json.dumps(o),))
    result=selected_evidence(db,'owner','a','r1')
    assert result['inferenceHistory'][0]['elapsedMilliseconds']==42
    assert result['inferenceHistory'][0]['kind']=='encoderService'
    assert result['inferenceHistory'][0]['batchImages'] is None
    assert any(x['kind']=='inferredChange' for x in result['temporal']['observations'])
    o['content_revision']='r0'
    db.execute("UPDATE retrieval_records SET payload=? WHERE id='key1:2'",(json.dumps(o),))
    assert not any(x['kind']=='inferredChange' for x in selected_evidence(db,'owner','a','r1')['temporal']['observations'])
    db.execute("UPDATE native_jobs SET agent_id='other' WHERE key='key1'")
    assert selected_evidence(db,'owner','a','r1')['inferenceHistory']==[]

def test_query_budget_and_browser_only_exclusion():
    db=fixture()
    db.commit()
    with query_budget(db):
        assert selected_evidence(db,'owner','a','r1')['embedding'] is not None
    assert not db.in_transaction
    try:
        with query_budget(db,seconds=-1):
            db.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<100000) SELECT sum(i) FROM n").fetchone()
        raise AssertionError('query budget was not enforced')
    except InspectionBudgetExceeded:
        pass
    assert not db.in_transaction and db.execute('SELECT 1').fetchone()==(1,)
    db.execute("UPDATE native_jobs SET payload=json_set(payload,'$.sampling.browser_only',1) WHERE key='key1'")
    result=selected_evidence(db,'owner','a','r1')
    assert result['embedding'] is None and result['inferenceHistory']==[]

def test_nested_sql_callback_budget_is_classified_and_connection_recovers():
    import pytest
    db=sqlite3.connect(':memory:')
    def nested():
        return db.execute('WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<100000) SELECT sum(i) FROM n').fetchone()[0]
    db.create_function('nested',0,nested)
    with pytest.raises(InspectionBudgetExceeded):
        with query_budget(db,seconds=-1):
            db.execute('SELECT nested()').fetchone()
    assert not db.in_transaction and db.execute('SELECT 1').fetchone()==(1,)
    db.create_function('broken',0,lambda:1/0)
    with pytest.raises(sqlite3.OperationalError,match='user-defined function'):
        with query_budget(db):
            db.execute('SELECT broken()').fetchone()

def prepared_fixture():
    from bridge.frame_caption_admission import SCHEMA, Candidate, VERSION, PRODUCER, PROMPT_DIGEST, SPACE
    import hashlib,time
    db=fixture()
    db.executescript(SCHEMA)
    db.execute('CREATE TABLE indexing_policy(id,payload)')
    db.execute('INSERT INTO indexing_policy VALUES(1,?)',(json.dumps({'include_screen_media':False}),))
    db.execute("UPDATE native_assets SET payload=json_set(payload,'$.media_type','video')")
    # A caption-only asset deliberately has no media_analysis or native_jobs row.
    asset='a'*64; local='caption-local'; rev='r2'; derivative='b'*64
    db.execute("INSERT INTO media_assets VALUES(?,'apple_photos',?)",(asset,rev))
    db.execute("INSERT INTO native_assets VALUES('owner',?,?,?)",(local,asset,json.dumps({'revision':rev,'duration':10,'media_type':'video','local_identifier':local})))
    def publish(stamp,mode):
        key=hashlib.sha256(json.dumps([VERSION,'owner',asset,rev,stamp,derivative,PRODUCER,PROMPT_DIGEST],separators=(',',':')).encode()).hexdigest()
        candidate=Candidate.parse(dict(id=key,owner='owner',asset=asset,revision=rev,seconds=stamp,derivative_sha256=derivative,producer=PRODUCER,prompt_digest=PROMPT_DIGEST,caption='A blue rectangle fills the image'))
        payload=dict(schema_version=1,asset_id=asset,content_revision=rev,analysis_key=key,representation='thumbnail',
            representation_revision='prepared-sha256:'+derivative,level='L3',start_seconds=stamp,end_seconds=stamp,
            predicate='visible_frame_description',value=candidate.caption,epistemic_state='inferred',
            evidence_ids=['sha256:'+derivative],coverage='sampled_frames',producer=PRODUCER)
        db.execute('INSERT INTO prepared_caption_lineage VALUES(?,?,?,?,?,?,?,?,?,?)',(candidate.record_id,'owner',asset,rev,local,stamp,derivative,candidate.review_digest,'active',time.time()))
        db.execute('INSERT INTO prepared_caption_admission_receipts VALUES(?,?,?,?)',(candidate.record_id,mode,'c'*64 if mode=='model_inferred' else None,time.time()))
        db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?,?,?,?,?)',(candidate.record_id,asset,rev,'apple_photos','L3',json.dumps(SPACE,sort_keys=True),array('f',[1]+[0]*383).tobytes(),json.dumps(payload)))
        return candidate.record_id
    ids=[publish(2.0,'model_inferred'),publish(5,'reviewed')]
    return db,asset,local,rev,ids

def test_prepared_publication_without_native_jobs():
    db,asset,local,rev,ids=prepared_fixture()
    result=selected_evidence(db,'owner',local,rev)
    assert result['embedding'] is None and result['inferenceHistory']==[]
    assert [x['id'] for x in result['preparedCaptions']]==ids
    assert [x['admissionMode'] for x in result['preparedCaptions']]==['model_inferred','reviewed']
    assert all(x['embedding']['space']['dimensions']==384 for x in result['preparedCaptions'])
    assert {x['kind'] for x in result['temporal']['observations']}=={'preparedCaption'}
    snapshot=overview(db,'owner')
    counts={x['layer']:x['present'] for x in snapshot['coverage']}
    assert snapshot['eligibleVideos']==2 and counts['L3 visual']==1 and counts['L3 text']==1 and counts['L3 union']==2
    assert snapshot['projection']['space']['dimensions']==3 and snapshot['captionProjection']['space']['dimensions']==384
    assert len(snapshot['captionProjection']['points'])==2
    assert overview(db,'other')['captionProjection'] is None
    assert selected_evidence(db,'other',local,rev) is None

def test_batched_caption_slots_share_authority_and_preserve_order():
    import pytest
    from bridge.native_intelligence_inspection import caption_timestamps_covered
    db,asset,local,revision,ids=prepared_fixture()
    statements=[];db.set_trace_callback(statements.append)
    slots=[2,5,1,2.0005,5.02]
    assert caption_timestamps_covered(db,'owner',asset,revision,slots)==[True,True,False,True,False]
    db.set_trace_callback(None)
    assert sum(s.startswith('WITH eligible AS') for s in statements)==1
    assert caption_timestamps_covered(db,'other',asset,revision,slots)==[False]*5
    assert caption_timestamps_covered(db,'owner',asset,'stale',slots)==[False]*5
    db.execute('INSERT INTO context_nodes VALUES(?,0)',(ids[0],))
    assert caption_timestamps_covered(db,'owner',asset,revision,[2,5])==[False,True]
    assert caption_timestamps_covered(db,'owner',asset,revision,[])==[]
    for invalid in ([True],[float('nan')],[1]*25):
        with pytest.raises(ValueError):caption_timestamps_covered(db,'owner',asset,revision,invalid)

def test_prepared_lineage_rejects_stale_revoked_tampered_and_unreceipted():
    db,asset,local,rev,ids=prepared_fixture()
    def excluded():
        assert selected_evidence(db,'owner',local,rev)['preparedCaptions']==[]
        snapshot=overview(db,'owner')
        assert snapshot['captionProjection'] is None
        assert next(x['present'] for x in snapshot['coverage'] if x['layer']=='L3 text')==0
    db.execute("UPDATE prepared_caption_lineage SET state='superseded'")
    excluded()
    db.execute("UPDATE prepared_caption_lineage SET state='active'")
    db.execute("UPDATE retrieval_records SET payload=json_set(payload,'$.value','A forged caption fills the image') WHERE asset_id=?",(asset,))
    excluded()
    db,asset,local,rev,ids=prepared_fixture()
    db.execute('DELETE FROM prepared_caption_admission_receipts')
    excluded()
    db,asset,local,rev,ids=prepared_fixture()
    db.execute("UPDATE media_agents SET revoked=1 WHERE id='owner'")
    assert selected_evidence(db,'owner',local,rev) is None and overview(db,'owner')['captionProjection'] is None
    db,asset,local,rev,ids=prepared_fixture()
    db.execute("UPDATE media_assets SET revision='r3' WHERE id=?",(asset,))
    assert selected_evidence(db,'owner',local,rev) is None and overview(db,'owner')['captionProjection'] is None

if __name__ == '__main__':
    test_scoped_current_revision()
    test_inactive_invalid_and_incomplete()
    test_overview_scoped_projection_and_union()
    test_relationship_requires_both_current_owned_records()
    test_temporal_and_historical_measurement_provenance()
    test_query_budget_and_browser_only_exclusion()
    test_prepared_publication_without_native_jobs()
    test_prepared_lineage_rejects_stale_revoked_tampered_and_unreceipted()
    print('8 scoped inspection suites passed')


def test_overview_shared_queue_and_expired_source_lease_are_not_active():
    import time
    db=fixture()
    db.execute('CREATE TABLE indexing_policy(id,payload)')
    db.execute("INSERT INTO indexing_policy VALUES(1,'{}')")
    db.execute("UPDATE native_assets SET payload=json_set(payload,'$.media_type','video')")
    for key,state,lease in [('waiting','queued',0),('active','sampling',time.time()+120),('expired','sampling',time.time()-5),('inference','running',0)]:
        db.execute('INSERT INTO media_analysis(key,asset_id,revision,state) VALUES(?,?,?,?)',(key,'asset','r1',state))
        db.execute('INSERT INTO native_jobs(key,agent_id,payload,lease_until) VALUES(?,?,?,?)',(key,'owner',json.dumps({'local_identifier':'a'}),lease))
    stages={r['id']:r for r in overview(db,'owner')['stages']}
    assert stages['queue']['queued']==1 and stages['queue']['active'] is None
    assert stages['sampling']['active']==1 and stages['sampling']['queued'] is None
    assert stages['running']['active']==1 and stages['running']['queued'] is None
    assert stages['expired_sampling']['queued']==1 and stages['expired_sampling']['active'] is None


def test_poster_overview_keeps_timestamp_free_evidence_separate():
    import time
    from bridge.prepared_poster_worker import SCHEMA, SPACE_JSON, identity
    db=fixture()
    db.executescript(SCHEMA)
    db.execute('CREATE TABLE indexing_policy(id,payload)')
    db.execute("INSERT INTO indexing_policy VALUES(1,'{}')")
    db.execute("UPDATE native_assets SET payload=json_set(payload,'$.media_type','video','$.local_identifier',local_id)")
    db.execute("DELETE FROM retrieval_records")
    sha='a'*64
    def add(owner,local,stamp):
        key=identity(owner,'asset','r1',local,sha)
        payload={'predicate':'poster_image_embedding','coverage':'poster_only',
                 'representation_revision':'prepared-sha256:'+sha,'evidence_ids':['sha256:'+sha]}
        db.execute('INSERT INTO prepared_poster_lineage VALUES(?,?,?,?,?,?,?,?)',(key,owner,'asset','r1',local,sha,'active',stamp))
        db.execute('INSERT INTO retrieval_records VALUES(?,?,?,?,?,?,?,?)',(key,'asset','r1','apple_photos','L0',SPACE_JSON,array('f',[1.0]+[0.0]*255).tobytes(),json.dumps(payload)))
        return key
    key=add('owner','a',time.time()-10)
    add('other','b',time.time()-10)
    statements=[]
    db.set_trace_callback(statements.append)
    result=overview(db,'owner')
    db.set_trace_callback(None)
    assert sum('posters AS MATERIALIZED' in s for s in statements)==1, 'Poster aggregate must share the existing cohort'
    assert all(row['present']==0 for row in result['coverage'])
    poster=result['posterEvidence']
    assert (poster['present'],poster['eligible'],poster['vectors'],poster['committedLastHour'])==(1,1,1,1)
    assert poster['projection']['population']==1
    assert result['unifiedCoverage']['withEvidence']==1
    assert next(t['count'] for t in result['unifiedCoverage']['tiers'] if t['id']=='posterVisual')==1
    assert result['projection'] is None
    selected=selected_evidence(db,'owner','a','r1')
    assert selected['temporal'] is None and selected['embedding'] is None
    assert selected['posterEmbedding']['recordID']==key
    assert selected['posterEmbedding']['space']['dimensions']==256
    assert selected['posterDescription'] is None
    db.execute('UPDATE prepared_poster_lineage SET created=? WHERE id=?',(time.time()-3700,key))
    assert overview(db,'owner')['posterEvidence']['committedLastHour']==0
    db.execute("UPDATE retrieval_records SET payload=json_set(payload,'$.start_seconds',0) WHERE id=?",(key,))
    assert overview(db,'owner')['posterEvidence']['vectors']==0
    assert overview(db,'owner')['unifiedCoverage']['missing']==1
    db.execute("UPDATE media_agents SET revoked=1 WHERE id='other'")
    assert overview(db,'other')['posterEvidence']['vectors']==0


def test_current_video_coverage_is_shared_with_aggregate_and_revision_scoped():
    from bridge.native_intelligence_inspection import current_video_coverage,current_video_coverages
    db=fixture()
    db.execute('CREATE TABLE indexing_policy(id,payload)')
    db.execute("INSERT INTO indexing_policy VALUES(1,'{}')")
    db.execute("UPDATE native_assets SET payload=json_set(payload,'$.media_type','video')")
    facts=current_video_coverage(db,'owner','asset','r1')
    assert facts=={'poster':False,'description':False,'sampled':True,'summary':False}
    assert current_video_coverages(db,'owner',[('asset','r1')])=={'asset':facts}
    assert overview(db,'owner')['unifiedCoverage']['withEvidence']==1
    db.execute("INSERT INTO context_nodes VALUES('key1:visual:0',0)")
    assert not any(current_video_coverage(db,'owner','asset','r1').values())
    assert overview(db,'owner')['unifiedCoverage']['missing']==1
    assert current_video_coverage(db,'owner','asset','old') is None
    assert current_video_coverages(db,'owner',[('asset','old')])=={}

def test_selected_coverage_work_does_not_grow_with_unrelated_job_history():
    from bridge.native_intelligence_inspection import current_video_coverage
    db=fixture()
    db.execute('CREATE TABLE indexing_policy(id,payload)')
    db.execute("INSERT INTO indexing_policy VALUES(1,'{}')")
    db.execute("UPDATE native_assets SET payload=json_set(payload,'$.media_type','video')")
    db.executescript('CREATE INDEX analysis_asset_revision ON media_analysis(asset_id,revision); CREATE INDEX analysis_key ON media_analysis(key); CREATE INDEX job_key ON native_jobs(key);')
    db.executemany("INSERT INTO media_analysis(key,asset_id,revision,state) VALUES(?,?,?,'completed')",
        [(f'noise-{i}',f'unrelated-{i}','old') for i in range(5000)])
    db.executemany('INSERT INTO native_jobs(key,agent_id,payload) VALUES(?,?,?)',
        [(f'noise-{i}','owner','{}') for i in range(5000)])
    ticks=0
    def bounded():
        nonlocal ticks
        ticks+=1
        return int(ticks>10)
    db.set_progress_handler(bounded,1000)
    try:
        assert current_video_coverage(db,'owner','asset','r1')['sampled']
    finally:db.set_progress_handler(None,0)
    assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==5002


def test_coverage_history_uses_same_scope_and_timestamp_authority():
    import time
    from bridge.native_intelligence_inspection import COVERAGE_HISTORY_SCHEMA,coverage_counts,coverage_scope,coverage_history,caption_timestamp_covered
    db=fixture()
    db.execute('CREATE TABLE indexing_policy(id,payload)')
    db.execute("INSERT INTO indexing_policy VALUES(1,'{}')")
    db.execute("UPDATE native_assets SET payload=json_set(payload,'$.media_type','video')")
    db.execute(COVERAGE_HISTORY_SCHEMA)
    counts=coverage_counts(db,'owner')
    assert counts['eligible']==counts['withEvidence']==counts['sampled']==1
    now=time.time();scope=coverage_scope(db)
    db.execute('INSERT INTO intelligence_coverage_history VALUES(?,?,?,?,?)',('owner',scope,int(now//60),now,json.dumps(counts)))
    assert coverage_history(db,'owner',now)==[{'observedAt':now,**counts}]
    assert not coverage_history(db,'other',now)
    db.execute("INSERT INTO retrieval_records SELECT 'unattached',asset_id,revision,provider,level,space,vector,json_set(payload,'$.predicate','visible_frame_description') FROM retrieval_records WHERE id='key1:visual:0'")
    assert not caption_timestamp_covered(db,'owner','asset','r1',2)
    db.execute("UPDATE retrieval_records SET id='key1:caption:0' WHERE id='unattached'")
    assert caption_timestamp_covered(db,'owner','asset','r1',2)
    db.execute("UPDATE indexing_policy SET payload=json_set(payload,'$.include_screen_media',1)")
    assert not coverage_history(db,'owner',now)
