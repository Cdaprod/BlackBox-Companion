"""Canonical prepared-frame publication: no Photos access or real model calls."""
import base64
import hashlib
import io
import json
import pytest
from PIL import Image
from test_native_agents import native,reference
from bridge.prepared_media import PreparedMedia
from bridge.progressive import IndexingPolicy
from bridge.frame_caption_admission import Candidate,VERSION,PRODUCER,PROMPT_DIGEST,SPACE,publish_reviewed,active_lineage,invalidate_owner

@pytest.fixture
def prepared(native,monkeypatch):
    monkeypatch.setenv('MEDIA_PREPARED_BUDGET_BYTES','10000000')
    native.prepared=PreparedMedia(native)
    agent=native.pair('Mac')['agent_id']
    asset=native.discover(agent,reference())['assets'][0]['asset_id']
    with native.r.db() as db:
        db.execute('UPDATE indexing_policy SET payload=? WHERE id=1',(IndexingPolicy(enabled=True,semantic_enrichment=True,prepared_media=True,include_screen_media=True).model_dump_json(),))
    stream=io.BytesIO();Image.new('RGB',(384,216),'blue').save(stream,'JPEG')
    raw=stream.getvalue();digest=hashlib.sha256(raw).hexdigest()
    timestamps=[1.4,5.,8.4]
    assert native.prepared.save(agent,asset,'r1','frames',json.dumps([{'seconds':t,'jpeg':base64.b64encode(raw).decode()} for t in timestamps]).encode())
    rows=[]
    for stamp in timestamps:
        key=hashlib.sha256(json.dumps([VERSION,agent,asset,'r1',stamp,digest,PRODUCER,PROMPT_DIGEST],separators=(',',':')).encode()).hexdigest()
        rows.append(dict(id=key,owner=agent,asset=asset,revision='r1',seconds=stamp,derivative_sha256=digest,producer=PRODUCER,prompt_digest=PROMPT_DIGEST,caption='A blue rectangle fills the image'))
    monkeypatch.setattr(native,'embedding_space',lambda:(SPACE['model'],SPACE['digest']))
    def embed(endpoint,body=None,**kwargs):
        assert endpoint=='/api/embed'
        return {'embeddings':[[1.]+[0.]*383 for _ in body['input']]}
    monkeypatch.setattr(native.r,'ollama',embed)
    return native,agent,asset,rows

def approvals(rows):return [Candidate.parse(r).review_digest for r in rows]

def test_priority_cache_selection_keeps_scan_cursor_and_deduplicates(prepared,monkeypatch):
    n,agent,asset,rows=prepared
    worker=n.indexer.prepared_captions
    monkeypatch.setattr(worker,'enabled',lambda:True)
    worker.cursor=('zzzz','zzzz','zzzz')
    assert worker.offer_priority(asset,agent,'r1')
    assert not worker.offer_priority(asset,agent,'r1')
    candidates,frames=worker.select(limit=3)
    assert len(candidates)==len(frames)==3
    assert {c['asset'] for c in candidates}=={asset}
    assert worker.cursor==('zzzz','zzzz','zzzz')

def test_atomic_publication_and_replay(prepared):
    n,agent,asset,rows=prepared
    assert publish_reviewed(n,rows,approvals(rows),confirmed=True)['published']==3
    assert publish_reviewed(n,rows,approvals(rows),confirmed=True)['already_present']==3
    with n.r.db() as db:
        records=db.execute("select id,payload,length(vector) from retrieval_records where level='L3'").fetchall()
        assert len(records)==3
        assert all(active_lineage(db,r[0]) and r[2]==1536 for r in records)
        assert all(json.loads(r[1])['epistemic_state']=='inferred' for r in records)
        assert db.execute("select count(*) from semantic_observations").fetchone()[0]==3
        assert db.execute("select count(*) from media_analysis").fetchone()[0]==0
    n.retrieval.reconcile()
    assert len(n.retrieval.search('',[],'blue',filters={'level':'L3'})['matches'])==3

def test_review_and_model_identity_rejected(prepared,monkeypatch):
    n,_,_,rows=prepared
    with pytest.raises(ValueError,match='Explicit'):publish_reviewed(n,rows,approvals(rows))
    changed=[{**rows[0],'caption':'A red rectangle fills the image'},*rows[1:]]
    with pytest.raises(ValueError,match='Review digest'):publish_reviewed(n,changed,approvals(rows),confirmed=True)
    monkeypatch.setattr(n,'embedding_space',lambda:(SPACE['model'],'wrong'))
    with pytest.raises(ValueError,match='model changed'):publish_reviewed(n,rows,approvals(rows),confirmed=True)

