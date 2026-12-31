"""Playback preparation never acquires a source on a cache-only miss."""
import asyncio
from pathlib import Path

import pytest

from bridge.mcp_footage import FootageBrowser
from test_mcp_footage import shared_asset
from test_native_agents import native


def test_cache_only_miss_cannot_acquire(native, monkeypatch):
    asset, _ = shared_asset(native)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    monkeypatch.setattr(native.browser_previews, "cached_window", lambda *args: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("cache-only request attempted source acquisition")

    monkeypatch.setattr(native.browser_previews, "source", forbidden)
    browser = FootageBrowser(lambda: native.r)
    with pytest.raises(ValueError, match="not cached"):
        asyncio.run(browser.open(asset, "r1", profile="standard", cache_only=True))
    assert not browser.sessions
    assert browser.opening == 0


def test_embedded_playback_core_matches_shared_source():
    root = Path(__file__).resolve().parents[1]
    core = (root / "bridge/playback_core.js").read_text().strip()
    for name in ("blackbox-portable-dashboard.html", "bridge/footage_browser.html"):
        html = (root / name).read_text()
        embedded = html.split("/* PLAYBACK_CORE_BEGIN */\n", 1)[1].split("\n/* PLAYBACK_CORE_END */", 1)[0]
        assert embedded == core


def test_cached_mcp_open_rechecks_access_without_acquisition(native, monkeypatch):
    from bridge.media_representations import representation_key

    asset, _ = shared_asset(native)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    broker = native.browser_previews
    duration = broker.source(asset, "r1", online=False)[2]
    end = min(duration, 20)
    key = representation_key(asset, "r1", 0, end, "standard")
    assert broker.cache.put(key, b"derived fixture", duration, end)

    def forbidden(*args, **kwargs):
        raise AssertionError("cache-only open attempted source acquisition")

    monkeypatch.setattr(broker, "open", forbidden)
    browser = FootageBrowser(lambda: native.r)

    async def run():
        opened = await browser.open(asset, "r1", profile="standard", cache_only=True)
        assert opened["state"] == "ready"
        assert browser.chunk(opened["session_id"], 0)[1] == b"derived fixture"
        native.retrieval.set_scope(asset, "private")
        with pytest.raises(ValueError, match="unavailable"):
            browser.chunk(opened["session_id"], 0)
        browser.close(opened["session_id"])

    asyncio.run(run())


def test_readiness_does_not_probe_source(native, monkeypatch):
    asset, _ = shared_asset(native)
    broker = native.browser_previews

    def forbidden(*args, **kwargs):
        raise AssertionError("readiness must not probe a source")

    monkeypatch.setattr(broker, "source", forbidden)
    revision = native.r.get(asset)["revision"]
    readiness = broker.availability(asset, revision)["readiness"]
    assert readiness["schema_version"] == 1
    assert readiness["source_revision"] == revision
    assert readiness["playback"] == "UNKNOWN"
    assert readiness["representation"] is None


def test_prefetch_metrics_are_validated_and_aggregated():
    from bridge.qoe import Event, aggregate, reduce_events

    event = Event.model_validate({
        "session_id": "a" * 32, "trace_id": "a" * 32, "span_id": "b" * 16,
        "sequence": 0, "platform": "web", "asset_id": "c" * 64,
        "kind": "resources", "monotonic_ms": 1,
        "prefetch_hit": True, "prefetch_bytes": 100, "prefetch_waste_bytes": 25,
    })
    event.validate_semantics()
    row = reduce_events([event.model_dump()])
    metrics = aggregate([row])
    assert metrics["prefetch_samples"] == 1
    assert metrics["prefetch_hit_rate"] == 1
    assert metrics["prefetch_bytes"] == 100
    assert metrics["prefetch_waste_bytes"] == 25
    assert aggregate([{}])["prefetch_hit_rate"] is None
