"""Shared speech semantics: synthetic stored receipts, no original acquisition."""
import json
import pytest
from test_native_agents import native,reference
from bridge.transcription import repair_speech_vectors,speech_payload
from bridge.progressive import IndexingPolicy
from bridge.discovery_plans import evidence_fingerprint,event_review_manifest

def receipt(native):
    owner=native.pair('Mac')['agent_id']
    asset=native.discover(owner,reference())['assets'][0]['asset_id']
    segment={'start_us':1_000_000,'end_us':4_000_000,'text':'A precision spindle cuts aluminum','provenance':'machine_transcript'}
    record={'id':'fixture-receipt','asset_id':asset,'revision':'r1','state':'completed','engine':'apple_speech_on_device','cloud_used':False,'segments':[segment]}
    identity=record['id']+':speech:0'
    with native.r.db() as db:
        db.execute('CREATE TABLE IF NOT EXISTS transcripts(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,state TEXT,payload TEXT)')
        db.execute('INSERT INTO transcripts VALUES(?,?,?,?,?)',(record['id'],asset,'r1','completed',json.dumps(record)))
        legacy={k:v for k,v in speech_payload(segment,record['id']).items() if k not in ('predicate','coverage','transcript_id')}
        native.retrieval._write(db,identity,asset,'r1','','L3','apple_photos',legacy,None)
    return owner,asset,identity

def test_speech_recovery_reuses_text_space_and_event_evidence(native):
    owner,asset,identity=receipt(native)
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True)
    assert repair_speech_vectors(native,policy)==1
    assert repair_speech_vectors(native,policy)==0
    with native.r.db() as db:
        space,blob,payload=db.execute('SELECT space,vector,payload FROM retrieval_records WHERE id=?',(identity,)).fetchone()
        assert blob is not None and json.loads(space)['modality']=='text'
        assert json.loads(payload)['modality']=='audio'
        assert evidence_fingerprint(db,asset,'r1',identity)
        observed=native.production.editorial._evidence(db,asset,'r1',policy.model_dump(),event_review=True)
        speech=next(x for x in observed[2] if x['id']==identity)
        assert speech['modality']=='speech' and speech['start']==1 and speech['end']==4
        group={'sources':[dict(asset_id=asset,revision='r1',capture_time_ms=0,duration_seconds=10)]}
        plan=event_review_manifest(group,{(asset,'r1'):speech})
        assert plan['duration_us']==3_000_000
        assert plan['chapters'][0]['beats'][0]['evidence_modality']=='speech'
        assert plan['chapters'][0]['beats'][0]['selection_basis']=='recognized_speech_interval'
        assert native.production.editorial._evidence(db,asset,'r1',policy.model_dump()) is None
    result=native.search('metal machining')
    assert any(m['node_id']==identity and 'semantic' in m['signals'] for m in result['matches'])
    native.retrieval.set_scope(asset,'personal')
    assert not any(m['node_id']==identity for m in native.search('spindle',audience='personal_mcp')['matches'])
    with native.r.db() as db:
        db.execute('UPDATE media_agents SET revoked=1 WHERE id=?',(owner,))
        assert evidence_fingerprint(db,asset,'r1',identity) is None
    assert not any(m['node_id']==identity for m in native.search('spindle')['matches'])

def test_no_speech_repair_without_policy_or_current_revision(native):
    owner,asset,identity=receipt(native)
    assert repair_speech_vectors(native,IndexingPolicy())==0
    native.discover(owner,reference('r2'))
    assert repair_speech_vectors(native,IndexingPolicy(enabled=True,semantic_enrichment=True))==0
    with native.r.db() as db:
        assert not db.execute('SELECT 1 FROM retrieval_records WHERE id=?',(identity,)).fetchone()

def test_tampered_receipt_is_not_retrievable(native):
    owner,asset,identity=receipt(native)
    with native.r.db() as db:
        db.execute("UPDATE retrieval_records SET payload=json_set(payload,'$.value','fabricated') WHERE id=?",(identity,))
        assert evidence_fingerprint(db,asset,'r1',identity) is None
    assert not any(m['node_id']==identity for m in native.search('spindle')['matches'])
