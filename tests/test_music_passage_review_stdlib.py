"""No score, complete musical passage, or rendered alignment is inferred."""
import unittest
from types import SimpleNamespace
try:
    from bridge.music_passage_review import music_review_intervals
except ImportError:
    from music_passage_review import music_review_intervals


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
    def test_invalid_limits_yield_no_evidence(self):
        self.assertEqual(music_review_intervals([label('music',0,1)],'a','r1',0),[])
        self.assertEqual(music_review_intervals([label('music',0,1)],'a','r1',10,limit=True),[])


if __name__=='__main__':
    unittest.main()
