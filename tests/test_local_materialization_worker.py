import json
import sqlite3
import time
import pytest
from tools import local_materialization_worker as w


@pytest.fixture
def setup(tmp_path, monkeypatch):
    db = sqlite3.connect(tmp_path / "catalog.sqlite3")
    db.row_factory = sqlite3.Row
    db.executescript("""
      CREATE TABLE media_assets(id TEXT,source TEXT,revision TEXT);
      CREATE TABLE native_assets(asset_id TEXT,agent_id TEXT,payload TEXT);
      CREATE TABLE media_agents(id TEXT,revoked INTEGER);
      CREATE TABLE intelligence_demand(owner TEXT,asset_id TEXT,revision TEXT,strength INTEGER,
        updated REAL,expires REAL,PRIMARY KEY(owner,asset_id,revision));
      CREATE TABLE asset_scopes(asset_id TEXT,visibility TEXT);
      CREATE TABLE source_local_observations(asset_id TEXT,revision TEXT,agent_id TEXT,observed REAL);
      CREATE TABLE capability_inspections(asset_id TEXT,source_revision TEXT,agent TEXT,state TEXT,result TEXT);
      CREATE TABLE durable_local_outcomes(token TEXT PRIMARY KEY,agent TEXT,asset TEXT,revision TEXT,reason TEXT,observed REAL);
      CREATE TABLE acquisition_leases(asset TEXT,created REAL);
      CREATE TABLE render_source_buffers(id TEXT,owner TEXT);
      CREATE TABLE durable_pilot(asset TEXT,revision TEXT,state TEXT,agent TEXT,token TEXT,
        expires REAL,source_job TEXT,kind TEXT,PRIMARY KEY(asset,revision));
      INSERT INTO media_agents VALUES('agent',0);
    """)
    for i in range(1, 13):
        asset = f"{i:032x}"
        db.execute("INSERT INTO media_assets VALUES(?,'apple_photos','r1')", (asset,))
        db.execute("INSERT INTO native_assets VALUES(?,'agent',?)",
                   (asset, json.dumps({"revision":"r1","media_type":"video","duration":12})))
        db.execute("INSERT INTO source_local_observations VALUES(?,'r1','agent',0)", (asset,))
    db.commit()
    state = w.state_db(tmp_path / "state")
    w.put(state, "qualification_since", 1)
    root = tmp_path / "durable"
    root.mkdir()
    def manifest(root, asset, revision, decode=False):
        if decode:
            return 1000
        raise FileNotFoundError
    monkeypatch.setattr(w, "manifest", manifest)
    monkeypatch.setattr(w, "storage", lambda *args: (0, 100*w.GIB, 15*w.GIB))
    monkeypatch.setattr(w, "record_readiness", lambda *args: None)
    return db, state, root


