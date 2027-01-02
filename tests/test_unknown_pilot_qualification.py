"""Representative pilot contracts. All sources and publications here are synthetic."""
import hashlib
import json
import time

import pytest

from bridge import unknown_pilot_qualification as q
from bridge.durable_representations import identity
from test_cloud_materialization import cloud, enable_unknown
from test_native_agents import native


def observation(size=1000, outcome="acquired"):
    return dict(elapsed_ms=120, first_byte_ms=15 if size else None,
                delivered_bytes=size, progress=[dict(elapsed_ms=20, fraction=0.1)],
                outcome=outcome)


def test_duration_bands_do_not_count_trivial_clips():
    assert [q.band(n) for n in (0.033, 10, 29.9, 30, 120, 300, 600, 601)] == [
        "functional_only", "10_30", "10_30", "30_120", "120_300",
        "300_600", "300_600", "over_600"]
    assert q.band(None) == q.band(float("nan")) == "unknown"


def publish(store, broker, owner, job, remote, measured=True):
    lease, token = job["acquisition"]["id"], job["token"]
    assert store.cloud.begin(owner, token)["started"]
    kwargs = {"pilot_observation": observation()} if measured else {}
    broker.finish(owner, lease, 1000, "retained", **kwargs)
    broker.finish(owner, lease, 1000, "completed")
    remote.data = ("fixture-" + token).encode()
    digest = hashlib.sha256(remote.data).hexdigest()
    with store.r.db() as db:
        asset, revision = db.execute(
            "SELECT asset,revision FROM cloud_materialization_jobs WHERE token=?", (token,)).fetchone()
        db.execute("UPDATE cloud_materialization_jobs SET state='staged' WHERE token=?", (token,))
    folder = store.root / identity(asset, revision)
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(dict(
        asset=asset, revision=revision, cloud_job=token, digest=digest, size=len(remote.data))))
    (folder / "desktop.json").write_text(json.dumps(dict(
        store_id=remote.identity, digest=digest, size=len(remote.data))))
    store.cloud.reconcile()
    return digest


def prepare_pilot(cloud, monkeypatch):
    store, broker, owner, asset, remote = cloud
    epoch = enable_unknown(cloud)
    with store.r.db() as db:
        db.execute("UPDATE native_assets SET payload=json_set(payload,'$.duration',0.033) WHERE asset_id=?", (asset,))
    digest = publish(store, broker, owner, store.cloud.claim(owner), remote, measured=False)
    store.cloud.qualify_unknown(1, [dict(digest=digest, first_ms=1, seek_ms=1, replay_ms=1,
                                        source_leases_before=0, source_leases_after=0)])
    store.cloud.configure_unknown(epoch, True, enabled=False)
    with store.r.db() as db:
        q.install(db)
    with pytest.raises(ValueError):
        store.cloud.resume_representative(epoch - 1, True)
    store.cloud.resume_representative(epoch, True)
    monkeypatch.setattr(store.r.native.retrieval, "can_access", lambda *_: True)
    from bridge.native_agents import Discovery
    items = store.r.native.discover(owner, Discovery(assets=[
        dict(local_identifier=f"representative-{n}", cloud_identifier=f"representative-{n}",
             revision="r1", filename=f"fixture-{n}.mov", duration=duration,
             width=1920, height=1080)
        for n, duration in enumerate((12, 45, 180, 430.287, 700))
    ]))["assets"]
    with store.r.db() as db:
        for n, item in enumerate(items):
            db.execute("INSERT INTO durable_local_outcomes VALUES(?,?,?,'r1','cloud_only',?)",
                       (f"rep-{n}", owner, item["asset_id"], time.time()))
            db.execute("INSERT INTO durable_pilot(asset,revision,state,kind) VALUES(?,'r1','source_unavailable','local_queue')",
                       (item["asset_id"],))
    return epoch


def release_window(store):
    # Simulate rolling expiry without changing production policy or wall time.
    with store.r.db() as db:
        db.execute("""UPDATE acquisition_leases SET created=? WHERE id IN
            (SELECT lease FROM unknown_size_pilot_jobs)""", (time.time()-86401,))


def receipt(case, digest):
    return dict(case_id=case, digest=digest, first_ms=20, seek_ms=25, replay_ms=15,
                source_leases_before=1, source_leases_after=1,
                measurement="browser_presented_frame", continuous_decode=True, presented_frames=1)


def test_representative_gates_and_accounting(cloud, monkeypatch):
    store, broker, owner, _, remote = cloud
    prepare_pilot(cloud, monkeypatch)
    digests = []
    for duration in (12, 45, 180):
        release_window(store)
        job = store.cloud.claim(owner)
        assert job["duration"] == duration
        digests.append(publish(store, broker, owner, job, remote))
    status = store.cloud.status()["unknown_size_pilot"]["representative"]
    assert status["representative_verified"] == 3
    assert status["dimensions"]["representative_acquisition"] == "pending"
    assert any(c["duration_seconds"] == 0.033 and c["band"] == "functional_only"
               for c in status["cases"])
    assert store.cloud.claim(owner) is None
    cases = [c for c in status["cases"] if c["band"] in q.BANDS]
    evidence = [receipt(c["case_id"], d) for c, d in zip(cases, digests)]
    bad = [dict(e) for e in evidence]
    bad[0]["source_leases_after"] = 2
    with pytest.raises(ValueError):
        store.cloud.qualify_unknown(3, bad)
    bad[0] = dict(evidence[0], measurement="decode_only")
    with pytest.raises(ValueError):
        store.cloud.qualify_unknown(3, bad)
    store.cloud.qualify_unknown(3, evidence)
    assert store.cloud.status()["unknown_size_pilot"]["qualified_gates"] == [1, 3]
    release_window(store)
    assert store.cloud.claim(owner)["duration"] == 430.287


def test_timeout_recovery_is_distinct_and_charged(cloud, monkeypatch):
    store, broker, owner, _, remote = cloud
    prepare_pilot(cloud, monkeypatch)
    release_window(store)
    job = store.cloud.claim(owner)
    lease = job["acquisition"]["id"]
    assert store.cloud.begin(owner, job["token"])["started"]
    broker.finish(owner, lease, 0, "failed", "unknown", observation(0, "timeout"))
    status = store.cloud.status()["unknown_size_pilot"]
    assert status["enabled"] and status["accounted_bytes"] >= 512 * 1024**2
    assert status["representative"]["dimensions"]["timeout_recovery"] == "not_yet_observed"
    release_window(store)
    next_job = store.cloud.claim(owner)
    assert next_job["local_identifier"] != job["local_identifier"]
    publish(store, broker, owner, next_job, remote)
    status = store.cloud.status()["unknown_size_pilot"]
    assert status["representative"]["dimensions"]["timeout_recovery"] == "observed_distinct_recovery"


def test_observation_requires_owner_and_consistent_bytes(cloud, monkeypatch):
    store, broker, owner, _, _ = cloud
    prepare_pilot(cloud, monkeypatch)
    release_window(store)
    job = store.cloud.claim(owner)
    lease = job["acquisition"]["id"]
    with pytest.raises(ValueError):
        broker.finish(owner, lease, 1000, "retained")
    with pytest.raises(ValueError):
        broker.finish(owner, lease, 999, "retained", pilot_observation=observation())
    with pytest.raises(ValueError):
        broker.finish(owner, lease, 1000, "retained",
                      pilot_observation=dict(observation(), first_byte_ms=121))
    assert broker.finish(owner, lease, 1000, "retained", pilot_observation=observation())["recorded"]
