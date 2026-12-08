"""Offline regression tests for capture receipts and README promotion."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("capture", Path(__file__).with_name("capture_owner_showcase.py"))
capture = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(capture)


class ShowcaseTests(unittest.TestCase):
    def test_existing_png_and_blob(self):
        m = capture.load_manifest()
        for s in m["slots"]:
            if s.get("path"):
                self.assertEqual(capture.inspect_png(capture.ROOT / s["path"])["blob"], s["blob"])

    def test_markers_and_caption(self):
        s = dict(capture.load_manifest()["slots"][0], path="docs/showcase/readme/01-discoveries-desktop.png", captured="2026-12-08")
        readme = capture.README.read_text()
        result = capture.replace_slot(readme, s, "Real populated discovery cards.")
        self.assertIn(s["path"], result)
        self.assertIn("2026-12-08", result)
        self.assertNotEqual(readme, result)
        with self.assertRaises(ValueError):
            capture.replace_slot(readme, s, "bad\ncaption")

    def test_reject_modified_capture_and_dirty_source(self):
        manifest = capture.load_manifest()
        slot = next(s for s in manifest["slots"] if s["id"] == "03-interval-mobile")
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory)
            image = stage / (slot["id"] + ".png")
            image.write_bytes((capture.ROOT / slot["path"]).read_bytes())
            receipt = dict(capture.inspect_png(image), id=slot["id"], source=slot["source_kind"],
                           revision="a"*40, scope_clean=False, stable_during_capture=True,
                           captured="2026-12-08")
            path = capture.receipt_path(stage, slot)
            path.write_text(json.dumps(receipt))
            args = (stage, manifest, capture.README.read_text(), {slot["id"]}, {slot["id"]:"Actual footage"})
            with self.assertRaisesRegex(ValueError, "dirty"):
                capture.plan_promotion(*args)
            receipt["scope_clean"] = True
            receipt["sha256"] = "incorrect"
            path.write_text(json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "changed"):
                capture.plan_promotion(*args)

    def test_private_directory_cannot_be_public_checkout(self):
        with self.assertRaises(ValueError):
            capture.private_dir(capture.ROOT / "docs/showcase")


if __name__ == "__main__":
    unittest.main()
