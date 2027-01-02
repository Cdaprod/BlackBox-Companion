"""Scoped cloud admission and publication; never calls PhotoKit or real storage."""
import hashlib
import io
import json
import time

import pytest

from bridge.desktop_representations import DesktopStore
from bridge.durable_representations import DurableRepresentations, identity
from bridge.cloud_materialization import GIB, PURPOSE
from test_acquisition_policy import setup, configure
from test_native_agents import native


@pytest.fixture
def cloud(native, tmp_path, monkeypatch):
    broker, owner, asset = setup(native)
    configure(broker, paused=True)
    root = tmp_path / "durable"
    root.mkdir(mode=0o700)
    store = DurableRepresentations(native.r, root)
    native.durable = store
    monkeypatch.setenv("BLACKBOX_DESKTOP_PREFER", "1")
    monkeypatch.setattr(store, "usage", lambda: {"available_bytes": 256 * 1024**2})
    class Remote:
        identity = "synthetic-store-0001"
        data = b""
        def capacity(self): return {"available_bytes": 1024**3}
        def open_range(self, digest, size, start, length):
            return io.BytesIO(self.data)
    remote = Remote()
    monkeypatch.setattr(DesktopStore, "configured", lambda: remote)
    with native.r.db() as db:
        db.execute("""INSERT INTO acquisition_leases
            (id,owner,asset,revision,purpose,epoch,state,reserved,actual,created,expires)
            VALUES('prior',?,?,'r1','visual',1,'completed',1048576,1000000,?,?)""",
                   (owner, asset, time.time(), time.time()+180))
        db.execute("""INSERT INTO durable_pilot(asset,revision,state,agent,kind)
            VALUES(?,'r1','failed',?,'local_queue')""", (asset, owner))
        db.execute("""INSERT INTO durable_local_outcomes VALUES('old',?,?,'r1','cloud_only',?)""",
                   (owner, asset, time.time()))
    return store, broker, owner, asset, remote


def test_scoped_authorization_and_revocation(cloud):
    store, broker, owner, asset, _ = cloud
    assert store.cloud.claim(owner) is None
    epoch = broker.status()["epoch"]
    with pytest.raises(ValueError): store.cloud.configure(True, epoch-1, True)
    store.cloud.configure(True, epoch, True)
    job = store.cloud.claim(owner)
    lease = job["acquisition"]["id"]
    assert job["network_allowed"] and broker.active(owner, lease)
    assert not broker.active("other", lease)
    assert store.cloud.claim(owner)["token"] == job["token"]
    assert broker.finish(owner, lease, 1000000, "retained")["recorded"]
    assert broker.active(owner, lease)
    configure(broker, paused=True)
    assert not broker.active(owner, lease)
    assert not store.cloud.status()["enabled"]


def test_reservation_and_failed_transfer_never_refund(cloud):
    store, broker, owner, _, _ = cloud
    store.cloud.configure(True, broker.status()["epoch"], True)
    job = store.cloud.claim(owner)
    lease = job["acquisition"]["id"]
    maximum = job["acquisition"]["max_source_bytes"]
    broker.finish(owner, lease, 17, "failed", "unknown")
    status = store.cloud.status()
    assert not status["enabled"] and status["background_accounted_bytes"] == maximum
    assert store.cloud.claim(owner) is None


def test_no_admission_without_size_evidence_or_headroom(cloud):
    store, broker, owner, _, _ = cloud
    store.cloud.configure(True, broker.status()["epoch"], True)
    with store.r.db() as db:
        db.execute("UPDATE acquisition_leases SET actual=0 WHERE id='prior'")
    assert store.cloud.claim(owner) is None
    with store.r.db() as db:
        db.execute("UPDATE acquisition_leases SET actual=1000000 WHERE id='prior'")
        for i in range(20):
            db.execute("""INSERT INTO acquisition_leases
                (id,owner,asset,revision,purpose,epoch,state,reserved,actual,created,expires)
                VALUES(?,?,?,'r1','visual',1,'completed',?,?,?,?)""",
                (str(i), owner, str(i), 256*1024**2, 256*1024**2, time.time(), time.time()+180))
    assert store.cloud.claim(owner) is None
    assert store.cloud.status()["accounted_bytes"] >= 5*GIB


def test_only_new_verified_staging_is_released(cloud):
    store, broker, owner, asset, remote = cloud
    store.cloud.configure(True, broker.status()["epoch"], True)
    job = store.cloud.claim(owner)
    lease, token = job["acquisition"]["id"], job["token"]
    broker.finish(owner, lease, 1000000, "retained")
    broker.finish(owner, lease, 1000000, "completed")
    folder = store.root / identity(asset, "r1")
    folder.mkdir()
    data = b"synthetic verified payload"
    digest = hashlib.sha256(data).hexdigest()
    (folder / "video.mp4").write_bytes(data)
    (folder / "manifest.json").write_text(json.dumps(
        {"asset": asset, "revision": "r1", "cloud_job": token, "digest": digest, "size": len(data)}))
    (folder / "desktop.json").write_text(json.dumps(
        {"store_id": remote.identity, "digest": digest, "size": len(data)}))
    with store.r.db() as db:
        db.execute("UPDATE cloud_materialization_jobs SET state='staged' WHERE token=?", (token,))
    remote.data = b"bad"
    store.cloud.reconcile()
    assert (folder / "video.mp4").exists()
    remote.data = data
    store.cloud.reconcile()
    assert not (folder / "video.mp4").exists()
    status = store.cloud.status()
    assert status["jobs"]["verified"] == 1
    assert status["verified_last_24h"] == 1
    assert status["first_verified_job_created_at"] <= status["last_verified_at"]


