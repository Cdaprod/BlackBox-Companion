"""Pure admission decisions for immutable contextual project refinements."""
import unittest
try:
    from bridge.project_refinement import refinement_action
except ImportError:
    from project_refinement import refinement_action

def source(asset,records,revision="r1"):
    return dict(asset_id=asset,revision=revision,
        evidence=[dict(record_id=rid,channel="text") for rid in records])

class RefinementDecisions(unittest.TestCase):
    def setUp(self):
        self.original=[source("a",["poster-a"]),source("b",["poster-b"])]
        self.current=self.original+[source("c",["visual-c"])]
    def test_unchanged_current_does_not_republish(self):
        self.assertEqual(refinement_action(self.original,self.current,self.current),"unchanged")
    def test_new_speech_evidence_issues_new_immutable_revision(self):
        enriched=self.current+[source("b",["receipt-1:speech:0"])]
        self.assertEqual(refinement_action(self.original,self.current,enriched),"publish")
    def test_new_record_on_existing_asset_issues_revision(self):
        enriched=[source("a",["poster-a","speech-a"]),*self.current[1:]]
        self.assertEqual(refinement_action(self.original,self.current,enriched),"publish")
    def test_revoked_or_expired_evidence_is_not_kept(self):
        reduced=self.original+[source("d",["authorized-d"])]
        self.assertEqual(refinement_action(self.original,self.current,reduced),"publish")
    def test_revert_to_original_retires_auto_variant(self):
        self.assertEqual(refinement_action(self.original,self.current,self.original),"revert_to_original")
    def test_no_existing_auto_and_no_new_evidence_is_noop(self):
        self.assertEqual(refinement_action(self.original,None,self.original),"unchanged")
    def test_initial_automatic_expansion_is_published(self):
        self.assertEqual(refinement_action(self.original,None,self.current),"publish")
    def test_evidence_order_does_not_generate_duplicate(self):
        reordered=list(reversed(self.current))
        self.assertEqual(refinement_action(self.original,self.current,reordered),"unchanged")
    def test_redundant_current_variant_retires_without_new_evidence(self):
        self.assertEqual(refinement_action(self.original,self.original,self.original),"revert_to_original")

    def test_changed_source_revision_is_not_same_membership(self):
        altered=[source("a",["poster-a"],revision="r2"),*self.current[1:]]
        self.assertEqual(refinement_action(self.original,self.current,altered),"publish")

if __name__=="__main__":
    unittest.main()
