import json
import sqlite3
from array import array
from bridge.native_intelligence_inspection import selected_evidence

def fixture():
    db=sqlite3.connect(':memory:')
    db.executescript("""
    CREATE TABLE media_assets(id,source,revision);
    CREATE TABLE media_agents(id,revoked);
    CREATE TABLE native_assets(agent_id,local_id,asset_id,payload);
    CREATE TABLE media_analysis(key,asset_id,revision,state);
    CREATE TABLE native_jobs(key,agent_id,payload);
    CREATE TABLE retrieval_records(id,asset_id,revision,provider,level,space,vector,payload);
    CREATE TABLE context_nodes(node_id,active);
    INSERT INTO media_assets VALUES('asset','apple_photos','r1');
    INSERT INTO media_agents VALUES('owner',0),('other',0);
    """)
    space=json.dumps({'model':'fixture','revision':'1','dimensions':3,'modality':'visual'})
    payload=json.dumps({'coverage':'sampled_frames','epistemic_state':'observed','start_seconds':2})
    for agent,local,key in [('owner','a','key1'),('other','b','key2')]:
        db.execute('INSERT INTO native_assets VALUES(?,?,?,?)',(agent,local,'asset',json.dumps({'revision':'r1','duration':10})))
        db.execute('INSERT INTO media_analysis VALUES(?,?,?,?)',(key,'asset','r1','completed'))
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

if __name__ == '__main__':
    test_scoped_current_revision()
    test_inactive_invalid_and_incomplete()
    print('2 scoped inspection suites passed')
