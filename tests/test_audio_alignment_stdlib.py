"""Standard-library tests for bounded candidate acoustic alignment."""
import unittest
from bridge.audio_alignment import align_bins,event_overlap_candidates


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

    def test_nonadjacent_observed_recordings_are_compared(self):
        seq=[0,3,7,2,5,1,6,4]
        sources=[{'asset_id':key,'revision':'r1','capture_time_ms':stamp,'duration_seconds':duration}
                 for key,stamp,duration in [('a',1000,8),('unobserved',2000,2),('c',3000,6)]]
        records={('a','r1'):[observation(i,b) for i,b in enumerate(seq)],
                 ('c','r1'):[observation(i,b) for i,b in enumerate(seq[2:])]}
        matches,scope=event_overlap_candidates(sources,records)
        self.assertEqual(scope,{'compared_pairs':1,'truncated':False})
        self.assertEqual(len(matches),1)
        self.assertEqual(matches[0]['first_asset_id'],'a')
        self.assertEqual(matches[0]['second_asset_id'],'c')
        self.assertEqual(matches[0]['first_interval_us'],[2_000_000,8_000_000])
        self.assertFalse(matches[0]['alignment_verified'])

    def test_pair_budget_and_malformed_capture_time(self):
        sources=[{'asset_id':str(i),'revision':'r1','capture_time_ms':1000,'duration_seconds':7}
                 for i in range(4)]
        records={(s['asset_id'],'r1'):[observation(i,b) for i,b in enumerate([0,3,7,2,5,1,6])]
                 for s in sources}
        sources.append({'asset_id':'invalid','revision':'r1','capture_time_ms':None,'duration_seconds':7})
        matches,scope=event_overlap_candidates(sources,records,max_pairs=2)
        self.assertEqual(scope,{'compared_pairs':2,'truncated':True})
        self.assertEqual(len(matches),2)
        self.assertTrue(all(not m['verified'] for m in matches))

    def test_identical_rich_receipts_flag_shared_origin_without_proving_duplicate(self):
        sources=[dict(asset_id=k,revision='r1',capture_time_ms=1000,duration_seconds=7) for k in ('a','b')]
        rows=[dict(observation(i,b,chroma=[1.0 if x==b else 0 for x in range(12)]),
                   zero_crossing=.1,energy_onset=[.1]*10) for i,b in enumerate([0,3,7,2,5,1,6])]
        records={('a','r1'):rows,('b','r1'):[dict(x) for x in rows]}
        match=event_overlap_candidates(sources,records)[0][0]
        self.assertEqual(match['source_origin_state'],'shared_origin_suspected')
        self.assertFalse(match['duplicate_verified'])
        self.assertFalse(match['independent_recordings_verified'])
        self.assertFalse(match['alignment_verified'])
        records[('b','r1')][0]['zero_crossing']=.11
        match=event_overlap_candidates(sources,records)[0][0]
        self.assertEqual(match['source_origin_state'],'unverified')
        self.assertEqual(match['similarity'],1.0)
        records[('b','r1')]=[dict(x) for x in rows]
        records[('b','r1')][0].pop('energy_onset')
        self.assertEqual(event_overlap_candidates(sources,records)[0][0]['source_origin_state'],'unverified')

    def test_valid_chroma_can_refine_without_claiming_continuity(self):
        seq=[0,3,7,2,5,1,6]
        left=[observation(i,b,chroma=[1.0 if x==b else 0 for x in range(12)]) for i,b in enumerate(seq)]
        right=[observation(i,b,chroma=[1.0 if x==b else 0 for x in range(12)]) for i,b in enumerate(seq)]
        got=align_bins(left,right,0)
        self.assertEqual(got['similarity'],1.0)
        self.assertIn('uncertainty',got)




class WaveformTests(unittest.TestCase):
    def test_two_anchor_delay_and_ambiguity(self):
        import numpy as np
        from bridge.audio_alignment import waveform_correspondence
        rng=np.random.default_rng(17)
        first=rng.normal(0,.1,48000)
        lag=1739
        second=np.r_[rng.normal(0,.1,lag),first[:-lag]]*.6+rng.normal(0,.002,len(first))
        result=waveform_correspondence(first,second)
        self.assertEqual(result['lag_samples'],lag)
        self.assertTrue(result['waveform_correspondence_verified'])
        self.assertFalse(result['musical_continuity_verified'])
        self.assertFalse(result['splice_authorized'])
        self.assertIsNone(waveform_correspondence(first,rng.normal(0,.1,len(first))))
        tone=.1*np.sin(np.arange(len(first))*2*np.pi*440/8000)
        self.assertIsNone(waveform_correspondence(tone,tone))
        self.assertIsNone(waveform_correspondence(np.zeros(len(first)),np.zeros(len(first))))
        with self.assertRaises(ValueError):waveform_correspondence(first[:100],second[:100])

    def test_disagreeing_anchors_fail_closed(self):
        import numpy as np
        from bridge.audio_alignment import waveform_correspondence
        rng=np.random.default_rng(31)
        a=rng.normal(0,.1,48000)
        b=np.r_[np.roll(a[:24000],400),np.roll(a[24000:],800)]
        self.assertIsNone(waveform_correspondence(a,b))


if __name__ == '__main__':
    unittest.main()
