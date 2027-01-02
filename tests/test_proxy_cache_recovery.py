"""Regression and synthetic workload checks for bounded proxy retention."""
import time
import unittest
from bridge.media_representations import PreviewCache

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

    def test_skewed_reuse_against_lru_reference(self):
        # Controlled workload: costs are modeled inputs, not measured FFmpeg time.
        from collections import OrderedDict
        workload=[item for i in range(100) for item in
                  [('hero',100),('short-'+str(i),1),('other-'+str(i),1)]]
        lru=OrderedDict()
        baseline_cost=candidate_cost=baseline_misses=candidate_misses=0
        cache=PreviewCache(budget=16,ttl=300)
        try:
            for key,cost in workload:
                if key in lru:
                    lru.move_to_end(key)
                else:
                    baseline_cost+=cost;baseline_misses+=1
                    if len(lru)==2:lru.popitem(last=False)
                    lru[key]=True
                if cache.acquire((key,)):
                    cache.release((key,))
                else:
                    candidate_cost+=cost;candidate_misses+=1
                    self.assertTrue(cache.put((key,),b'12345678',1,1,regeneration_ms=cost))
            print('Synthetic cache workload:',len(workload),'requests; LRU',
                  baseline_misses,'misses /',baseline_cost,'modeled cost units;',
                  'cost aware',candidate_misses,'misses /',candidate_cost,'modeled cost units')
            self.assertLess(candidate_cost,baseline_cost)
        finally:
            cache.close()