def test_stopped_or_stale_source_fails_closed(prepared):
    n,agent,asset,rows=prepared
    with n.r.db() as db:
        db.execute("INSERT INTO semantic_enrichment(asset_id,revision,state) VALUES(?,?,'stopped')",(asset,'r1'))
    with pytest.raises(ValueError,match='authorization or policy'):publish_reviewed(n,rows,approvals(rows),confirmed=True)
    with n.r.db() as db:
        db.execute("DELETE FROM semantic_enrichment")
    n.discover(agent,reference('r2'))
    with pytest.raises(ValueError,match='authorization or policy'):publish_reviewed(n,rows,approvals(rows),confirmed=True)
    with n.r.db() as db:assert db.execute("select count(*) from retrieval_records where level='L3'").fetchone()[0]==0

def test_revocation_removes_index_authority(prepared):
    n,agent,asset,rows=prepared
    publish_reviewed(n,rows,approvals(rows),confirmed=True)
    with n.r.db() as db:
        db.execute("UPDATE media_agents SET revoked=1 WHERE id=?",(agent,))
        assert not active_lineage(db,Candidate.parse(rows[0]).record_id)
    assert not n.retrieval.search('',[],'blue',filters={'level':'L3'})['matches']
    with n.r.db() as db:
        invalidate_owner(db,n.retrieval,agent)
        assert db.execute("select count(*) from retrieval_records where level='L3'").fetchone()[0]==0
        assert db.execute("select count(*) from prepared_caption_lineage where state='source_changed'").fetchone()[0]==3

def test_conflicting_frame_rejects_entire_batch(prepared):
    n,agent,asset,rows=prepared
    with n.r.db() as db:
        c=Candidate.parse(rows[1])
        n.retrieval._write(db,'prior',asset,'r1',json.dumps(SPACE,sort_keys=True),'L3','apple_photos',c.observation(),[1.]+[0.]*383)
    with pytest.raises(ValueError,match='already covered'):publish_reviewed(n,rows,approvals(rows),confirmed=True)
    with n.r.db() as db:
        assert db.execute("select count(*) from prepared_caption_lineage").fetchone()[0]==0
        assert db.execute("select count(*) from retrieval_records where level='L3'").fetchone()[0]==1


def test_revocation_during_embedding_rejects_publication(prepared,monkeypatch):
    n,agent,asset,rows=prepared
    original=n.r.ollama
    def changed(endpoint,body=None,**kwargs):
        value=original(endpoint,body,**kwargs)
        with n.r.db() as db:db.execute("UPDATE media_agents SET revoked=1 WHERE id=?",(agent,))
        return value
    monkeypatch.setattr(n.r,'ollama',changed)
    with pytest.raises(ValueError,match='authorization or policy'):publish_reviewed(n,rows,approvals(rows),confirmed=True)
    with n.r.db() as db:assert db.execute("select count(*) from retrieval_records where level='L3'").fetchone()[0]==0

def test_derivative_change_during_embedding_rejects_publication(prepared,monkeypatch):
    n,agent,asset,rows=prepared
    original=n.r.ollama
    def changed(endpoint,body=None,**kwargs):
        value=original(endpoint,body,**kwargs)
        with n.prepared.db() as db:db.execute("UPDATE prepared SET state='pending' WHERE owner=? AND asset=?",(agent,asset))
        return value
    monkeypatch.setattr(n.r,'ollama',changed)
    with pytest.raises(ValueError,match='evidence changed'):publish_reviewed(n,rows,approvals(rows),confirmed=True)
    with n.r.db() as db:assert db.execute("select count(*) from retrieval_records where level='L3'").fetchone()[0]==0


def qualified_response(rows):
    from bridge.frame_caption_admission import qualification_digest
    report={'checkpoint':PRODUCER.rsplit(':',1)[1],'sample_count':24,'valid':24,
        'matched_top1':22,'mean_paired_cosine':.6557,'mean_shuffled_cosine':.2083}
    return {'contract':'independent-frame-caption-v1','producer':PRODUCER,'prompt_digest':PROMPT_DIGEST,
        'qualification':report,'qualification_digest':qualification_digest(report),
        'frame_sha256':[r['derivative_sha256'] for r in rows],'captions':[r['caption'] for r in rows]}

