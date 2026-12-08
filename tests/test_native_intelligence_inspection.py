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
    CREATE TABLE native_jobs(key,agent_id,payload);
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
        db.execute('INSERT INTO native_jobs VALUES(?,?,?)',(key,agent,json.dumps({'local_identifier':local})))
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
    db.execute("INSERT INTO native_jobs VALUES('key3','owner',?)",(json.dumps({'local_identifier':'c'}),))
    db.execute("INSERT INTO retrieval_records SELECT 'key3:visual:0','target','r2',provider,level,space,vector,payload FROM retrieval_records WHERE id='key1:visual:0'")
    space=db.execute("SELECT space FROM retrieval_records WHERE id='key1:visual:0'").fetchone()[0]
    relation={'kind':'visual_neighbors','asset_id':'asset','revision':'r1','space':space,'node_id':'key1:visual:0',
              'neighbors':[{'asset_id':'target','revision':'r2','node_id':'key3:visual:0','similarity':.9}]}
    db.execute("INSERT INTO media_relationships VALUES('visual-neighbors:asset',?)",(json.dumps(relation),))
    assert len(selected_evidence(db,'owner','a','r1')['relationships']['edges'])==1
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

if __name__ == '__main__':
    test_scoped_current_revision()
    test_inactive_invalid_and_incomplete()
    test_overview_scoped_projection_and_union()
    test_relationship_requires_both_current_owned_records()
    test_temporal_and_historical_measurement_provenance()
    test_query_budget_and_browser_only_exclusion()
    print('6 scoped inspection suites passed')
