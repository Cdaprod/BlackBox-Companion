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