def test_foreground_preempts_without_refunding_or_repeating(cloud):
    store, broker, owner, _, _ = cloud
    store.cloud.configure(True, broker.status()["epoch"], True)
    job = store.cloud.claim(owner)
    lease = job["acquisition"]["id"]
    with store.r.db() as db:
        db.execute("BEGIN IMMEDIATE")
        assert store.cloud.yield_to_foreground(db)
    assert not broker.active(owner, lease)
    broker.finish(owner, lease, 0, "cancelled", "unknown")
    status = store.cloud.status()
    assert status["enabled"] and status["jobs"]["deferred"] == 1
    assert status["background_accounted_bytes"] == job["acquisition"]["max_source_bytes"]
    assert store.cloud.claim(owner) is None

def test_local_probe_reuses_media_without_cloud_charge(cloud):
    store, broker, owner, asset, _ = cloud
    store.cloud.configure(True, broker.status()["epoch"], True)
    job = store.cloud.claim(owner)
    lease = job["acquisition"]["id"]
    assert store.cloud.local_result(owner, job["token"], True)["state"] == "local"
    assert not broker.active(owner, lease)
    assert store.grant(owner, job["token"]) == (asset, "r1")
    assert store.cloud.status()["background_accounted_bytes"] == 0

def test_lost_claim_response_is_reoffered_but_started_work_is_not(cloud):
    store, broker, owner, _, _ = cloud
    store.cloud.configure(True, broker.status()["epoch"], True)
    job = store.cloud.claim(owner)
    assert store.cloud.claim(owner)["token"] == job["token"]
    assert store.cloud.begin(owner, job["token"])["started"]
    assert not store.cloud.begin(owner, job["token"])["started"]
    assert store.cloud.claim(owner) is None


def test_pause_revokes_unfinished_grants_without_refund(cloud):
    store, broker, owner, _, _ = cloud
    epoch = broker.status()["epoch"]
    store.cloud.configure(True, epoch, True)
    job = store.cloud.claim(owner)
    lease = job["acquisition"]["id"]
    store.cloud.configure(False, epoch, True)
    store.cloud.reconcile()
    assert not broker.active(owner, lease)
    assert store.cloud.status()["jobs"]["failed"] == 1
    assert store.cloud.status()["background_accounted_bytes"] == job["acquisition"]["max_source_bytes"]

def test_source_evidence_reports_deferrals_and_changes(cloud):
    store, broker, owner, asset, _ = cloud
    cap = broker.status()["policy"]["max_source_bytes"]
    status = store.cloud.status()
    assert status["unknown_size_grants"] == 0
    assert status["network_wire_bytes"] is None
    with store.r.db() as db:
        db.execute("UPDATE native_assets SET payload=json_set(payload,'$.duration',430.287) WHERE asset_id=?", (asset,))
        assert store.cloud.source_evidence(db, cap)["over_120_seconds_within_cap"] == 1
        db.execute("UPDATE acquisition_leases SET actual=0 WHERE id='prior'")
        assert store.cloud.source_evidence(db, cap)["source_size_unverified"] == 1
        db.execute("UPDATE acquisition_leases SET actual=? WHERE id='prior'", (cap+1,))
        assert store.cloud.source_evidence(db, cap)["source_exceeds_byte_cap"] == 1


def test_long_recording_uses_source_evidence_not_duration_cap(cloud):
    store, broker, owner, asset, _ = cloud
    with store.r.db() as db:
        db.execute("""UPDATE native_assets SET payload=json_set(payload,'$.duration',430.287)
                      WHERE asset_id=? AND agent_id=?""", (asset, owner))
    store.cloud.configure(True, broker.status()["epoch"], True)
    job = store.cloud.claim(owner)
    assert job and job["duration"] == 430.287
    assert job["acquisition"]["expected_source_bytes"] == 1000000
    assert job["acquisition"]["max_source_bytes"] == broker.status()["policy"]["max_source_bytes"]
    assert store.cloud.claim(owner)["token"] == job["token"]


def test_long_recording_without_bounded_evidence_stays_deferred(cloud):
    store, broker, owner, asset, _ = cloud
    with store.r.db() as db:
        db.execute("""UPDATE native_assets SET payload=json_set(payload,'$.duration',430.287)
                      WHERE asset_id=? AND agent_id=?""", (asset, owner))
        db.execute("UPDATE acquisition_leases SET actual=0 WHERE id='prior'")
    store.cloud.configure(True, broker.status()["epoch"], True)
    assert store.cloud.claim(owner) is None
