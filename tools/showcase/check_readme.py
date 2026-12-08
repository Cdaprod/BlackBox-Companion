"""Validate the public, owner-approved README showcase; never connect to runtime."""
import argparse
from source_fingerprint import snapshot, identity, refresh_plan
import datetime
import html
import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "docs/showcase/readme-manifest.json"
README = ROOT / "README.md"
IMAGE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
SHA = re.compile(r"[0-9a-f]{40}")
ORDER = (
    "01-discoveries-desktop",
    "02-library-desktop",
    "02a-source-cards",
    "03-interval-mobile",
    "04-semantic-search",
    "04a-related-recordings",
    "04b-narrative",
    "04c-comparison",
    "04d-metadata-inspector",
    "05-native-agent",
    "06-portfolio-desktop",
    "07-composition",
    "08-stock-preparation",
)


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, text=True,
                          capture_output=True, check=False)


def validate(manifest, readme):
    errors, incomplete = [], []
    slots = manifest["slots"]
    if manifest.get("schema") != 2 or tuple(s["id"] for s in slots) != ORDER:
        errors.append("Unexpected schema or showcase order")
    paths = [s["path"] for s in slots if s.get("path")]
    markers = re.findall(r"<!-- showcase:([^:]+):start -->", readme)
    ends = re.findall(r"<!-- showcase:([^:]+):end -->", readme)
    if tuple(markers) != ORDER or tuple(ends) != ORDER:
        errors.append("README showcase slot markers must match manifest order")
    for slot in slots:
        start = f"<!-- showcase:{slot['id']}:start -->"
        end = f"<!-- showcase:{slot['id']}:end -->"
        if readme.count(start) == readme.count(end) == 1:
            section = readme.split(start, 1)[1].split(end, 1)[0]
            expected_images = [slot["path"]] if slot.get("path") else []
            if IMAGE.findall(section) != expected_images:
                errors.append(f"{slot['id']}: image must be in its own slot")
    if IMAGE.findall(readme) != paths or len(paths) != len(set(paths)):
        errors.append("README images must match the manifest exactly, in order")
    for link in LINK.findall(readme):
        if link.startswith(("https://", "http://", "#", "mailto:")):
            continue
        target = ROOT / link.split("#", 1)[0]
        if not target.resolve().is_relative_to(ROOT) or not target.exists():
            errors.append(f"Broken or escaping README link: {link}")
    target = snapshot(ROOT, "HEAD")
    revision_cache = {"HEAD": target}
    for slot in slots:
        sid, status, path = slot["id"], slot["status"], slot.get("path")
        if status == "pending":
            if path:
                errors.append(f"{sid}: pending slot cannot embed an image")
            incomplete.append(f"{sid}: awaiting owner capture")
            continue
        if status not in ("historical", "current"):
            errors.append(f"{sid}: unknown status")
            continue
        expected = f"docs/showcase/readme/{sid}.png"
        if path != expected or slot.get("source") != ("owner-portfolio" if sid == "06-portfolio-desktop" else "owner-library"):
            errors.append(f"{sid}: invalid path or non-owner source")
            continue
        try:
            captured = datetime.date.fromisoformat(slot["captured"])
            if captured > datetime.date.today():
                raise ValueError("future date")
            raw = (ROOT / path).read_bytes()
            if len(raw) < 33 or raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR":
                raise ValueError("not a PNG")
            w, h = struct.unpack(">II", raw[16:24])
            if min(w, h) < 240 or max(w, h) > 6000 or len(raw) > 8 * 1024 * 1024:
                raise ValueError("invalid dimensions or oversized image")
            actual = git("hash-object", "--", path)
            if actual.returncode or actual.stdout.strip() != slot.get("blob"):
                raise ValueError("image blob does not match manifest")
        except (OSError, ValueError, KeyError) as exc:
            errors.append(f"{sid}: {exc}")
            continue
        if status == "historical":
            incomplete.append(f"{sid}: dated historical capture ({captured})")
            continue
        revision = slot.get("capture_revision", "")
        if slot.get("approved") is not True or not SHA.fullmatch(revision):
            errors.append(f"{sid}: current capture requires explicit owner approval and commit")
            continue
        if git("merge-base", "--is-ancestor", revision, "HEAD").returncode:
            errors.append(f"{sid}: capture revision must be a reachable ancestor")
            continue
        if not slot.get("source_fingerprint") or not isinstance(slot.get("source_components"), dict):
            incomplete.append(f"{sid}: capture predates incremental fingerprints")
            continue
        if revision not in revision_cache:
            revision_cache[revision] = snapshot(ROOT, revision)
        recorded = identity(slot, revision_cache[revision])
        if recorded["fingerprint"] != slot["source_fingerprint"] or recorded["components"] != slot["source_components"]:
            # A changed dependency contract also requires a fresh capture.
            incomplete.append(f"{sid}: capture fingerprint no longer matches revision or dependency contract")
            continue
        current = identity(slot, target)
        if current["fingerprint"] != recorded["fingerprint"]:
            groups = [g for g, v in current["components"].items() if recorded["components"].get(g) != v]
            incomplete.append(f"{sid}: source changed since capture ({', '.join(groups)})")
    return errors, incomplete


def preview(slots, output, plan):
    actions = {row["id"]: row for row in plan}
    output.mkdir(parents=True, exist_ok=True)
    images = output / "images"
    images.mkdir(exist_ok=True)
    cards = []
    for slot in slots:
        title = html.escape(slot["title"])
        state = html.escape(slot["status"] + " · " + slot.get("captured", "awaiting capture") + " · " + actions[slot["id"]]["action"])
        if slot.get("path"):
            name = Path(slot["path"]).name
            shutil.copyfile(ROOT / slot["path"], images / name)
            body = f'<img src="images/{html.escape(name)}" alt="{title}">'
        else:
            body = "<p>Awaiting approved real-media capture; no substitute image.</p>"
        cards.append(f'<section><h2>{title}</h2><p>{state}</p>{body}</section>')
    (output / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width,initial-scale=1"><title>Companion showcase review</title>'
        '<style>body{font:16px system-ui;background:#0b1220;color:#e8edf5;margin:24px auto;'
        'max-width:1100px;padding:0 16px}section{border-top:1px solid #334155;padding:20px 0}'
        'img{display:block;max-width:100%;height:auto;border-radius:8px}p{color:#a5b4c8}'
        'h2{font-size:20px}</style><h1>BlackBox Companion · showcase review</h1>'
        '<p>Published owner captures and outstanding slots; not a live application.</p>'
        + "".join(cards) + "</html>", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    errors, incomplete = validate(manifest, README.read_text(encoding="utf-8"))
    for error in errors:
        print("ERROR:", error)
    for item in incomplete:
        print("INCOMPLETE:", item)
    if not errors and args.output:
        plan = refresh_plan(manifest, snapshot(ROOT, "HEAD"))
        preview(manifest["slots"], args.output, plan)
        (args.output / "refresh-plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    print(f"{len(errors)} integrity errors; {len(incomplete)} incomplete current captures")
    return 1 if errors or (args.strict and incomplete) else 0


if __name__ == "__main__":
    raise SystemExit(main())
