"""No score, complete musical passage, or rendered alignment is inferred."""
import unittest
from types import SimpleNamespace
try:
    from bridge.music_passage_review import music_review_intervals,music_overlap_reviews,capture_coverage
except ImportError:
    from music_passage_review import music_review_intervals,music_overlap_reviews,capture_coverage


def label(kind,start,end,confidence=.91):
    return SimpleNamespace(label=kind,start_us=start,end_us=end,confidence=confidence)


class MusicReview(unittest.TestCase):
    def test_adjacent_music_labels_merge_only_at_true_boundary(self):
        r=music_review_intervals([label('music',0,4_000_000),
            label('orchestra',3_000_000,7_000_000),
            label('music',8_000_000,11_000_000)],'source','r1',12_000_000)
        self.assertEqual([(x['start_us'],x['end_us']) for x in r],
                         [(0,7_000_000),(8_000_000,11_000_000)])
        self.assertEqual(r[0]['observed_labels'],2)
        self.assertFalse(r[0]['complete_passage_verified'])
        self.assertFalse(r[0]['render_authorized'])
        self.assertTrue(r[0]['source_original_preserved'])
    def test_speech_or_weak_music_never_claims_music(self):
        self.assertEqual(music_review_intervals([label('speech',0,2_000_000),
            label('music',0,2_000_000,.65)],'a','r1',4_000_000),[])
    def test_out_of_bounds_or_undocumented_data_rejected(self):
        labels=[label('music',-1,1),label('music',0,11_000_000),
            label('music',3_000_000,3_000_000),
            label('music',0,2_000_000,float('nan'))]
        self.assertEqual(music_review_intervals(labels,'a','r1',10_000_000),[])
    def test_never_fill_silence_or_bridge_gaps(self):
        r=music_review_intervals([label('music',0,2_000_000),
            label('music',2_000_001,5_000_000)],'a','r1',6_000_000)
        self.assertEqual(len(r),2)
        self.assertTrue(all(not x['alignment_verified'] for x in r))
    def test_review_is_bounded(self):
        labels=[label('music',i*2_000_000,i*2_000_000+1_000_000) for i in range(30)]
        r=music_review_intervals(labels,'a','r1',65_000_000,limit=8)
        self.assertEqual(len(r),8)
        self.assertEqual(r[0]['asset_id'],'a')
    def test_pair_review_intersects_both_music_windows_and_exact_overlap(self):
        passages=music_review_intervals([label('music',3_000_000,10_000_000)],'a','r1',12_000_000)
        passages+=music_review_intervals([label('music',1_000_000,5_000_000)],'b','r2',8_000_000)
        match={'first_asset_id':'a','first_revision':'r1','second_asset_id':'b','second_revision':'r2',
               'first_interval_us':[2_000_000,9_000_000],'second_interval_us':[0,7_000_000],
               'basis':'time_constrained_nonstationary_spectral_candidate','similarity':.97}
        reviews=music_overlap_reviews(passages,[match,match])
        self.assertEqual(len(reviews),1)
        self.assertEqual(reviews[0]['first_interval_us'],[3_000_000,7_000_000])
        self.assertEqual(reviews[0]['second_interval_us'],[1_000_000,5_000_000])
        self.assertFalse(reviews[0]['alignment_verified'])
        self.assertFalse(reviews[0]['render_authorized'])
        self.assertFalse(reviews[0]['complete_passage_verified'])
        self.assertEqual(music_overlap_reviews(passages,[dict(match,source_origin_state='shared_origin_suspected')]),[])
        self.assertEqual(music_overlap_reviews(passages,[dict(match,second_revision='stale')]),[])
        self.assertEqual(music_overlap_reviews(passages,[dict(match,second_interval_us=[0,6_000_000])]),[])
        self.assertEqual(music_overlap_reviews(passages[:1],[match]),[])

    def test_capture_coverage_distinguishes_gaps_from_overlapping_recordings(self):
        sources=[dict(asset_id=str(i),revision='r1',capture_time_ms=t,duration_seconds=d)
                 for i,(t,d) in enumerate([(1000,5),(4000,4),(10000,2)])]
        result=capture_coverage(sources+[sources[0]])
        self.assertEqual(result['recording_count'],3)
        self.assertEqual(result['coverage_span_us'],11_000_000)
        self.assertEqual(result['covered_us'],9_000_000)
        self.assertEqual(result['overlapping_recording_time_us'],2_000_000)
        self.assertEqual(result['gaps'],[dict(start_us=7_000_000,end_us=9_000_000,duration_us=2_000_000)])
        self.assertEqual(result['uncovered_us'],2_000_000)
        self.assertFalse(result['continuity_verified'])
        self.assertFalse(result['render_authorized'])
        self.assertEqual(capture_coverage([])['gap_count'],0)

    def test_invalid_limits_yield_no_evidence(self):
        self.assertEqual(music_review_intervals([label('music',0,1)],'a','r1',0),[])
        self.assertEqual(music_review_intervals([label('music',0,1)],'a','r1',10,limit=True),[])


if __name__=='__main__':
    unittest.main()
