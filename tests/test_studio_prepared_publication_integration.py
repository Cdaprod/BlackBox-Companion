"""Real publisher integration; uses existing synthetic prepared-media fixture."""
from test_frame_caption_admission import prepared, approvals, qualified_response
from test_native_agents import native
from bridge.frame_caption_admission import publish_reviewed, publish_inferred
from bridge.native_intelligence_inspection import selected_evidence, overview

def test_studio_consumes_reviewed_publisher_without_jobs(prepared):
    n,agent,asset,rows=prepared
    assert publish_reviewed(n,rows,approvals(rows),confirmed=True)['published']==3
    with n.r.db() as db:
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        result=selected_evidence(db,agent,'local1','r1')
        assert len(result['preparedCaptions'])==3
        assert all(c['admissionMode']=='reviewed' for c in result['preparedCaptions'])
        assert overview(db,agent)['captionProjection'] is not None

def test_studio_consumes_inferred_publisher_without_jobs(prepared,monkeypatch):
    n,agent,asset,rows=prepared
    response=qualified_response(rows)
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    with n.r.db() as db:
        db.execute("INSERT INTO retrieval_metadata VALUES('prepared_caption_inference_v1',?)",(response['qualification_digest'],))
    candidates=[{k:v for k,v in r.items() if k!='caption'} for r in rows]
    assert publish_inferred(n,candidates,response)['published']==3
    with n.r.db() as db:
        assert db.execute('SELECT count(*) FROM media_analysis').fetchone()[0]==0
        result=selected_evidence(db,agent,'local1','r1')
        assert len(result['preparedCaptions'])==3
        assert all(c['admissionMode']=='model_inferred' for c in result['preparedCaptions'])
        assert next(x['present'] for x in overview(db,agent)['coverage'] if x['layer']=='L3 text')==1
