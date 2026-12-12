"""Focused standard-library checks for observed net vector-growth telemetry."""
import unittest
try:
    from bridge.vector_throughput import observed_vector_rate
except ImportError:
    from vector_throughput import observed_vector_rate


def point(at, count):
    return {"observedAt":at,"vectorCount":count}


class VectorThroughputTests(unittest.TestCase):
    def test_one_hour_full_window(self):
        result=observed_vector_rate([point(10000,2000),point(13600,9000)],13600)
        self.assertEqual(result["ratePerHour"],7000)
        self.assertEqual(result["netVectors"],7000)
        self.assertEqual(result["spanSeconds"],3600)
    def test_partial_but_sustained_window(self):
        self.assertEqual(observed_vector_rate([point(10000,10),point(12400,410)],12400)["ratePerHour"],600)
    def test_empty_and_immature_sample_abstain(self):
        self.assertIsNone(observed_vector_rate([],10000))
        self.assertIsNone(observed_vector_rate([point(10000,5),point(11000,25)],11000))
    def test_stale_latest_sample_abstains(self):
        self.assertIsNone(observed_vector_rate([point(10000,2),point(13000,40)],13400))
    def test_invalid_previous_points_are_skipped(self):
        self.assertEqual(observed_vector_rate(
            [{"observedAt":10000,"vectorCount":None},point(10100,50),point(13100,650)],13100)["ratePerHour"],720)
    def test_negative_cohort_change_abstains(self):
        self.assertIsNone(observed_vector_rate([point(10000,400),point(13600,200)],13600))
    def test_zero_new_vectors_is_measured_zero(self):
        self.assertEqual(observed_vector_rate([point(10000,50),point(13600,50)],13600)["ratePerHour"],0)
    def test_future_and_outside_window_are_excluded(self):
        result=observed_vector_rate([point(6000,10),point(10000,20),point(13600,30),point(13700,999)],13600)
        self.assertEqual(result["netVectors"],10)
    def test_bool_counts_and_nonfinite_times_are_rejected(self):
        self.assertIsNone(observed_vector_rate([point(10000,True),point(13600,100)],13600))
        self.assertIsNone(observed_vector_rate([point(10000,1),point(13600,2)],float('nan')))


if __name__=="__main__":
    unittest.main()
