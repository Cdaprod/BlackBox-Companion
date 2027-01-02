"""Durable-only window transport and scratch admission regression tests."""
import asyncio
import subprocess
from collections import namedtuple

import pytest

from bridge.browser_previews import BrowserPreviews
from bridge.mcp_footage import FootageBrowser, CHUNK
from bridge.scratch_space import scratch_directory, DISK_RESERVE, CLEANUP_HEADROOM
from test_durable_representations import native, pilot, movie, publish


def test_scratch_reserves_by_device_and_cleans_up(tmp_path, monkeypatch):
    import bridge.scratch_space as scratch
    usage = namedtuple("Usage", "total used free")
    free = DISK_RESERVE + CLEANUP_HEADROOM + 1000
    monkeypatch.setattr(scratch.shutil, "disk_usage", lambda path: usage(free, 0, free))
    with scratch_directory(800, [tmp_path]) as folder:
        assert folder.is_dir()
        with pytest.raises(ValueError, match="filesystem_reserve"):
            with scratch_directory(300, [tmp_path]):
                pass
    assert not folder.exists()
    with scratch_directory(800, [tmp_path]) as second:
        assert second.exists()


def test_scratch_refuses_symlinks_and_nonprivate_roots(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    public = tmp_path / "public"
    public.mkdir(mode=0o755)
    public.chmod(0o755)
    for path in (link, public):
        with pytest.raises(ValueError, match="filesystem_reserve"):
            with scratch_directory(1, [path]):
                pass


def test_durable_windows_decode_seek_and_reuse_without_photos(native, pilot, movie, monkeypatch):
    store, agent, asset, _ = pilot
    publish(store, agent, asset, movie)
    native.retrieval.set_scope(asset, "personal")
    monkeypatch.setattr(native.r, "native", native, raising=False)
    broker = BrowserPreviews(native.r, native)
    native.browser_previews = broker
    broker.durable = store
    browser = FootageBrowser(lambda: native.r)
    with native.r.db() as db:
        before = db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0]

    async def read_window(position):
        result = await browser.open_window(asset, "r1", position)
        key = result["session_id"]
        try:
            for _ in range(300):
                result = browser.status(key)
                if result["state"] in ("ready", "unavailable"):
                    break
                await asyncio.sleep(.05)
            assert result["state"] == "ready", result
            assert result["fragmented"] and "avc1." in result["mime_type"]
            data = b"".join(browser.chunk(key, i)[1] for i in range(0, result["size"], CHUNK))
            assert b"moof" in data and b"moov" in data
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0",
                            "-frames:v", "1", "-f", "null", "-"], input=data, check=True)
            return result, data
        finally:
            browser.close(key)

    async def run():
        first, data = await read_window(0)
        second, _ = await read_window(5.5)
        again, same = await read_window(0)
        assert (first["start_seconds"], first["end_seconds"]) == (0, 5)
        assert (second["start_seconds"], second["end_seconds"]) == (5, 10)
        assert first["mime_type"] == second["mime_type"]
        assert same == data
        with pytest.raises(ValueError):
            await browser.open_window(asset, "wrong-revision", 0)
        native.retrieval.set_scope(asset, "private")
        with pytest.raises(ValueError):
            await browser.open_window(asset, "r1", 0)

    try:
        asyncio.run(run())
        with native.r.db() as db:
            assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == before
    finally:
        broker.cache.close()

def test_opt_in_local_queue_resumes_and_never_grants_network(native, pilot, monkeypatch):
    from bridge.durable_representations import DurableRepresentations
    store, agent, asset, root = pilot
    monkeypatch.setattr(native.r, "native", native, raising=False)
    native.retrieval.set_scope(asset, "personal")
    monkeypatch.delenv("BLACKBOX_LOCAL_MATERIALIZATION", raising=False)
    assert store.claim(agent) is None
    monkeypatch.setenv("BLACKBOX_LOCAL_MATERIALIZATION", "1")
    store = DurableRepresentations(native.r, root)
    job = store.claim(agent)
    assert job and job["network_allowed"] is False
    assert store.claim_indexed(agent, asset, "r1", "unrelated") is None
    from fastapi import HTTPException
    native.retrieval.set_scope(asset, "private")
    with pytest.raises(HTTPException) as denied:
        store.grant(agent, job["token"])
    assert denied.value.status_code == 410
    native.retrieval.set_scope(asset, "personal")
    store.abort(agent, job["token"], "source_unavailable")
    restored = DurableRepresentations(native.r, root)
    assert restored.claim(agent) is None  # No automatic retries on failed locality.
    with native.r.db() as db:
        db.execute("UPDATE media_assets SET revision='r2' WHERE id=?", (asset,))
        db.execute("UPDATE native_assets SET payload=json_set(payload,'$.revision','r2') WHERE asset_id=?", (asset,))
    changed = restored.claim(agent)
    assert changed and changed["revision"] == "r2" and not changed["network_allowed"]
    with native.r.db() as db:
        assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0


def test_background_budget_preview_is_read_only_and_preserves_headroom(native):
    import time
    from test_acquisition_policy import setup, configure
    broker, agent, asset = setup(native)
    configure(broker)
    gib = 1024 ** 3
    now = time.time()
    with native.r.db() as db:
        db.execute("""INSERT INTO acquisition_leases
            (id,owner,asset,revision,purpose,epoch,state,reserved,actual,created,expires)
            VALUES('historical',?,?,?,'preview',1,'expired',?,0,?,?)""",
            (agent, asset, 'r1', 10*gib, now-7200, now-7000))
        before = db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0]
        result = broker.background_preview(db, 256*1024**2, now)
        assert result["dry_run"] and not result["eligible"] and not result["reservation_created"]
        assert result["background_cap_bytes"] == 10*gib
        assert result["interactive_headroom_bytes"] == 8*gib
        assert result["safety_bytes"] == 2*gib
        assert "protected_headroom" in result["reasons"]
        assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == before
        with pytest.raises(ValueError):
            broker.background_preview(db, -1, now)