def test_inferred_admission_is_separate_from_operator_review(prepared,monkeypatch):
    from bridge.frame_caption_admission import publish_inferred
    n,agent,asset,rows=prepared
    candidates=[{k:v for k,v in r.items() if k!='caption'} for r in rows]
    result=qualified_response(rows)
    with pytest.raises(ValueError,match='disabled'):publish_inferred(n,candidates,result)
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    with pytest.raises(ValueError,match='activation absent'):publish_inferred(n,candidates,result)
    with n.r.db() as db:db.execute("INSERT INTO retrieval_metadata VALUES('prepared_caption_inference_v1',?)",(result['qualification_digest'],))
    with pytest.raises(ValueError,match='order'):publish_inferred(n,candidates,{**result,'frame_sha256':['f'*64]*3})
    with pytest.raises(ValueError,match='identity'):publish_inferred(n,candidates,{**result,'producer':'other'})
    assert publish_inferred(n,candidates,result)['published']==3
    with n.r.db() as db:
        assert db.execute("select count(*) from prepared_caption_admission_receipts where mode='model_inferred' and qualification_digest=?",(result['qualification_digest'],)).fetchone()[0]==3
        assert all(json.loads(r[0])['epistemic_state']=='inferred' for r in db.execute("select payload from retrieval_records where level='L3'"))

def test_prepared_worker_selects_and_publishes_real_gap_contract(prepared,monkeypatch):
    n,agent,asset,rows=prepared
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    worker=n.indexer.prepared_captions
    result=qualified_response(rows)
    monkeypatch.setattr(n,'vision',lambda *a,**kw:{'models':[]})
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/capabilities':return {'captioning':{k:v for k,v in result.items() if k not in ('captions','frame_sha256')}|{'max_frames':24,'physical_batch':12}}
        assert path=='/captions'
        assert len(body['frames'])==3
        assert [hashlib.sha256(base64.b64decode(x)).hexdigest() for x in body['frames']]==result['frame_sha256']
        return result
    monkeypatch.setattr(n.perception,'call',call)
    assert not worker.enabled()
    with pytest.raises(ValueError,match='Expected qualification'):worker.activate(True,'wrong')
    assert worker.activate(True,result['qualification_digest'])['enabled']
    assert worker.run()
    assert worker.metrics['published']==3
    worker.cursor=('','','')
    assert worker.select()==([],[])


def test_later_deep_inference_supersedes_only_automatic_caption(prepared,monkeypatch):
    from bridge.frame_caption_admission import publish_inferred,supersede_inferred_frame
    n,agent,asset,rows=prepared
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    candidates=[{k:v for k,v in r.items() if k!='caption'} for r in rows]
    result=qualified_response(rows)
    with n.r.db() as db:db.execute("INSERT INTO retrieval_metadata VALUES('prepared_caption_inference_v1',?)",(result['qualification_digest'],))
    publish_inferred(n,candidates,result)
    with n.r.db() as db:
        o={**Candidate.parse(rows[0]).observation(),'producer':'deep-model'}
        n.retrieval._write(db,'deep',asset,'r1',json.dumps(SPACE,sort_keys=True),'L3','apple_photos',o,[1.]+[0.]*383)
        supersede_inferred_frame(db,n.retrieval,asset,'r1',o)
        assert db.execute("select count(*) from retrieval_records where level='L3'").fetchone()[0]==3
        assert db.execute("select count(*) from prepared_caption_lineage where state='superseded'").fetchone()[0]==1
        assert db.execute("select count(*) from semantic_observations").fetchone()[0]==3



def test_caption_lane_does_not_steal_existing_reservation(prepared,monkeypatch):
    import asyncio
    from bridge.progressive import IndexingPolicy
    n,agent,asset,rows=prepared
    worker=n.indexer.prepared_captions
    monkeypatch.setattr(worker,'enabled',lambda:True)
    def should_not_run():raise AssertionError('Another operation owns the lane')
    monkeypatch.setattr(worker,'run',should_not_run)
    n.keyword_busy=True
    try:
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True,prepared_media=True)
        assert asyncio.run(n.indexer.prepared_caption_step(policy)) is False
        assert n.keyword_busy is True
    finally:n.keyword_busy=False


