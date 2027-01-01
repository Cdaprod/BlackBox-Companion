"""Offline tests of the recovery builder's trust boundaries."""
import importlib.util
import io
import tarfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "offline_bridge_overlay", Path(__file__).resolve().parents[1]
    / "agents/perception/build_bridge_offline_overlay.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class OverlayTests(unittest.TestCase):
    def test_contract(self):
        prefix = b"ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY --chown=10001:10001 "
        self.assertEqual(module.overlay_files(prefix + b"a.py b.js /app/\n"), ["a.py", "b.js"])
        for bad in (b"../a.py", b"a.py a.py", b".env", b"sub/a.py", b"a.py *"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                module.overlay_files(prefix + bad + b" /app/\n")
        with self.assertRaises(ValueError):
            module.overlay_files(prefix + b"a.py /app/\nRUN echo no\n")

    def test_current_overlay_includes_both_source_groups_and_policy(self):
        dockerfile = (Path(__file__).resolve().parents[1] / "bridge/Dockerfile.runtime-overlay").read_bytes()
        files = module.overlay_files(dockerfile)
        for expected in ("progressive.py", "recovery_graph.py", "destination_delivery.py",
                         "desktop_representations.py", "policies/creator-profiles-v1.json",
                         "contracts/qoe-v1.json"):
            self.assertIn(expected, files)
        self.assertEqual(len(files), len(set(files)))
        revision = module.command(["git", "rev-parse", "HEAD"]).decode().strip()
        self.assertEqual(files, module.selected_files(revision, "full"))

    def test_secondary_copy_rejects_duplicates_and_extra_instructions(self):
        prefix = b"ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY --chown=10001:10001 a.py /app/\n"
        second = b"COPY --chown=10001:10001 a.py /app/\n"
        policy = b"COPY --chown=10001:10001 policies/creator-profiles-v1.json /app/policies/\n"
        with self.assertRaises(ValueError):
            module.overlay_files(prefix + second + policy)
        with self.assertRaises(ValueError):
            module.overlay_files(prefix + b'RUN echo unsafe\n' + policy)
        with self.assertRaises(ValueError):
            module.overlay_files(prefix + second)

    def test_footage_profile_and_html_allowlist(self):
        prefix = b"ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY --chown=10001:10001 "
        self.assertEqual(module.overlay_files(prefix + b"footage_browser.html /app/"),
                         ["footage_browser.html"])
        with self.assertRaises(ValueError):
            module.overlay_files(prefix + b"other.html /app/")
        self.assertEqual(module.selected_files("unused", "footage-mcp"),
                         ["browser_previews.py", "companion.py", "mcp_footage.py", "footage_browser.html"])
        self.assertEqual(module.selected_files("unused", "owner-mcp"), ["retrieval.py", "companion.py", "mcp_footage.py"])
        with self.assertRaises(ValueError):
            module.selected_files("unused", "unknown")
        with self.assertRaises(ValueError):
            module.verify_footage_base("unused", "short")
        with self.assertRaises(ValueError):
            module.verify_owner_base("unused", "short")

    def test_docker_commit_may_omit_default_arm64_variant(self):
        import copy
        base = {"Os": "linux", "Architecture": "arm64", "Variant": "v8",
                "RootFS": {"Layers": ["base"]}, "Config": {}}
        candidate = copy.deepcopy(base)
        candidate["RootFS"]["Layers"].append("overlay")
        del candidate["Variant"]
        module.verify_config(base, candidate)
        for variant in ("v7", "v9"):
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                module.verify_config(base, dict(candidate, Variant=variant))
        with self.assertRaises(ValueError):
            module.verify_config(dict(base, Architecture="arm"), dict(candidate, Architecture="arm"))

    def test_tar(self):
        with tarfile.open(fileobj=io.BytesIO(module.archive({"a.py": b"hello"}))) as tar:
            m = tar.getmembers()[0]
            self.assertEqual((m.name, m.uid, m.gid, m.mode), ("a.py", 10001, 10001, 0o644))
            self.assertEqual(tar.extractfile(m).read(), b"hello")

    def test_image_identity(self):
        base = {"Os": "linux", "Architecture": "arm64", "RootFS": {"Layers": ["x"]},
                "Config": {"Env": ["X=1"], "ArgsEscaped": False}}
        candidate = {"Os": "linux", "Architecture": "arm64", "RootFS": {"Layers": ["x", "y"]},
                     "Config": {"Env": ["X=1"]}}
        module.verify_config(base, candidate)
        for key, value in (("Architecture", "amd64"), ("RootFS", {"Layers": ["z", "y"]}),
                           ("Config", {"Env": ["X=2"]})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                module.verify_config(base, dict(candidate, **{key: value}))


    def test_linux_commit_omits_legacy_args_escaped_only_with_exact_argv(self):
        import copy
        base = {"Os": "linux", "Architecture": "arm64", "RootFS": {"Layers": ["x"]},
                "Config": {"Env": ["X=1"], "ArgsEscaped": True,
                           "Entrypoint": ["/usr/bin/tini", "--"],
                           "Cmd": ["supervisord", "-c", "/app/supervisord.conf"]}}
        candidate = copy.deepcopy(base)
        candidate["RootFS"]["Layers"].append("y")
        del candidate["Config"]["ArgsEscaped"]
        module.verify_config(base, candidate)
        for key, value in (("Entrypoint", ["/bin/sh"]), ("Cmd", ["other"]),
                           ("Env", ["X=2"])):
            bad = copy.deepcopy(candidate)
            bad["Config"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                module.verify_config(base, bad)
        with self.assertRaises(ValueError):
            module.verify_config(dict(base, Os="windows"), dict(candidate, Os="windows"))


if __name__ == "__main__":
    unittest.main()
