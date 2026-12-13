"""Authenticated performance telemetry must not report lock deferrals as zero work."""
from contextlib import contextmanager
from types import SimpleNamespace
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bridge.progressive import install


class ReceiptDatabase:
    def __init__(self, rows=(), error=None):
        self.rows = rows
        self.error = error
        self.statements = []

    def execute(self, sql, params=()):
        self.statements.append(sql)
        if sql.startswith('PRAGMA busy_timeout'):
            return self
        if self.error is not None:
            raise sqlite3.OperationalError(self.error)
        return self

    def fetchall(self):
        return self.rows


def performance_client(db, *, broker=None, prepared=None):
    @contextmanager
    def connection():
        yield db

    worker = SimpleNamespace(metrics={})
    perception = SimpleNamespace(host_health={'state': 'ready'}, admission_limit=lambda: 2)
    native = SimpleNamespace(perception=perception, maintenance=False,
        demand_metrics=lambda:{'state':'available','retained_requests':0})
    if broker is not None:native.thumbnails=broker
    if prepared is not None:native.prepared=prepared
    indexer = SimpleNamespace(
        r=SimpleNamespace(db=connection), n=native,
        prepared_captions=worker, prepared_posters=worker,
        prepared_poster_descriptions=worker, summary_backfill_metrics={},
        recovery_metrics={}, frontier_metrics={}, coverage_metrics={},
    )
    app = FastAPI()
    install(app, indexer, lambda request: None)
    return TestClient(app)


def test_thumbnail_telemetry_redacts_sources_and_counts_recoveries():
    from threading import RLock
    import time

    pending = SimpleNamespace(state='claimed', lease_until=0.0, created=0.0)
    broker = SimpleNamespace(lock=RLock(),requests={('owner-secret','asset-secret','revision'):pending},
        images={},misses={},max_pending=384,claim_calls=7,
        items_claimed=2,claim_last_at=__import__('time').monotonic()-5)
    cache=sqlite3.connect(':memory:',check_same_thread=False)  # TestClient uses a worker thread.
    cache.executescript("""
        CREATE TABLE prepared(kind TEXT,state TEXT);
        CREATE TABLE prepared_poster_legacy_recovery(recovered REAL);
    """)
    cache.executemany('INSERT INTO prepared VALUES(?,?)',[
        ('poster','ready'),('poster','blocked'),('poster','blocked'),('frames','pending')])
    cache.execute('INSERT INTO prepared_poster_legacy_recovery VALUES(?)',(time.time()-20,))
    @contextmanager
    def prepared_db():
        yield cache
    prepared=SimpleNamespace(budget=1000,db=prepared_db)
    with performance_client(ReceiptDatabase(),broker=broker,prepared=prepared) as client:
        response=client.get('/api/media/index/performance')
    assert response.status_code==200
    data=response.json()
    assert data['thumbnail_broker']['claimed']==1
    assert data['thumbnail_broker']['expired_claims']==1
    assert data['thumbnail_broker']['max_pending']==384
    assert data['thumbnail_broker']['claim_calls_since_restart']==7
    assert data['thumbnail_broker']['items_claimed_since_restart']==2
    assert 0<=data['thumbnail_broker']['last_claim_age_seconds']<20
    assert data['poster_recovery']['poster_states']=={'ready':1,'blocked':2}
    assert data['poster_recovery']['legacy_recovered']==1
    assert 0<=data['poster_recovery']['last_recovery_age_seconds']<60
    assert 'owner-secret' not in response.text and 'asset-secret' not in response.text
    assert len(broker.requests)==1  # Aggregate telemetry never drains requests.
    cache.close()


def test_thumbnail_broker_claim_liveness_counters():
    from bridge.photo_thumbnails import PhotoThumbnailBroker
    broker=PhotoThumbnailBroker()
    assert broker.claim_calls==0 and broker.items_claimed==0
    assert broker.claim_last_at is None
    assert broker.claim('owner')['items']==[]
    assert broker.claim_calls==1 and broker.items_claimed==0
    assert broker.claim_last_at is not None
    assert broker.request(agent='owner',asset_id='asset',revision='r1',local_id='local')['state']=='queued'
    claimed=broker.claim('owner')
    assert len(claimed['items'])==1
    assert broker.claim_calls==2 and broker.items_claimed==1
    # An active lease makes another poll empty without losing its statistics.
    assert broker.claim('owner')['items']==[]
    assert broker.claim_calls==3 and broker.items_claimed==1
    assert len(broker.requests)==1