def test_caption_resident_model_deferral_reuses_exact_selection(prepared,monkeypatch):
    import asyncio
    n,_,_,_=prepared
    worker=n.indexer.prepared_captions
    monkeypatch.setattr(worker,'enabled',lambda:True)
    monkeypatch.setattr(worker,'recovery_due',lambda:True)
    selection=([{'id':'fixture'}],['fixture'])
    calls=[]
    def select():
        calls.append('select')
        worker.cursor=('advanced','owner','revision')
        return selection
    monkeypatch.setattr(worker,'select',select)
    monkeypatch.setattr(n,'vision',lambda *a,**kw:{'models':[{'name':'resident'}]})
    policy=IndexingPolicy(enabled=True,semantic_enrichment=True,prepared_media=True)
    assert asyncio.run(n.indexer.prepared_caption_step(policy)) is False
    assert worker._pending_reservation is selection
    assert worker.metrics['scheduler_state']=='resident_model'
    assert not n.keyword_busy
    monkeypatch.setattr(n,'vision',lambda *a,**kw:{'models':[]})
    def run(selected):
        assert selected is selection
        return True
    monkeypatch.setattr(worker,'run',run)
    assert asyncio.run(n.indexer.prepared_caption_step(policy)) is True
    assert calls==['select']
    assert worker._pending_reservation is None

def test_caption_reservation_drains_existing_lane_and_releases(prepared,monkeypatch):
    import asyncio
    from bridge.progressive import IndexingPolicy
    n,agent,asset,rows=prepared
    worker=n.indexer.prepared_captions
    selection=([{'id':'fixture'}],['fixture'])
    monkeypatch.setattr(worker,'enabled',lambda:True)
    monkeypatch.setattr(worker,'select',lambda:selection)
    monkeypatch.setattr(n,'vision',lambda *a,**kw:{'models':[]})
    n.active_batches['existing']='visual'
    seen=[]
    def run(selected):
        assert selected is selection
        assert n.keyword_busy and not n.maintenance and not n.active_batches
        seen.append(True)
        return True
    monkeypatch.setattr(worker,'run',run)
    async def exercise():
        policy=IndexingPolicy(enabled=True,semantic_enrichment=True,prepared_media=True)
        task=asyncio.create_task(n.indexer.prepared_caption_step(policy))
        for _ in range(100):
            if n.keyword_busy:break
            await asyncio.sleep(.01)
        assert n.keyword_busy and not task.done()
        assert n.active_batches=={'existing':'visual'}
        n.active_batches.pop('existing')
        assert await task is True
        assert not n.keyword_busy and not n.maintenance
    asyncio.run(exercise())
    assert seen==[True]

@pytest.mark.parametrize('change',['prepared_withdrawn','covered'])
def test_reserved_caption_evidence_rechecked_before_host_request(prepared,monkeypatch,change):
    n,agent,asset,rows=prepared
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    worker=n.indexer.prepared_captions
    result=qualified_response(rows)
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/capabilities':return {'captioning':{k:v for k,v in result.items() if k not in ('captions','frame_sha256')}|{'max_frames':24,'physical_batch':12}}
        raise AssertionError('Stale evidence must not reach the caption endpoint')
    monkeypatch.setattr(n.perception,'call',call)
    worker.activate(True,result['qualification_digest'])
    selection=worker.select()
    assert len(selection[0])==3
    if change=='prepared_withdrawn':
        with n.prepared.db() as db:
            db.execute("UPDATE prepared SET state='pending' WHERE owner=? AND asset=?",(agent,asset))
    else:
        publish_reviewed(n,rows,approvals(rows),confirmed=True)
    assert worker.run(selection) is False
    assert worker.metrics['errors']==0
    assert worker.metrics['reserved_cohort_deferrals']==1
    assert worker.metrics['reserved_frames_discarded']==3
    assert worker.metrics['reserved_frames_discarded_by_reason']=={
        'source_or_derivative_changed' if change=='prepared_withdrawn' else 'already_covered':3}
    with n.r.db() as db:
        assert db.execute("select count(*) from retrieval_records where level='L3'").fetchone()[0]==(3 if change=='covered' else 0)

