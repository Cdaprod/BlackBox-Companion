"""Content-addressed per-interface screenshot refresh planning."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOTS = ("blackbox-portable-dashboard.html", "bridge", "agents/apple", "agents/perception")
VERSION = 1
# Reviewed top-level renderer boundaries; residual text and CSS remain shared.
REGIONS = (
    ("composition", r"^\.composition-review\{", r"^/\* V03: mobile-first", False),
    ("metadata", r"^// BEGIN native metadata inspector$", r"^// END native metadata inspector$", True),
    ("preview", r"^// BEGIN shared preview lifecycle$", r"^// END shared preview lifecycle$", True),
    ("media-shared", r"^// BEGIN immersive media surface:", r"^// END immersive media surface$", True),
    ("source-cards", r"^function mediaAssetCard\(", r"^function semanticMatchCard\(", False),
    ("semantic", r"^function semanticMatchCard\(", r"^function editRecipeEditor\(", False),
    ("narrative", r"^async function loadNarratives\(", r"^async function loadRelatedMedia\(", False),
    ("relationship", r"^async function loadRelatedMedia\(", r"^// BEGIN composition sample time mapping$", False),
    ("composition", r"^// BEGIN composition sample time mapping$", r"^function makeStoryTimeline\(", False),
    ("interval", r"^function makeStoryTimeline\(", r"^function updateIndexCoverage\(", False),
    ("portfolio", r"^function portfolioMediaCard\(", r"^let companionAuthorized=", False),
)
MODULES = {
    "browser-library": ("bridge/library_grid.js",),
    "native-library": ("agents/apple/Sources/AppleMediaAgent/PhotoLibraryGrid.swift",),
    "preview": ("bridge/browser_previews.py", "bridge/photo_thumbnails.py", "bridge/preview_cache.py",
                "agents/apple/Sources/AppleMediaAgent/BrowserPreviewWorker.swift",
                "agents/apple/Sources/AppleMediaAgent/PhotoThumbnailProvider.swift"),
    "portfolio": ("bridge/inventory.py", "bridge/portal.py", "bridge/capture_inventory.py"),
    "metadata": ("bridge/native_metadata.py", "bridge/metadata_audit.py", "bridge/metadata_authorizations.py",
                 "bridge/metadata_comparison.py", "bridge/metadata_observations.py", "bridge/metadata_plan_binding.py",
                 "bridge/metadata_proposals.py", "agents/apple/Sources/AppleMediaCore/MetadataContract.swift",
                 "agents/apple/Sources/AppleMediaCore/MetadataMutationContract.swift",
                 "agents/apple/Sources/AppleMediaCore/PhotoMetadataReader.swift",
                 "agents/apple/Sources/AppleMediaCore/PhotoMetadataMutationProvider.swift"),
    "composition": ("bridge/playback_plan.py", "bridge/playback_sessions.py", "bridge/render_plan.py",
                    "bridge/render_request.py", "bridge/render_admission.py", "bridge/render_executor.py",
                    "bridge/deliverable_contract.py", "bridge/derivative_lineage.py",
                    "agents/apple/Sources/AppleMediaCore/CompositionPlayback.swift",
                    "agents/apple/Sources/AppleMediaCore/PlaybackContract.swift"),
    "stock": ("bridge/blackbox_destination.py", "bridge/quality.py", "bridge/media_preflight.py"),
    "discovery": ("bridge/discovery_plans.py",),
    "intelligence": ("bridge/retrieval.py", "bridge/semantic_tags.py", "bridge/media_intelligence.py",
                     "bridge/perception.py", "bridge/progressive.py", "bridge/temporal_depth.py",
                     "bridge/frame_caption_admission.py", "bridge/prepared_caption_worker.py",
                     "bridge/transcription.py", "bridge/local_metadata.py"),
    "native-ui": ("agents/apple/Sources/AppleMediaAgent/ProbeApp.swift",),
}


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout


def digest(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def dashboard_parts(text):
    spans = []
    for name, start, end, inclusive in REGIONS:
        a = list(re.finditer(start, text, re.M))
        b = list(re.finditer(end, text, re.M))
        if len(a) != 1 or len(b) != 1 or a[0].start() >= b[0].start():
            return {"web-shared": text}
        spans.append((a[0].start(), b[0].end() if inclusive else b[0].start(), name))
    spans.sort()
    parts, shared, cursor = {}, [], 0
    for start, stop, name in spans:
        if start < cursor:
            return {"web-shared": text}
        shared.extend((text[cursor:start], "\n[showcase region:" + name + "]\n"))
        parts[name] = parts.get(name, "") + text[start:stop]
        cursor = stop
    shared.append(text[cursor:])
    parts["web-shared"] = "".join(shared)
    return parts


def group_for(path):
    for group, files in MODULES.items():
        if path in files:
            return group
    if path.startswith("agents/apple/"):
        return "native-shared"
    if path.startswith("agents/perception/"):
        return "intelligence"
    if path.startswith("bridge/policies/"):
        return "stock"
    return "bridge-shared"


def snapshot(root, revision="HEAD"):
    root = Path(root)
    if revision is None:
        names = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *SOURCE_ROOTS)
    else:
        names = git(root, "ls-tree", "-r", "--name-only", "-z", revision, "--", *SOURCE_ROOTS)
    records = {}
    for raw in sorted(set(names.split(b"\0")) - {b""}):
        path = raw.decode("utf-8")
        if revision is None:
            f = root / path
            if not f.exists():
                continue
            if f.is_symlink() or not f.is_file():
                raise ValueError("Unsupported source entry: " + path)
            content = f.read_bytes()
        else:
            content = git(root, "show", revision + ":" + path)
        if path == SOURCE_ROOTS[0]:
            for group, value in dashboard_parts(content.decode("utf-8")).items():
                records.setdefault(group, {})[path] = digest(value.encode())
        else:
            records.setdefault(group_for(path), {})[path] = digest(content)
    return {group: digest(canonical(files)) for group, files in records.items()}


def identity(slot, source):
    components = {g: source.get(g, digest(canonical({}))) for g in sorted(set(slot["dependencies"]))}
    return {"components": components,
            "fingerprint": digest(canonical({"version": VERSION, "components": components}))}


def refresh_plan(manifest, target):
    rows = []
    for slot in manifest["slots"]:
        current = identity(slot, target)
        previous = slot.get("source_fingerprint")
        if slot["status"] != "current":
            action, reasons = "capture", [slot["status"]]
        elif previous != current["fingerprint"]:
            before, after = slot.get("source_components", {}), current["components"]
            action = "capture"
            reasons = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k)) or ["fingerprint version"]
        else:
            action, reasons = "reuse", []
        rows.append({"id": slot["id"], "title": slot["title"], "action": action,
                     "reasons": reasons, **current})
    return rows


def main():
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, default=ROOT)
    p.add_argument("--revision", default="HEAD")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    manifest = json.loads((ROOT / "docs/showcase/readme-manifest.json").read_text())
    head = git(args.source, "rev-parse", args.revision).decode().strip()
    rows = refresh_plan(manifest, snapshot(args.source, head))
    result = {"revision": head, "capture": [r["id"] for r in rows if r["action"] == "capture"],
              "reuse": [r["id"] for r in rows if r["action"] == "reuse"], "slots": rows}
    payload = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload)
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
