import asyncio
import sqlite3
from bridge import recovery_graph as g
from bridge.progressive import IndexingPolicy
from test_native_agents import native

def test_dijkstra_selects_lowest_nonnegative_path():
    p=g.shortest_paths([('s','a',5),('s','b',1),('b','a',1),('a','t',2),('b','t',10)],'s')
    assert p['t']==(4.,('s','b','a','t'))

def test_recovery_graph_uses_measured_yield_and_cooldown():
    db=sqlite3.connect(':memory:');db.executescript(g.SCHEMA)
    assert g.choose({'repair','caption'},g.stats(db),100)['route']=='repair'
    g.record(db,'repair',0,60,True,100)
    assert g.choose({'repair','caption'},g.stats(db),101)['route']=='caption'
    for i in range(8):g.record(db,'caption',20,.2,False,120+i)
    assert g.choose({'repair','caption'},g.stats(db),130)['route']=='caption'
    assert g.choose({'repair','caption'},g.stats(db),191)['reason']=='fairness'
    assert g.choose({'repair','caption'},g.stats(db),191)['route']=='repair'
    assert g.choose(set(),g.stats(db),200) is None

def test_new_route_gets_exploration_even_if_another_is_fast():
    db=sqlite3.connect(':memory:');db.executescript(g.SCHEMA)
    g.record(db,'repair',100,.01,False,100)
    choice=g.choose({'repair','caption'},g.stats(db),102)
    assert choice['route']=='caption' and choice['reason']=='exploration'

def test_idle_scan_is_not_a_failed_inference():
    db=sqlite3.connect(':memory:');db.executescript(g.SCHEMA)
    g.record(db,'summary',0,1,False,100)
    h=g.stats(db)['summary']
    assert h['deferrals']==1 and h['failures']==0 and h['streak']==0
    assert g.choose({'summary'},g.stats(db),101) is None

def test_recovery_dispatches_existing_worker_and_persists_yield(native,monkeypatch):
    index=native.indexer
    policy=IndexingPolicy(enabled=True,prepared_media=True,semantic_enrichment=True)
    monkeypatch.setattr(index,'recovery_choice',lambda *_:{'route':'summary','path':['frontier','admitted_captions','action:summary','missing_summary'],'expected_cost':.1,'reason':'lowest_expected_cost'})
    async def summary(received):
        assert received==policy
        index.summary_backfill_metrics['published']+=3
    monkeypatch.setattr(index,'prepared_summary_step',summary)
    assert asyncio.run(index.recovery_step(policy))
    with native.r.db() as db:assert g.stats(db)['summary']['published']==3
    native.maintenance=True
    assert not asyncio.run(index.recovery_step(policy))

def test_asset_plan_prefers_cache_for_cloud_failure_and_keeps_local_fallback():
    missing={'poster':False,'description':False,'sampled':False,'summary':False}
    plan=g.asset_plan(missing,duration=10,network_required=True,failures=2,cached_frames=True,caption_enabled=True)
    assert plan['route']=='cached_frame_caption'
    assert plan['local_cost']>plan['cost']
    assert g.asset_plan(missing,duration=10,network_required=True,failures=2)['route']=='local_probe'
    assert g.asset_plan(missing,duration=10,network_required=True,failures=2,cloud_authorized=True)['route']=='authorized_cloud'
    assert g.asset_plan(missing,duration=10,local_observed=True,cached_frames=True,caption_enabled=True)['route']=='local_probe'
    assert g.asset_plan({**missing,'sampled':True},duration=10) is None
    assert g.asset_plan(None,duration=10) is None

def test_asset_plan_prioritizes_uncovered_and_unfailed_assets():
    missing={'poster':False,'description':False,'sampled':False,'summary':False}
    fresh=g.asset_plan(missing,duration=10)
    known_cloud=g.asset_plan(missing,duration=10,network_required=True,failures=1)
    poster=g.asset_plan({**missing,'poster':True},duration=10)
    assert fresh['local_cost']<poster['local_cost']<known_cloud['local_cost']

def test_frontier_cache_offer_uses_actual_route_cost_without_discounting_native_retry():
    missing={'poster':False,'description':False,'sampled':False,'summary':False}
    cached_cloud=g.asset_plan(missing,duration=10,network_required=True,failures=2,
                              cached_frames=True,caption_enabled=True)
    local_fresh=g.asset_plan(missing,duration=120)
    assert cached_cloud['route']=='cached_frame_caption'
    assert local_fresh['route']=='local_probe'
    # The cheaper cached derivative should be offered before an expensive
    # local acquisition; a declined offer must not hide a cloud-dependent retry.
    assert g.frontier_priority(cached_cloud,cache_offer=True)==cached_cloud['cost']
    assert g.frontier_priority(cached_cloud,cache_offer=False)==cached_cloud['local_cost']
    assert g.frontier_priority(cached_cloud,cache_offer=True)<g.frontier_priority(local_fresh,cache_offer=True)
    assert g.frontier_priority(cached_cloud,cache_offer=False)>g.frontier_priority(local_fresh,cache_offer=False)
    assert g.frontier_priority(local_fresh,cache_offer=True)==local_fresh['local_cost']


