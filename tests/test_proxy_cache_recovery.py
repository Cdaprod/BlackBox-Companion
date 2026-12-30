"""Regression coverage for bounded proxy retention and offline cached reads."""
import time

import unittest

# Native fixture is available in the pytest environment; the cache tests also
# run with the standard library on hosts without the application dependencies.
try:
    import pytest
except ModuleNotFoundError:
    pass
else:
    from test_native_agents import native
from bridge.media_representations import PreviewCache, representation_key


def test_cached_preview_survives_offline_agent_but_not_revocation(native):
    import pytest
    from fastapi import HTTPException
    from test_mcp_footage import shared_asset
    from bridge.browser_previews import OpenPreview
    asset, agent = shared_asset(native)
    broker = native.browser_previews
    key = representation_key(asset, 'r1', 0, 5, 'standard')
    assert broker.cache.put(key, b'cached proxy', 12, 5)
    request = OpenPreview(asset_id=asset, revision='r1', start=0, end=5, profile='standard')
    session = broker.open(request, interactive=True)['session_id']
    try:
        with native.r.db() as db:
            db.execute('UPDATE media_agents SET last_seen=0 WHERE id=?', (agent,))
        assert broker.read(broker.get(session), 0, 100)[0] == b'cached proxy'
        native.retrieval.set_scope(asset, 'private')
        with pytest.raises(HTTPException):
            broker.get(session)
    finally:
        broker.remove(session)
        broker.cache.close()



class CacheRetentionTests(unittest.TestCase):
    def test_cache_prefers_measured_expensive_entries_and_collects_idle(self):
        cache = PreviewCache(budget=12, ttl=.5)
        try:
            assert cache.put(('expensive',), b'aaaaaa', 1, 1, regeneration_ms=100)
            assert cache.put(('cheap',), b'bbbbbb', 1, 1, regeneration_ms=1)
            assert cache.put(('new',), b'cccccc', 1, 1, regeneration_ms=5)
            assert cache.acquire(('cheap',)) is None
            assert cache.acquire(('expensive',))
            deadline = time.monotonic() + 3
            while ('new',) in cache.entries and time.monotonic() < deadline:
                time.sleep(.01)
            assert ('new',) not in cache.entries
            assert cache.read_range(('expensive',), 0, 6)[0] == b'aaaaaa'
            cache.release(('expensive',))
            assert cache.bytes == 0
        finally:
            cache.close()


    def test_failed_cache_admission_preserves_existing_entries(self):
        cache = PreviewCache(budget=12)
        try:
            assert cache.put(('pinned',), b'aaaaaa', 1, 1)
            assert cache.acquire(('pinned',))
            assert cache.put(('free',), b'bbbbbb', 1, 1)
            assert not cache.put(('new',), b'ccccccc', 1, 1)
            assert ('free',) in cache.entries
            cache.release(('pinned',))
        finally:
            cache.close()