def test_performance_reports_actual_receipts():
    db = ReceiptDatabase(rows=[(6, 2, 1, 250.0), (3, 1, 1, 150.0)])
    with performance_client(db) as client:
        response = client.get('/api/media/index/performance')
    assert response.status_code == 200
    data = response.json()
    assert data['receipt_telemetry_state'] == 'available'
    assert [data[k] for k in ('receipts', 'images', 'jobs', 'coalesced_requests',
                              'forward_passes', 'mean_request_ms')] == [2, 9, 3, 1, 2, 200]
    assert any('busy_timeout=250' in sql for sql in db.statements)


@pytest.mark.parametrize('reason', ['database is locked', 'database is busy'])
def test_performance_preserves_health_when_receipt_read_is_busy(reason):
    with performance_client(ReceiptDatabase(error=reason)) as client:
        response = client.get('/api/media/index/performance')
    assert response.status_code == 200
    data = response.json()
    assert data['receipt_telemetry_state'] == 'busy'
    for field in ('receipts', 'images', 'jobs', 'coalesced_requests',
                  'forward_passes', 'mean_request_ms'):
        assert data[field] is None
    assert data['maintenance'] is False
    assert data['host_health']['state'] == 'ready'
    assert data['demand']['state']=='busy'


def test_performance_does_not_suppress_unexpected_database_errors():
    with performance_client(ReceiptDatabase(error='no such table: visual_batch_receipts')) as client:
        with pytest.raises(sqlite3.OperationalError, match='no such table'):
            client.get('/api/media/index/performance')



def test_coverage_budget_backoff_preserves_latest_success(monkeypatch):
    import asyncio
    from bridge.native_intelligence_inspection import InspectionBudgetExceeded
    from bridge.progressive import ProgressiveIndexing

    attempts = []
    indexer = SimpleNamespace(
        n=SimpleNamespace(maintenance=False,
            retrieval=SimpleNamespace(governor=SimpleNamespace(background_allowed=lambda: True))),
        coverage_metrics={'last_observed': 100},
    )

    def measure():
        attempts.append(1)
        if len(attempts) < 3:
            raise InspectionBudgetExceeded('Budgeted catalog scan interrupted')
        indexer.coverage_metrics = {'state': 'measured', 'last_observed': 200}
        return 1

    indexer.record_coverage = measure
    delays = []

    async def intercept_sleep(delay):
        delays.append(delay)
        if len(delays) == 3:
            raise asyncio.CancelledError()

    monkeypatch.setattr('bridge.progressive.asyncio.sleep', intercept_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ProgressiveIndexing.coverage_loop(indexer))
    assert len(attempts) == 3
    assert delays == [120, 240, 60]
    assert indexer.coverage_metrics == {'state': 'measured', 'last_observed': 200}


def test_coverage_timeout_does_not_discard_scoped_vector_measurement(tmp_path,monkeypatch):
    import time,json
    from bridge.progressive import ProgressiveIndexing
    from bridge import native_intelligence_inspection as inspection
    @contextmanager
    def connect():
        with sqlite3.connect(tmp_path/'history.sqlite') as db:yield db
    with connect() as db:
        db.executescript("CREATE TABLE indexing_policy(id INTEGER,payload TEXT); CREATE TABLE media_agents(id TEXT,revoked INTEGER);")
        db.execute("INSERT INTO indexing_policy VALUES(1,'{}')")
        db.execute("INSERT INTO media_agents VALUES('owner',0)")
    monkeypatch.setattr(inspection,'scoped_vector_count',lambda db,owner:42)
    def timeout(db,owner):raise inspection.InspectionBudgetExceeded('fixture coverage deadline')
    monkeypatch.setattr(inspection,'coverage_counts',timeout)
    indexer=SimpleNamespace(r=SimpleNamespace(db=connect),coverage_metrics={})
    assert ProgressiveIndexing.record_coverage(indexer)==1
    with connect() as db:
        raw=json.loads(db.execute('SELECT payload FROM intelligence_coverage_history').fetchone()[0])
        assert raw=={'vectorCount':42}
        assert inspection.coverage_history(db,'owner',time.time())==[]
        samples=inspection.coverage_history(db,'owner',time.time(),include_vector_only=True)
        assert len(samples)==1 and samples[0]['vectorCount']==42
    assert indexer.coverage_metrics['state']=='vector_only'
    previous=indexer.coverage_metrics['last_observed']
    assert ProgressiveIndexing.record_coverage(indexer)==0
    assert indexer.coverage_metrics['last_observed']==previous
