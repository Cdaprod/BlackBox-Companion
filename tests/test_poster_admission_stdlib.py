"""Poster-layer admission is independent of already-sampled visual evidence.

Pure Python; no Photos access, external transfer or runtime database writes.
"""
import unittest
from bridge.poster_admission import needs_poster


class PosterGapTests(unittest.TestCase):
    def test_uncovered_video(self):
        self.assertTrue(needs_poster(dict(poster=False,description=False,sampled=False,summary=False)))

    def test_sampled_visual_remains_poster_gap(self):
        self.assertTrue(needs_poster(dict(poster=False,description=False,sampled=True,summary=False)))

    def test_semantic_summary_does_not_make_poster(self):
        self.assertTrue(needs_poster(dict(poster=False,description=True,sampled=True,summary=True)))

    def test_existing_poster_never_reacquired(self):
        self.assertFalse(needs_poster(dict(poster=True,description=False,sampled=True,summary=True)))

    def test_ineligible_or_incomplete_coverage_denied(self):
        for value in (None,False,{},dict(poster=False),dict(poster=None,description=False,sampled=False,summary=False)):
            self.assertFalse(needs_poster(value))

    def test_numeric_booleans_are_not_authorized_facts(self):
        self.assertFalse(needs_poster(dict(poster=0,description=False,sampled=False,summary=False)))
        self.assertFalse(needs_poster(dict(poster=False,description=False,sampled=1,summary=False)))


if __name__=='__main__':
    unittest.main()