def test_caption_gap_scan_crosses_covered_page_and_revision_boundary(prepared,monkeypatch):
    n,agent,asset,rows=prepared
    worker=n.indexer.prepared_captions
    monkeypatch.setattr(worker,'enabled',lambda:True)
    # Place a full page of stale assets before the current asset. Neither its identity nor the prior page is eligible.
    with n.prepared.db() as db:
        raw=db.execute("SELECT data FROM prepared WHERE owner=? AND asset=? AND revision='r1' AND kind='frames'",(agent,asset)).fetchone()[0]
        for i in range(64):
            aid=f'{i:064x}'
            assert aid<asset
            db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,data,bytes) VALUES(?,?,?,'frames','ready',?,?)",(agent,aid,'r0',raw,len(raw)))
        db.execute("INSERT INTO prepared(owner,asset,revision,kind,state,data,bytes) VALUES(?,?,?,'frames','ready',?,?)",(agent,asset,'r0',raw,len(raw)))
    selected,encoded=worker.select()
    assert [x['id'] for x in selected]==[x['id'] for x in rows]
    assert len(encoded)==3
    assert all(x['revision']=='r1' for x in selected)


@pytest.mark.parametrize('change',['malformed_cohort','activation_changed'])
def test_reserved_caption_identity_failures_remain_errors(prepared,monkeypatch,change):
    n,_,_,rows=prepared
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    worker=n.indexer.prepared_captions
    result=qualified_response(rows)
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/capabilities':return {'captioning':{k:v for k,v in result.items() if k not in ('captions','frame_sha256')}|{'max_frames':24,'physical_batch':12}}
        raise AssertionError('Invalid identity must not reach inference')
    monkeypatch.setattr(n.perception,'call',call)
    worker.activate(True,result['qualification_digest'])
    candidates,frames=worker.select()
    if change=='malformed_cohort':frames=frames[:-1]
    else:
        with n.r.db() as db:
            db.execute("UPDATE retrieval_metadata SET value=? WHERE key='prepared_caption_inference_v1'",('f'*64,))
    assert not worker.run((candidates,frames))
    assert worker.metrics['errors']==1
    assert worker.metrics['last_error']=={'phase':'reserved_evidence','type':'ValueError'}
    assert not worker.metrics.get('reserved_cohort_deferrals')

def test_reserved_caption_cohort_keeps_valid_frames_after_partial_coverage(prepared,monkeypatch):
    n,agent,asset,rows=prepared
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    worker=n.indexer.prepared_captions
    original=qualified_response(rows)
    monkeypatch.setattr(n,'vision',lambda *a,**kw:{'models':[]})
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/capabilities':return {'captioning':{k:v for k,v in original.items() if k not in ('captions','frame_sha256')}|{'max_frames':24,'physical_batch':12}}
        assert path=='/captions'
        assert len(body['frames'])==2
        return qualified_response(rows[1:])
    monkeypatch.setattr(n.perception,'call',call)
    worker.activate(True,original['qualification_digest'])
    selection=worker.select()
    assert len(selection[0])==3
    with n.r.db() as db:
        o={**Candidate.parse(rows[0]).observation(),'producer':'deep-model'}
        n.retrieval._write(db,'deep',asset,'r1',json.dumps(SPACE,sort_keys=True),'L3','apple_photos',o,[1.]+[0.]*383)
    assert worker.run(selection)
    assert worker.metrics['reserved_frames_discarded']==1
    assert worker.metrics['published']==2
    assert worker.metrics['errors']==0


def test_worker_failure_phase_does_not_expose_exception_content(prepared,monkeypatch):
    n,_,_,rows=prepared
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    worker=n.indexer.prepared_captions
    original=qualified_response(rows)
    monkeypatch.setattr(n,'vision',lambda *a,**kw:{'models':[]})
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/capabilities':return {'captioning':{k:v for k,v in original.items() if k not in ('captions','frame_sha256')}|{'max_frames':24,'physical_batch':12}}
        raise ValueError('Private fixture text')
    monkeypatch.setattr(n.perception,'call',call)
    worker.activate(True,original['qualification_digest'])
    assert not worker.run()
    assert worker.metrics['last_error']=={'phase':'host_inference','type':'ValueError'}
    assert worker.metrics['errors_by_phase']=={'host_inference':1}
    assert 'Private fixture text' not in json.dumps(worker.metrics)


