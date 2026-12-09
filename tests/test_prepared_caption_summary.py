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
