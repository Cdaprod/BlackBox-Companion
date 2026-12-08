"""Offline validation of local capture boundaries; no browser or owner data."""
import unittest
from capture_browser_showcase import local_cdp, origin, recipe_entry


class BrowserRecipeTests(unittest.TestCase):
    def test_cdp_loopback_only(self):
        self.assertEqual(local_cdp("http://127.0.0.1:9222"), "http://127.0.0.1:9222")
        for url in ("http://example.com:9222", "http://localhost", "https://localhost:9222",
                    "http://user@localhost:9222", "http://localhost:9222/path"):
            with self.assertRaises(ValueError):
                local_cdp(url)

    def test_same_origin_and_loaded_images(self):
        slot = {"id": "03-interval-mobile"}
        recipe = {"origin": "https://companion.test:8443", "slots": {slot["id"]: {
            "tab_url": "https://companion.test:8443/#assets",
            "selector": ".immersive-inspector", "ready_selector": "img", "min_images": 1}}}
        self.assertEqual(recipe_entry(recipe, slot)["min_images"], 1)
        entry = recipe["slots"][slot["id"]]
        entry["min_images"] = 0
        with self.assertRaises(ValueError):
            recipe_entry(recipe, slot)
        entry.update(min_images=1, tab_url="https://other.test:8443/")
        with self.assertRaises(ValueError):
            recipe_entry(recipe, slot)


if __name__ == "__main__":
    unittest.main()
