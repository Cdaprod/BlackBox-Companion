import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agents/perception'))
import commission_caption_recovery as release

class CaptionRecoveryReleaseTests(unittest.TestCase):
    def test_source_flags_preserved_without_modifying_old_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);src=root/'agents/perception';src.mkdir(parents=True)
            old=root/'prior.py';old.write_text('ENABLE_SAMPLED_VIDEO = True')
            (src/'service.py').write_text('ENABLE_SAMPLED_VIDEO = False')
            for name in ('mlx_provider.py','caption_provider.py'):(src/name).write_text('pass')
            with patch.object(release,'ROOT',root):
                self.assertIn(b'ENABLE_SAMPLED_VIDEO = True',release.candidate_sources(old)['service.py'])
                self.assertEqual((src/'service.py').read_text(),'ENABLE_SAMPLED_VIDEO = False')
                old.write_text('ENABLE_SAMPLED_VIDEO = False')
                with self.assertRaises(RuntimeError):release.candidate_sources(old)

    def test_retention_requires_all_evidence_and_activations(self):
        old={'vectors':['v'],'captions':['c'],'keeps':['k'],'poster_ids':['p'],'policy':'same','activation':['caption'],'poster_activation':['poster']}
        release.preserve(old,{**old,'vectors':['v','v2']})
        for key in old:
            with self.assertRaises(RuntimeError):release.preserve(old,{**old,key:[]})