def test_single_flight_and_crash_recovery(setup):
    db, state, root = setup
    w.install_scope_guards(db)
    w.tick(db, state, root)
    assert db.execute("SELECT count(*) FROM durable_pilot WHERE state='pending'").fetchone()[0] == 1
    with state:
        state.execute("UPDATE attempts SET state='nominated'")
    w.tick(db, state, root)
    assert state.execute("SELECT state FROM attempts").fetchone()[0] == "queued"
    db.execute("UPDATE durable_pilot SET state='complete'")
    db.commit()
    w.tick(db, state, root)
    assert state.execute("SELECT count(*) FROM attempts WHERE state='verified'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0


def test_scope_revocation(setup):
    db, state, root = setup
    w.install_scope_guards(db)
    w.tick(db, state, root)
    asset = db.execute("SELECT asset FROM durable_pilot").fetchone()[0]
    db.execute("INSERT INTO asset_scopes VALUES(?,'private')", (asset,))
    db.commit()
    assert db.execute("SELECT state FROM durable_pilot").fetchone()[0] == "interrupted"
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE durable_pilot SET state='claimed'")
    db.rollback()


def test_unexpected_source_lease_pauses(setup):
    db, state, root = setup
    w.tick(db, state, root)
    asset = db.execute("SELECT asset FROM durable_pilot").fetchone()[0]
    db.execute("INSERT INTO acquisition_leases VALUES(?,?)", (asset, time.time()))
    db.commit()
    w.tick(db, state, root)
    assert w.get(state, "reason") == "source_acquisition_observed"


def test_stage_gate_and_failure(setup):
    db, state, root = setup
    for _ in range(10):
        w.tick(db, state, root)
        db.execute("UPDATE durable_pilot SET state='complete' WHERE state='pending'")
        db.commit()
        w.recover(db, state, root)
    w.tick(db, state, root)
    assert w.get(state, "stage") == "1"
    db.execute("UPDATE durable_pilot SET state='failed' WHERE state='pending'")
    db.commit()
    w.tick(db, state, root)
    assert state.execute("SELECT count(*) FROM attempts WHERE reason='local_export_unclassified'").fetchone()[0] == 1


def test_private_and_revoked_not_queued(setup):
    db, state, root = setup
    db.execute("INSERT INTO asset_scopes SELECT id,'private' FROM media_assets")
    db.commit()
    w.tick(db, state, root)
    assert db.execute("SELECT count(*) FROM durable_pilot").fetchone()[0] == 0
    db.execute("DELETE FROM asset_scopes")
    db.execute("UPDATE media_agents SET revoked=1")
    db.commit()
    w.tick(db, state, root)
    assert db.execute("SELECT count(*) FROM durable_pilot").fetchone()[0] == 0


def test_interrupted_claim_retries_only_after_cleanup_and_is_bounded(setup):
    db, state, root = setup
    w.tick(db, state, root)
    db.execute("UPDATE durable_pilot SET state='interrupted',token='lease'")
    db.execute("INSERT INTO render_source_buffers VALUES('lease','durable:agent')")
    db.commit()
    w.recover(db, state, root)
    assert db.execute("SELECT state FROM durable_pilot").fetchone()[0] == "interrupted"
    db.execute("DELETE FROM render_source_buffers")
    db.commit()
    w.recover(db, state, root)
    assert db.execute("SELECT state FROM durable_pilot").fetchone()[0] == "pending"
    db.execute("UPDATE durable_pilot SET state='interrupted'")
    db.commit()
    w.recover(db, state, root)
    db.execute("UPDATE durable_pilot SET state='interrupted'")
    db.commit()
    w.recover(db, state, root)
    assert w.get(state, "reason") == "restart_retry_limit"


def test_failed_local_only_export_is_deferred_without_claiming_cloud(setup):
    db, state, root = setup
    w.tick(db, state, root)
    db.execute("UPDATE durable_pilot SET state='failed'")
    db.commit()
    w.pause(state, "unclassified_worker_failure")
    w.recover(db, state, root)
    assert w.get(state, "paused") == "0"
    assert state.execute("SELECT reason FROM attempts").fetchone()[0] == "local_export_unclassified"


def test_failed_export_with_published_output_pauses(setup):
    db, state, root = setup
    w.tick(db, state, root)
    asset, rev = db.execute("SELECT asset,revision FROM durable_pilot").fetchone()
    (root / w.identity(asset, rev)).mkdir()
    db.execute("UPDATE durable_pilot SET state='failed'")
    db.commit()
    w.recover(db, state, root)
    assert w.get(state, "reason") == "unexpected_failed_output"


def test_failed_export_with_source_lease_pauses(setup):
    db, state, root = setup
    w.tick(db, state, root)
    asset = db.execute("SELECT asset FROM durable_pilot").fetchone()[0]
    db.execute("UPDATE durable_pilot SET state='failed'")
    db.execute("INSERT INTO acquisition_leases VALUES(?,?)", (asset, time.time()))
    db.commit()
    w.recover(db, state, root)
    assert w.get(state, "reason") == "source_acquisition_observed"


def test_recent_local_observation_precedes_old_cursor(setup):
    db, state, root = setup
    asset = f"{12:032x}"
    db.execute("UPDATE source_local_observations SET observed=? WHERE asset_id=?", (time.time(), asset))
    db.commit()
    w.tick(db, state, root)
    assert db.execute("SELECT asset FROM durable_pilot").fetchone()[0] == asset


def test_deferred_attempts_cannot_pass_qualification(setup):
    db, state, root = setup
    now = time.time()
    with state:
        w.put(state, "qualification_since", now - 10)
        for i in range(30):
            state.execute("INSERT INTO attempts VALUES(?,?,?,'deferred',?,?,0,'local_export_unclassified')",
                          (f"deferred{i}", "r1", "agent", now - 5, now - 1))
        state.execute("INSERT INTO attempts VALUES(?,?,?,'verified',?,?,1,NULL)",
                      ("verified", "r1", "agent", now - 5, now - 1))
    w.tick(db, state, root)
    assert w.get(state, "stage") == "0"
    assert w.get(state, "reason") == "qualification_failure_rate"
    assert state.execute("SELECT count(*) FROM gates").fetchone()[0] == 0


def test_requalification_is_bounded_and_preserves_previous_attempt(setup):
    db, state, root = setup
    asset = f"{1:032x}"
    now = time.time()
    db.execute("UPDATE source_local_observations SET observed=? WHERE asset_id=?", (now, asset))
    db.execute("INSERT INTO durable_pilot VALUES(?,'r1','failed','agent','old',NULL,NULL,'local_queue')", (asset,))
    db.commit()
    with state:
        w.put(state, "qualification_since", now - 10)
        state.execute("INSERT INTO attempts VALUES(?,?,'agent','deferred',?,?,0,'local_export_unclassified')",
                      (asset, "r1", now - 100, now - 90))
    assert w.requalify_one(db, state, root)
    assert db.execute("SELECT state FROM durable_pilot").fetchone()[0] == "pending"
    assert state.execute("SELECT count(*) FROM attempt_history").fetchone()[0] == 1
    assert not w.requalify_one(db, state, root)
    assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0


def test_requalification_refuses_source_lease(setup):
    db, state, root = setup
    asset = f"{1:032x}"
    now = time.time()
    db.execute("UPDATE source_local_observations SET observed=? WHERE asset_id=?", (now, asset))
    db.execute("INSERT INTO durable_pilot VALUES(?,'r1','failed','agent','old',NULL,NULL,'local_queue')", (asset,))
    db.execute("INSERT INTO acquisition_leases VALUES(?,?)", (asset, now))
    db.commit()
    with state:
        w.put(state, "qualification_since", now - 10)
        state.execute("INSERT INTO attempts VALUES(?,?,'agent','deferred',?,?,0,'local_export_unclassified')",
                      (asset, "r1", now - 100, now - 90))
    assert not w.requalify_one(db, state, root)
    assert db.execute("SELECT state FROM durable_pilot").fetchone()[0] == "failed"


def test_verified_cloud_is_deferred_without_counting_as_export_failure(setup):
    db, state, root = setup
    w.tick(db, state, root)
    asset, revision = db.execute("SELECT asset,revision FROM durable_pilot").fetchone()
    db.execute("UPDATE durable_pilot SET state='failed',token='signed' WHERE asset=?", (asset,))
    db.execute("INSERT INTO durable_local_outcomes VALUES('signed','agent',?,?,'cloud_only',?)",
               (asset, revision, time.time()))
    db.commit()
    w.recover(db, state, root)
    assert state.execute("SELECT reason FROM attempts").fetchone()[0] == "cloud_only_verified"
    assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0


def test_cloud_report_for_other_revision_is_not_trusted(setup):
    db, state, root = setup
    w.tick(db, state, root)
    asset = db.execute("SELECT asset FROM durable_pilot").fetchone()[0]
    db.execute("UPDATE durable_pilot SET state='failed',token='signed' WHERE asset=?", (asset,))
    db.execute("INSERT INTO durable_local_outcomes VALUES('signed','agent',?,'other','cloud_only',?)",
               (asset, time.time()))
    db.commit()
    w.recover(db, state, root)
    assert state.execute("SELECT reason FROM attempts").fetchone()[0] == "local_export_unclassified"


def test_cloud_recheck_requires_age_or_new_local_evidence_and_is_bounded(setup):
    db, state, root = setup
    asset = f"{1:032x}"
    now = time.time()
    db.execute("INSERT INTO durable_pilot VALUES(?,'r1','failed','agent','old',NULL,NULL,'local_queue')", (asset,))
    db.commit()
    with state:
        w.put(state, "qualification_since", now - 100)
        state.execute("INSERT INTO attempts VALUES(?,?,'agent','deferred',?,?,0,'cloud_only_verified')",
                      (asset, "r1", now - 20, now - 10))
    assert not w.requalify_one(db, state, root)
    db.execute("UPDATE source_local_observations SET observed=? WHERE asset_id=?", (now, asset))
    db.commit()
    with state:
        state.execute("DELETE FROM control WHERE key='recheck_empty_at'")
    assert w.requalify_one(db, state, root)
    assert state.execute("SELECT reason FROM attempt_history").fetchone()[0] == "cloud_only_verified"
    assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0


def test_old_unclassified_attempt_waits_for_fresh_local_evidence(setup):
    db, state, root = setup
    asset = f"{1:032x}"
    now = time.time()
    db.execute("INSERT INTO durable_pilot VALUES(?,'r1','failed','agent','old',NULL,NULL,'local_queue')", (asset,))
    db.commit()
    with state:
        w.put(state, "qualification_since", now - 10)
        state.execute("INSERT INTO attempts VALUES(?,?,'agent','deferred',?,?,0,'local_export_unclassified')",
                      (asset, "r1", now - 100, now - 90))
    assert not w.requalify_one(db, state, root)
    db.execute("UPDATE source_local_observations SET observed=? WHERE asset_id=?", (now, asset))
    db.commit()
    with state:
        state.execute("DELETE FROM control WHERE key='recheck_empty_at'")
    assert w.requalify_one(db, state, root)


def test_stale_hints_do_not_starve_full_catalog(setup):
    db, state, root = setup
    # Only the first eight assets have old positive observations. A later
    # unhinted asset must be visited before that backlog is exhausted.
    db.execute("DELETE FROM source_local_observations WHERE asset_id > ?", (f"{8:032x}",))
    db.commit()
    seen = []
    for _ in range(12):
        lane, rowid, asset, rev, agent = w.candidate(db, state)
        seen.append((lane, asset))
        with state:
            state.execute("INSERT INTO attempts VALUES(?,?,?,'deferred',0,0,0,'cloud_only_verified')",
                          (asset, rev, agent))
            w.advance_candidate(state, lane, rowid)
    assert len({asset for _, asset in seen}) == 12
    assert any(lane == "catalog" for lane, _ in seen[:4])
    assert w.candidate(db, state) is None


def test_scan_cursors_survive_restart_and_respect_scope(setup):
    db, state, root = setup
    db.execute("DELETE FROM source_local_observations")
    db.execute("INSERT INTO asset_scopes VALUES(?,'private')", (f"{1:032x}",))
    db.commit()
    lane, rowid, asset, rev, agent = w.candidate(db, state)
    assert lane == "catalog" and asset != f"{1:032x}"
    with state:
        state.execute("INSERT INTO attempts VALUES(?,?,?,'deferred',0,0,0,'cloud_only_verified')",
                      (asset, rev, agent))
        w.advance_candidate(state, lane, rowid)
    path = state.execute("PRAGMA database_list").fetchone()[2]
    state.close()
    state = w.state_db(w.Path(path).parent)
    assert w.candidate(db, state)[2] != asset
    state.close()


def test_worker_artifact_guard_precedes_state_creation(tmp_path):
    import hashlib
    import subprocess
    import sys
    from pathlib import Path
    from tools import local_materialization_worker as worker

    path = Path(worker.__file__)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    worker.verify_worker_artifact(digest)
    state = tmp_path / "state"
    result = subprocess.run([sys.executable, str(path), "status", "--state", str(state),
                             "--expected-worker-sha256", "0" * 64], capture_output=True)
    assert result.returncode != 0
    assert b"checksum mismatch" in result.stderr
    assert not state.exists()


def test_worker_terminates_cleanly_and_releases_owner_lock(setup):
    import fcntl
    import subprocess
    import sys
    from pathlib import Path

    db, state, root = setup
    catalog = Path(root).parent / "catalog.sqlite3"
    state_dir = Path(root).parent / "state"
    w.pause(state, "owner_pause")
    db.commit()
    proc = subprocess.Popen([sys.executable, str(Path(w.__file__)), "run",
                             "--catalog", str(catalog), "--state", str(state_dir),
                             "--root", str(root)])
    try:
        deadline = time.monotonic() + 10
        with (state_dir / "owner.lock").open("a") as lock:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail("Worker exited before acquiring its lock")
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(lock, fcntl.LOCK_UN)
                except BlockingIOError:
                    break
                time.sleep(.05)
            else:
                pytest.fail("Worker did not acquire its lock")
            proc.terminate()
            assert proc.wait(timeout=10) == 0
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_fault_recovery_checks_admission_and_is_single_use(setup):
    db, state, root = setup
    asset = f"{1:032x}"
    with state:
        state.execute("INSERT INTO attempts VALUES(?,?,?,'nominated',?,NULL,0,NULL)",
                      (asset, "r1", "agent", time.time()))
        w.put(state, "fault_detail", "sqlite_busy")
    w.pause(state, "controller_fault")
    w.recover_controller_fault(db, state, root)
    assert w.get(state, "paused") == "0"
    assert db.execute("SELECT count(*) FROM durable_pilot").fetchone()[0] == 0
    w.pause(state, "controller_fault")
    with pytest.raises(SystemExit, match="already used"):
        w.recover_controller_fault(db, state, root)


def test_fault_recovery_rejects_unclassified_errors(setup):
    db, state, root = setup
    with state:
        w.put(state, "fault_detail", "ValueError")
    w.pause(state, "controller_fault")
    with pytest.raises(SystemExit, match="separate diagnosis"):
        w.recover_controller_fault(db, state, root)
    assert w.get(state, "paused") == "1"

def test_original_inspection_hint_is_revision_scoped_and_rechecked(setup):
    db, state, root = setup
    asset = f"{12:032x}"
    result = json.dumps({"network_allowed": False, "original_access": "original_item_resolved"})
    db.execute("INSERT INTO capability_inspections VALUES(?,'r1','agent','completed',?)", (asset, result))
    lane, rowid, chosen, rev, agent = w.candidate(db, state)
    assert (lane, chosen, rev, agent) == ("original", asset, "r1", "agent")
    with state:
        state.execute("INSERT INTO attempts VALUES(?,?,?,'deferred',?,?,0,'cloud_only_verified')",
                      (asset, rev, agent, time.time(), time.time()))
        w.advance_candidate(state, lane, rowid)
    assert w.candidate(db, state)[2] != asset
    db.execute("DELETE FROM capability_inspections")
    db.execute("INSERT INTO capability_inspections VALUES(?,'stale','agent','completed',?)", (asset, result))
    with state:
        w.put(state, "original_cursor_v2", 0)
        w.put(state, "turn_v2", 0)
    assert w.candidate(db, state)[0] != "original"

def test_expiring_demand_prioritizes_only_current_authorized_local_candidates(setup):
    db, state, root = setup
    now = time.time()
    target = f"{9:032x}"
    db.executemany("INSERT INTO intelligence_demand VALUES(?,?,?,?,?,?)", [
        ("agent", target, "r1", 3, now, now+300),
        ("agent", f"{8:032x}", "r1", 4, now, now-1),
        ("agent", f"{7:032x}", "old", 4, now, now+300),
        ("agent", f"{6:032x}", "r1", 4, now, now+300),
    ])
    db.execute("INSERT INTO asset_scopes VALUES(?,'private')", (f"{6:032x}",))
    db.commit()
    with state:
        w.put(state, "turn_v2", 1)
    lane, rowid, asset, rev, agent = w.candidate(db, state)
    assert (lane, asset, rev, agent) == ("demand", target, "r1", "agent")
    with state:
        state.execute("INSERT INTO attempts VALUES(?,?,?,'deferred',0,0,0,'cloud_only_verified')",
                      (asset, rev, agent))
        w.advance_candidate(state, lane, rowid)
    assert w.candidate(db, state)[2] != target
    assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0


def test_new_demand_rechecks_cloud_only_locally_and_at_most_once_per_hour(setup):
    db, state, root = setup
    now = time.time()
    asset = f"{9:032x}"
    db.execute("INSERT INTO durable_pilot VALUES(?,'r1','failed','agent','old',NULL,NULL,'local_queue')", (asset,))
    db.execute("INSERT INTO intelligence_demand VALUES('agent',?,'r1',3,?,?)", (asset, now, now+300))
    db.commit()
    with state:
        w.put(state, "qualification_since", now-100)
        state.execute("INSERT INTO attempts VALUES(?,?,'agent','deferred',?,?,0,'cloud_only_verified')",
                      (asset, "r1", now-8000, now-7200))
    assert w.requalify_one(db, state, root)
    assert db.execute("SELECT state FROM durable_pilot WHERE asset=?", (asset,)).fetchone()[0] == "pending"
    assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0


def test_cloud_planning_is_persistent_bounded_and_never_acquires(setup):
    db, state, root = setup
    now = time.time()
    assets = [f"{i:032x}" for i in (1, 2, 3)]
    with state:
        for asset in assets:
            state.execute("INSERT INTO attempts VALUES(?,?,'agent','deferred',?,?,0,'cloud_only_verified')",
                          (asset, "r1", now-100, now-50))
    db.execute("INSERT INTO source_local_observations VALUES(?,'r1','agent',?)", (assets[0], now))
    db.execute("INSERT INTO asset_scopes VALUES(?,'private')", (assets[1],))
    db.execute("INSERT INTO intelligence_demand VALUES('agent',?,'r1',3,?,?)",
               (assets[2], now, now+300))
    db.commit()
    assert w.plan_cloud(db, state, root, now, limit=2) == 2
    assert w.plan_cloud(db, state, root, now+1, limit=2) == 0
    assert w.plan_cloud(db, state, root, now+60, limit=2) == 1
    rows = dict(state.execute("SELECT asset,state FROM cloud_plan"))
    assert rows == dict(zip(assets, ("local_recheck", "ineligible", "awaiting_authorization")))
    assert state.execute("SELECT priority FROM cloud_plan WHERE asset=?", (assets[2],)).fetchone()[0] == 3
    assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM durable_pilot").fetchone()[0] == 0
    assert w.plan_cloud(db, state, root, now+120, limit=2) == 0
    assert w.plan_cloud(db, state, root, now+120+21600, limit=2) == 2
    with pytest.raises(ValueError):
        w.plan_cloud(db, state, root, now, limit=257)


def test_cloud_planning_respects_pause_and_revision_changes(setup):
    db, state, root = setup
    asset = f"{1:032x}"
    with state:
        state.execute("INSERT INTO attempts VALUES(?,'r1','agent','deferred',0,1,0,'cloud_only_verified')", (asset,))
    db.execute("UPDATE media_assets SET revision='r2' WHERE id=?", (asset,))
    db.commit()
    w.pause(state, "owner_pause")
    assert w.plan_cloud(db, state, root, force=True) == 0
    with state:
        w.put(state, "paused", 0)
    assert w.plan_cloud(db, state, root, force=True) == 1
    assert state.execute("SELECT state FROM cloud_plan").fetchone()[0] == "ineligible"
