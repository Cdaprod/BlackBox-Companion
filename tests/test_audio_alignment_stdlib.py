"""Standard-library tests for bounded candidate acoustic alignment."""
import unittest
from bridge.audio_alignment import align_bins


def observation(index,band,rms=.2,chroma=None):
    bands=[0.0]*8
    bands[band]=1.0
    row={'start_us':index*1_000_000,'end_us':(index+1)*1_000_000,
         'rms':rms,'bands':bands}
    if chroma is not None:row['chroma']=chroma
    return row


class AlignmentTests(unittest.TestCase):
    def test_unique_nonstationary_overlap_is_only_candidate(self):
        sequence=[0,3,7,2,5,1,6]
        first=[observation(i,index) for i,index in enumerate(sequence)]
        second=[observation(i,index) for i,index in enumerate(sequence)]
        answer=align_bins(first,second,0)
        self.assertIsNotNone(answer)
        self.assertEqual(answer['approximate_offset_us'],0)
        self.assertEqual(answer['matched_bins'],len(sequence))
        self.assertEqual(answer['similarity'],1)
        self.assertFalse(answer['verified'])
        self.assertFalse(answer['alignment_verified'])

    def test_time_limited_shift_candidate(self):
        sequence=[0,3,7,2,5,1,6]
        first=[observation(i,index) for i,index in enumerate(sequence)]
        # Right source begins 2 seconds later; it contains the same sequence
        # as the later interval of the left source.
        second=[observation(i,index) for i,index in enumerate(sequence[2:])]
        candidate=align_bins(first,second,2_000_000)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate['approximate_offset_us'],2_000_000)

    def test_stationary_noise_is_not_overlap(self):
        uniform=[observation(i,3) for i in range(8)]
        self.assertIsNone(align_bins(uniform,uniform,0))

    def test_repeated_pattern_is_ambiguous(self):
        repeated=[observation(i,[0,7][i%2]) for i in range(8)]
        self.assertIsNone(align_bins(repeated,repeated,0))

    def test_wrong_spectra_and_too_short_cannot_match(self):
        left=[observation(i,b) for i,b in enumerate([0,3,7,2,5,1,6])]
        right=[observation(i,b) for i,b in enumerate([4,4,4,4,4,4,4])]
        self.assertIsNone(align_bins(left,right,0))
        self.assertIsNone(align_bins(left[:3],left[:3],0))

    def test_invalid_energy_time_and_untrusted_features_are_ignored(self):
        first=[observation(i,b) for i,b in enumerate([0,3,7,2,5,1,6])]
        missing=[dict(x,rms=0.005) for x in first]
        self.assertIsNone(align_bins(first,missing,0))
        self.assertIsNone(align_bins(first,first,-1))
        self.assertIsNone(align_bins(first,first,0,max_lag_seconds=9))
        broken=[dict(x,end_us=x['start_us']+2_000_000) for x in first]
        self.assertIsNone(align_bins(first,broken,0))

    def test_exact_paired_source_spans(self):
        seq=[0,3,7,2,5,1,6]
        left=[observation(i,b) for i,b in enumerate(seq)]
        right=[observation(i,b) for i,b in enumerate(seq[2:])]
        got=align_bins(left,right,2_000_000)
        self.assertEqual(got['first_interval_us'],[2_000_000,7_000_000])
        self.assertEqual(got['second_interval_us'],[0,5_000_000])
        self.assertFalse(got['verified'])

    def test_duplicate_bins_are_not_order_dependent(self):
        seq=[0,3,7,2,5,1,6]
        left=[observation(i,b) for i,b in enumerate(seq)]
        ambiguous=[observation(2,4),*left]
        self.assertIsNone(align_bins(ambiguous,left,0))
        self.assertIsNone(align_bins(left+[observation(2,4)],left,0))

    def test_rounded_continuity_is_not_exact_continuity(self):
        left=[observation(i,b) for i,b in enumerate([0,3,7,2])]
        for i,row in enumerate(left):
            row['start_us']+=i*20_000
            row['end_us']+=i*20_000
        self.assertIsNone(align_bins(left,left,0))

    def test_malformed_clock_and_input_are_rejected(self):
        seq=[observation(i,b) for i,b in enumerate([0,3,7,2])]
        for offset in (True,10**500):
            self.assertIsNone(align_bins(seq,seq,offset))
        self.assertIsNone(align_bins(None,seq,0))
        self.assertIsNone(align_bins(seq,seq,0,max_lag_seconds=True))

    def test_valid_chroma_can_refine_without_claiming_continuity(self):
        seq=[0,3,7,2,5,1,6]
        left=[observation(i,b,chroma=[1.0 if x==b else 0 for x in range(12)]) for i,b in enumerate(seq)]
        right=[observation(i,b,chroma=[1.0 if x==b else 0 for x in range(12)]) for i,b in enumerate(seq)]
        got=align_bins(left,right,0)
        self.assertEqual(got['similarity'],1.0)
        self.assertIn('uncertainty',got)


if __name__ == '__main__':
    unittest.main()