def test_caption_adaptive_batch_recovers_from_host_failure(prepared,monkeypatch):
    n,_,_,rows=prepared
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    worker=n.indexer.prepared_captions
    original=qualified_response(rows)
    monkeypatch.setattr(n,'vision',lambda *a,**kw:{'models':[]})
    requested=[]
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/capabilities':return {'captioning':{k:v for k,v in original.items() if k not in ('captions','frame_sha256')}|{'max_frames':24,'physical_batch':12}}
        requested.append(len(body['frames']))
        if len(body['frames'])>1:raise RuntimeError('Synthetic oversized request')
        selected=[r for r in rows if r['derivative_sha256']==hashlib.sha256(base64.b64decode(body['frames'][0])).hexdigest()]
        return qualified_response(selected[:1])
    monkeypatch.setattr(n.perception,'call',call)
    worker.activate(True,original['qualification_digest'])
    assert not worker.run()
    assert worker.batch_limit==1
    assert worker.metrics['last_failed_frames']==3
    assert worker.metrics['retry_delay_seconds']==15
    worker.cursor=('','','')
    worker.next_attempt=0
    assert worker.run()
    assert requested==[3,1]
    assert worker.metrics['published']==1
    assert worker.consecutive_host_failures==0
    assert worker.batch_limit==1
    with n.r.db() as db:
        assert db.execute("SELECT count(*) FROM prepared_caption_lineage").fetchone()[0]==1


def test_repeated_single_frame_failure_opens_bounded_caption_circuit(prepared,monkeypatch):
    n,_,_,rows=prepared
    monkeypatch.setenv('MEDIA_PREPARED_CAPTION_INFERENCE','1')
    monkeypatch.setenv('MEDIA_SERIAL_BACKGROUND_MODELS','1')
    worker=n.indexer.prepared_captions
    original=qualified_response(rows)
    monkeypatch.setattr(n,'vision',lambda *a,**kw:{'models':[]})
    failing=[True]
    def call(path,body=None):
        if path=='/health':return {'state':'ready','memory_pressure':'normal'}
        if path=='/capabilities':return {'captioning':{k:v for k,v in original.items() if k not in ('captions','frame_sha256')}|{'max_frames':24,'physical_batch':12}}
        assert len(body['frames'])==1
        if failing[0]:raise RuntimeError('Fixture unavailable')
        selected=[r for r in rows if r['derivative_sha256']==hashlib.sha256(base64.b64decode(body['frames'][0])).hexdigest()]
        return qualified_response(selected[:1])
    monkeypatch.setattr(n.perception,'call',call)
    worker.activate(True,original['qualification_digest'])
    worker.batch_limit=1
    for _ in range(5):
        worker.next_attempt=0;worker.cursor=('','','')
        assert not worker.run()
    assert worker.metrics['single_frame_circuit_open']
    assert worker.metrics['retry_delay_seconds']==900
    assert not worker.run()
    failing[0]=False
    worker.next_attempt=0;worker.cursor=('','','')
    assert worker.run()
    assert not worker.metrics['single_frame_circuit_open']
    assert worker.metrics['host_failure_streak']==0


def test_caption_circuit_allows_one_probe_after_observed_host_restart(prepared,monkeypatch):
    import time
    n,_,_,rows=prepared
    worker=n.indexer.prepared_captions
    monkeypatch.setattr(worker,'enabled',lambda:True)
    t=time.monotonic()
    worker.host_uptime=(1000.,t-10)
    worker.next_attempt=t+900
    worker.consecutive_host_failures=6
    worker.metrics['single_frame_circuit_open']=True
    status={'state':'ready','memory_pressure':'normal','uptime_seconds':1010}
    monkeypatch.setattr(n.perception,'call',lambda path:status.copy())
    assert not worker.recovery_due()
    worker.next_recovery_probe=0
    status.update(uptime_seconds=2,memory_pressure='warning')
    assert not worker.recovery_due()
    worker.next_recovery_probe=0
    status['memory_pressure']='normal'
    assert worker.recovery_due()
    assert worker.consecutive_host_failures==6 and worker.batch_limit==1
    assert worker.metrics['single_frame_circuit_open']
    assert worker.metrics['host_restart_recovery_probes']==1
    worker.next_attempt=time.monotonic()+900
    worker.next_recovery_probe=0
    assert not worker.recovery_due()
    assert worker.metrics['host_restart_recovery_probes']==1
