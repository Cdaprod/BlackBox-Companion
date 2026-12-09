"""Cached caption summaries have their own revocable publication authority."""
import json
from test_frame_caption_admission import prepared,approvals
from test_native_agents import native
from bridge.frame_caption_admission import publish_reviewed,Candidate
from bridge.prepared_caption_summary import select,publish,active
from bridge.native_intelligence_inspection import current_video_coverage

def test_summary_backfill_idempotent_and_bound(prepared):
    n,owner,asset,rows=prepared
    assert publish_reviewed(n,rows,approvals(rows),confirmed=True)['published']==3
    work=select(n)
    assert len(work)==1
    assert publish(n,work)==1
    assert publish(n,work)==0
    assert select(n)==[]
    identity=work[0][4]
    with n.r.db() as db:
        assert active(db,identity)
        assert current_video_coverage(db,owner,asset,'r1')['summary']
        level,payload,length=db.execute('SELECT level,payload,length(vector) FROM retrieval_records WHERE id=?',(identity,)).fetchone()
        assert level=='L0' and length==1536
        assert json.loads(payload)['predicate']=='sampled_frame_caption_summary'
        assert 'Sampled frames only:' in json.loads(payload)['value']
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        db.execute('INSERT INTO context_nodes VALUES(?,0)',(Candidate.parse(rows[0]).record_id,))
        assert not active(db,identity)
        assert not current_video_coverage(db,owner,asset,'r1')['summary']
    assert not any(r['node_id']==identity for r in n.retrieval.search('',[],'blue')['matches'])

def test_summary_revocation_before_publication(prepared):
    n,owner,asset,rows=prepared
    publish_reviewed(n,rows,approvals(rows),confirmed=True)
    work=select(n)
    with n.r.db() as db:db.execute("UPDATE media_agents SET revoked=1 WHERE id=?",(owner,))
    assert publish(n,work)==0
    assert not select(n)

def test_summary_respects_stopped_work(prepared):
    n,owner,asset,rows=prepared
    publish_reviewed(n,rows,approvals(rows),confirmed=True)
    work=select(n)
    with n.r.db() as db:db.execute("INSERT INTO semantic_enrichment(asset_id,revision,state) VALUES(?,?,'stopped')",(asset,'r1'))
    assert publish(n,work)==0
    assert select(n)==[]

def test_registered_summary_validator_reused_with_live_cursor(prepared):
    from bridge.prepared_caption_summary import cohort
    n,owner,asset,rows=prepared
    with n.r.db() as db:
        cohort(db,owner)
        cursor=db.execute("SELECT 1 UNION ALL SELECT 2")
        assert cursor.fetchone()[0]==1
        cohort(db,owner)
        assert cursor.fetchone()[0]==2

def test_embedding_bisection_is_bounded_and_preserves_success(prepared,monkeypatch):
    from urllib.error import HTTPError
    from bridge.prepared_caption_summary import embedding_batches
    n,owner,asset,rows=prepared
    calls=[]
    def embed(path,body):
        batch=body['input'];calls.append(batch)
        if 'bad' in batch:raise HTTPError('http://local',422,'bad input',None,None)
        return {'embeddings':[[1.]+[0.]*383 for _ in batch]}
    monkeypatch.setattr(n.r,'ollama',embed)
    vectors,rejected=embedding_batches(n,'fixture',['ok1','bad','ok2','ok3'])
    assert set(vectors)=={'ok1','ok2','ok3'}
    assert rejected=={'bad':'input_rejected'}
    assert len(calls)==5
    calls.clear()
    embedding_batches(n,'fixture',['ok1','bad','ok2','ok3'],max_calls=2)
    assert len(calls)==2

def test_systemic_embedding_failure_is_not_bisected(prepared,monkeypatch):
    import pytest
    from urllib.error import HTTPError
    from bridge.prepared_caption_summary import embedding_batches
    n,owner,asset,rows=prepared
    calls=[]
    def embed(path,body):
        calls.append(body)
        raise HTTPError('http://local',503,'busy',None,None)
    monkeypatch.setattr(n.r,'ollama',embed)
    with pytest.raises(HTTPError):embedding_batches(n,'fixture',['a','b','c'])
    assert len(calls)==1

def test_invalid_single_vector_persists_retry_and_reopens(prepared,monkeypatch):
    import time
    n,owner,asset,rows=prepared
    publish_reviewed(n,rows,approvals(rows),confirmed=True)
    work=select(n)
    monkeypatch.setattr(n.r,'ollama',lambda path,body:{'embeddings':[[0.]*384]})
    assert publish(n,work)==0
    assert select(n)==[]
    with n.r.db() as db:
        row=db.execute('SELECT reason,attempts,next_attempt FROM prepared_summary_failures').fetchone()
        assert row[0]=='invalid_vector' and row[1]==1 and row[2]>time.time()
        db.execute('UPDATE prepared_summary_failures SET next_attempt=0')
    assert len(select(n))==1
