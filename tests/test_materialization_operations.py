import hashlib
import json
import os
import time

import pytest

from bridge.durable_representations import ENCODER, identity
from bridge.materialization_report import summarize
from tools.playback_eviction_audit import audit, MIN_AGE
from test_local_materialization_worker import setup
from test_desktop_representations import desktop


def make_rep(root, asset, data, remote=False, local=True):
    folder = root / identity(asset, "r1")
    folder.mkdir()
    digest = hashlib.sha256(data).hexdigest()
    meta = dict(asset=asset, revision="r1", encoder=ENCODER, size=len(data),
                digest=digest, source_duration=10)
    (folder / "manifest.json").write_text(json.dumps(meta))
    if local:
        (folder / "video.mp4").write_bytes(data)
    if remote:
        (folder / "desktop.json").write_text(json.dumps(
            dict(store_id=remote.identity, digest=digest, size=len(data))))
    return folder, meta


def test_report_counts_current_evidence_and_presented_frames_only(setup):
    db, state, root = setup
    now = time.time()
    for i in (1, 2):
        folder, _ = make_rep(root, f"{i:032x}", b"sample", local=i == 1)
        (folder / "desktop.json").write_text(json.dumps({
            "store_id": "store", "digest": hashlib.sha256(b"sample").hexdigest(), "size": 6}))
    with state:
        state.execute("INSERT INTO attempts VALUES(?,'r1','agent','deferred',0,1,0,'cloud_only_verified')",
                      (f"{3:032x}",))
        state.execute("INSERT INTO attempts VALUES(?,'r1','agent','verified',0,?,6,NULL)",
                      (f"{4:032x}", now))
    db.execute("CREATE TABLE qoe_sessions(payload TEXT,updated REAL)")
    for measurement, ms in (("presented", 100), ("decoded", 1)):
        db.execute("INSERT INTO qoe_sessions VALUES(?,?)",
                   (json.dumps(dict(measurement=measurement, platform="web", ttff_ms=ms)), now))
    db.commit()
    report = summarize(db, root, root.parent / "state/progress.sqlite3", None, now)
    assert report["eligible_videos"] == 12
    assert report["representations"]["full_duration"] == 2
    assert report["representations"]["desktop_published"] == 2
    assert report["storage"]["duplicate_payload_bytes"] == 6
    assert report["source_observations"]["last_cloud_only"] == 1
    assert report["preparation"]["verified_last_24h"] == 1
    assert report["presented_ttff_ms_last_24h"]["web"]["p95"] == 100
    assert f"{1:032x}" not in json.dumps(report)


def test_report_intelligence_evidence_is_revision_scoped(setup):
    db, _, root = setup
    db.execute("CREATE TABLE media_analysis(asset_id TEXT,revision TEXT,state TEXT,result TEXT)")
    db.execute("CREATE TABLE retrieval_records(asset_id TEXT,revision TEXT,space TEXT,vector BLOB)")
    a, b, c = (f"{i:032x}" for i in (1, 2, 3))
    db.executemany("INSERT INTO media_analysis VALUES(?,?,?,?)", [
        (a, "r1", "completed", '{}'), (b, "old", "completed", '{}'),
        (c, "r1", "completed", '{"purpose":"quality"}')])
    db.executemany("INSERT INTO retrieval_records VALUES(?,?,?,?)", [
        (a, "r1", '{"modality":"shared_text_visual"}', b"v"),
        (b, "r1", '{"modality":"shared_text_visual"}', b"v"),
        (c, "old", '{"modality":"shared_text_visual"}', b"v")])
    evidence = summarize(db, root, None, None, owner="agent")["intelligence_evidence"]
    assert evidence["semantic_analysis_videos"] == 1
    assert evidence["shared_vector_videos"] == 2
    assert evidence["any_evidence_videos"] == 2


def test_eviction_audit_requires_remote_integrity_and_never_deletes(tmp_path, desktop):
    store, _ = desktop
    root = tmp_path / "durable"
    root.mkdir(mode=0o700)
    data = b"realistic bytes" * 50
    folder, meta = make_rep(root, "1"*32, data, remote=store)
    store.publish(folder / "video.mp4", meta["digest"], len(data))
    now = time.time()
    os.utime(folder / "video.mp4", (now-2*MIN_AGE, now-2*MIN_AGE))
    denied = audit(root, store, lambda *_: False, now=now)
    assert denied["states"] == {"authorization_denied": 1}
    limited = audit(root, store, lambda *_: True, now=now, max_bytes=1)
    assert limited["states"] == {"verification_budget": 1}
    result = audit(root, store, lambda *_: True, now=now)
    assert result["verified_redundant_bytes"] == len(data)
    assert result["states"] == {"verified_requires_quiescence": 1}
    assert result["deletion_allowed"] is False
    assert (folder / "video.mp4").read_bytes() == data


def test_eviction_grace_and_invalid_bounds(tmp_path, desktop):
    store, _ = desktop
    root = tmp_path / "durable"
    root.mkdir(mode=0o700)
    make_rep(root, "2"*32, b"sample", remote=store)
    assert audit(root, store, lambda *_: True)["states"] == {"retention_grace": 1}
    with pytest.raises(ValueError):
        audit(root, store, lambda *_: True, limit=257)

def test_report_counts_only_current_unexpired_mcp_cache_metadata(setup):
    import threading
    from types import SimpleNamespace
    from bridge.media_representations import representation_key
    db, state, root = setup
    now = 100
    keys = [representation_key(f"{i:032x}", "r1", 0, 20, "standard") for i in (1, 2, 3)]
    entry = dict(duration=30, size=1024, until=200)
    cache = SimpleNamespace(lock=threading.RLock(), clock=lambda: now, entries={
        keys[0]: entry, keys[1]: {**entry, "until": 99},
        (keys[2][0], "old", *keys[2][2:]): entry})
    report = summarize(db, root, root.parent / "state/progress.sqlite3", None, cache=cache)
    assert report["representations"]["cached_mcp_startup_candidates"] == 1
    assert report["representations"]["mcp_startup_candidates"] == 1


def test_playback_report_is_scoped_to_authenticated_agent(setup):
    db, _, root = setup
    db.execute("INSERT INTO media_agents VALUES('other',0)")
    asset = "f" * 32
    db.execute("INSERT INTO media_assets VALUES(?,'apple_photos','r1')", (asset,))
    db.execute("INSERT INTO native_assets VALUES(?,'other',?)",
               (asset, json.dumps({"revision":"r1","media_type":"video","duration":12})))
    make_rep(root, asset, b"other private video")
    db.commit()
    mine = summarize(db, root, None, None, owner="agent")
    other = summarize(db, root, None, None, owner="other")
    assert mine["eligible_videos"] == 12 and mine["representations"]["full_duration"] == 0
    assert other["eligible_videos"] == 1 and other["representations"]["full_duration"] == 1
