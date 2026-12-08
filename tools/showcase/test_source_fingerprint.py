"""Deterministic tests of incremental showcase invalidation."""
import json
import unittest
from pathlib import Path
from source_fingerprint import dashboard_parts, identity, refresh_plan, snapshot, group_for

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = json.loads((ROOT / "docs/showcase/readme-manifest.json").read_text())


class Fingerprints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = snapshot(ROOT)
        cls.manifest = json.loads(json.dumps(MANIFEST))
        for slot in cls.manifest["slots"]:
            state = identity(slot, cls.base)
            slot.update(status="current", source_fingerprint=state["fingerprint"],
                        source_components=state["components"])

    def changed(self, group):
        target = dict(self.base, **{group: "changed"})
        return {r["id"] for r in refresh_plan(self.manifest, target) if r["action"] == "capture"}

    def test_unchanged_reuses_all(self):
        self.assertTrue(all(r["action"] == "reuse" for r in refresh_plan(self.manifest, self.base)))

    def test_portfolio_isolated(self):
        self.assertEqual(self.changed("portfolio"), {"06-portfolio-desktop", "04c-comparison"})

    def test_library_grid_isolated(self):
        self.assertEqual(self.changed("browser-library"), {"02-library-desktop"})
        self.assertEqual(self.changed("native-library"), {"05-native-agent"})

    def test_shared_changes_propagate(self):
        self.assertEqual(len(self.changed("web-shared")), 12)
        self.assertEqual(len(self.changed("bridge-shared")), 13)

    def test_missing_region_fails_broad(self):
        self.assertEqual(dashboard_parts("unrecognized source"), {"web-shared": "unrecognized source"})

    def test_actual_dashboard_portfolio_edit(self):
        original = (ROOT / "blackbox-portable-dashboard.html").read_text()
        parts = dashboard_parts(original)
        self.assertIn("portfolio", parts, "Review region anchors after dashboard refactor")
        edited = original.replace("function portfolioMediaCard(video){", "function portfolioMediaCard(video){\n // test change", 1)
        self.assertNotEqual(original, edited)
        modified = dashboard_parts(edited)
        self.assertEqual({k for k in parts if parts[k] != modified[k]}, {"portfolio"})

    def test_unknown_backend_is_shared(self):
        self.assertEqual(group_for("bridge/new_module.py"), "bridge-shared")

    def test_new_dependency_invalidates(self):
        slot = dict(self.manifest["slots"][0])
        slot["dependencies"] = slot["dependencies"] + ["new-component"]
        self.assertNotEqual(identity(slot, self.base)["fingerprint"], slot["source_fingerprint"])


if __name__ == "__main__":
    unittest.main()