def test_repeated_idle_probes_back_off_without_failure_or_starvation():
    db=sqlite3.connect(':memory:');db.executescript(g.SCHEMA)
    now=1000
    for expected in (10,20,40,80,120,120):
        g.record(db,'caption',0,2.5,False,now)
        h=g.stats(db)['caption']
        assert h['next_attempt']==now+expected
        assert h['failures']==0 and h['streak']==0
        assert g.choose({'caption'},g.stats(db),now+expected-1) is None
        assert g.choose({'caption'},g.stats(db),now+expected)['route']=='caption'
        now+=expected
    assert h['idle_streak']==6 and h['idle_seconds']==15
    g.record(db,'caption',3,1,False,now)
    h=g.stats(db)['caption']
    assert h['idle_streak']==0 and h['idle_seconds']==15 and h['published']==3
    g.record(db,'caption',0,2,False,now+1)
    assert g.stats(db)['caption']['next_attempt']==now+11


def test_idle_migration_preserves_historical_stats_and_restart(tmp_path):
    path=tmp_path/'recovery.sqlite'
    with sqlite3.connect(path) as db:
        db.executescript(g.SCHEMA.split('CREATE TABLE IF NOT EXISTS recovery_route_idle')[0])
        db.execute('INSERT INTO recovery_route_stats VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   ('repair',30,1,0,29,9,2,6,0,100,130))
        db.executescript(g.SCHEMA)
        assert g.stats(db)['repair']['published']==9
        g.record(db,'repair',0,1,False,130)
    with sqlite3.connect(path) as db:
        db.executescript(g.SCHEMA)
        g.record(db,'repair',0,2,False,160)
        h=g.stats(db)['repair']
        assert h['attempts']==32 and h['published']==9
        assert h['idle_streak']==2 and h['idle_seconds']==3 and h['next_attempt']==220

def test_partial_scans_and_reservations_are_not_empty_sweeps():
    db=sqlite3.connect(':memory:');db.executescript(g.SCHEMA)
    g.record(db,'poster',0,1,False,100,deferral_reason='sweep_empty')
    for now in (110,112,114):
        g.record(db,'poster',0,.5,False,now,deferral_reason='scan_progress')
        h=g.stats(db)['poster']
        assert h['next_attempt']==now+2 and h['idle_streak']==1
    g.record(db,'poster',0,3,False,116,deferral_reason='reservation_blocked')
    h=g.stats(db)['poster']
    assert h['next_attempt']==126 and h['idle_streak']==1
    g.record(db,'poster',0,2,False,126,deferral_reason='sweep_empty')
    h=g.stats(db)['poster']
    assert h['next_attempt']==146 and h['idle_streak']==2
    assert h['deferral_reasons']=={
        'sweep_empty':{'count':2,'elapsed_seconds':3.0},
        'scan_progress':{'count':3,'elapsed_seconds':1.5},
        'reservation_blocked':{'count':1,'elapsed_seconds':3.0}}
    assert h['failures']==0 and h['deferrals']==6
    g.record(db,'poster',1,1,False,146)
    assert g.stats(db)['poster']['idle_streak']==0


def test_recovery_continues_sparse_poster_cursor_without_empty_backoff(native,monkeypatch):
    index=native.indexer;worker=index.prepared_posters
    policy=IndexingPolicy(enabled=True,prepared_media=True,mode='perception')
    monkeypatch.setattr(worker,'enabled',lambda:True)
    monkeypatch.setattr(index,'recovery_choice',lambda *_:{'route':'poster'})
    def sparse():
        worker.cursor=('a','b','c')
        return []
    monkeypatch.setattr(worker,'select',sparse)
    assert not asyncio.run(index.recovery_step(policy))
    assert index.recovery_metrics['last']['deferral_reason']=='scan_progress'
    assert index.recovery_metrics['routes']['poster']['idle_streak']==0
    worker.next_attempt=0
    def exhausted():
        worker.cursor=('','','')
        return []
    monkeypatch.setattr(worker,'select',exhausted)
    assert not asyncio.run(index.recovery_step(policy))
    assert index.recovery_metrics['last']['deferral_reason']=='sweep_empty'
    assert index.recovery_metrics['routes']['poster']['idle_streak']==1
