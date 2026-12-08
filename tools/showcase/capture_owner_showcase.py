"""Private macOS showcase capture and explicit publication staging.

Never logs in, reads library databases, captures unattended, or pushes to Git.
"""
import argparse
from source_fingerprint import snapshot, identity, refresh_plan
import datetime as dt
import hashlib
import html
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "docs/showcase/readme-manifest.json"
README = ROOT / "README.md"
SHA = re.compile(r"[0-9a-f]{40}")


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], check=True,
                            text=True, capture_output=True)
    return result.stdout.strip()


def load_manifest():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def private_dir(path):
    path = path.expanduser().resolve()
    if path.is_relative_to(ROOT.resolve()):
        raise ValueError("Capture staging must be outside the publication checkout")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_mode & 0o077:
        raise ValueError("Capture directory must be private (chmod 700)")
    return path


def inspect_png(path):
    data = path.read_bytes()
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("Invalid PNG")
    w, h = struct.unpack(">II", data[16:24])
    if min(w, h) < 240 or max(w, h) > 6000 or len(data) > 8 * 1024 * 1024:
        raise ValueError("Invalid screenshot dimensions or file size")
    blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    return {"sha256": hashlib.sha256(data).hexdigest(), "blob": blob,
            "width": w, "height": h}


def record_revision(source, slot):
    head = git(source, "rev-parse", "HEAD")
    committed = identity(slot, snapshot(source, head))
    working = identity(slot, snapshot(source, None))
    return {"revision": head, "scope_clean": committed == working,
            "source_fingerprint": committed["fingerprint"],
            "source_components": committed["components"]}


def receipt_path(stage, slot):
    return stage / (slot["id"] + ".json")


def capture(args, manifest):
    if sys.platform != "darwin":
        raise ValueError("Interactive capture requires the Mac login session")
    stage = private_dir(args.stage)
    source = args.source.expanduser().resolve()
    if stage.is_relative_to(source):
        raise ValueError("Capture staging must also be outside the live checkout")
    plan = refresh_plan(manifest, snapshot(source, "HEAD"))
    selected = {r["id"] for r in plan if r["action"] == "capture" or args.force}
    slots = [s for s in manifest["slots"] if s["id"] in selected and (not args.slot or s["id"] in args.slot)]
    print(f"Capture {len(slots)} slot(s); reuse unchanged screenshots.")
    if not slots:
        return
    for slot in slots:
        name = slot["id"]
        destination = stage / (name + ".png")
        if destination.exists() or receipt_path(stage, slot).exists():
            raise ValueError(f"{name}: already staged; use a new private directory for recapture")
        print(f"\n{name}: {slot['title']}")
        print("Open the real signed-in application, populate the view, and exclude secrets/private scenes.")
        print("Capture just the application using the interactive macOS window/region picker.")
        input("Press Return when ready (Escape cancels selection): ")
        before = record_revision(source, slot)
        result = subprocess.run(["/usr/sbin/screencapture", "-i", "-x", "-t", "png",
                                 str(destination)], check=False)
        if result.returncode or not destination.exists():
            print(f"{name}: capture canceled")
            continue
        os.chmod(destination, 0o600)
        after = record_revision(source, slot)
        info = inspect_png(destination)
        receipt = {"id": name, "captured": dt.date.today().isoformat(),
                   "source": slot["source_kind"], **after, **info,
                   "stable_during_capture": before == after,
                   "operator_attestation_required": True}
        receipt_path(stage, slot).write_text(json.dumps(receipt, indent=2) + "\n")
        os.chmod(receipt_path(stage, slot), 0o600)
        print("Private capture saved. No upload; inspect locally before promotion.")
        if not after["scope_clean"] or before != after:
            print("WARNING: source scope is dirty/changed; this capture cannot be promoted as current.")
    gallery(stage, manifest)


def gallery(stage, manifest):
    cards = []
    for slot in manifest["slots"]:
        title = html.escape(slot["title"])
        name = slot["id"] + ".png"
        image = stage / name
        if image.exists():
            receipt = json.loads(receipt_path(stage, slot).read_text())
            state = "candidate" if receipt["scope_clean"] and receipt["stable_during_capture"] else "dirty/changed source — recapture required"
            body = f'<p>{state}</p><img src="{name}" alt="{title}">'
        else:
            body = "<p>Not captured.</p>"
        cards.append(f"<section><h2>{title}</h2>{body}</section>")
    out = stage / "review.html"
    out.write_text('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
                   'content="width=device-width,initial-scale=1"><title>Private showcase review</title>'
                   '<style>body{font:16px system-ui;max-width:1100px;margin:auto;padding:24px;'
                   'background:#0b1220;color:#eee}img{max-width:100%;height:auto}section{margin:30px 0}</style>'
                   '<h1>Private owner review — do not publish this directory</h1>'
                   + "".join(cards) + "</html>", encoding="utf-8")
    os.chmod(out, 0o600)
    print(f"Review locally: {out}")


def replace_slot(readme, slot, caption):
    name = slot["id"]
    start, end = f"<!-- showcase:{name}:start -->", f"<!-- showcase:{name}:end -->"
    if readme.count(start) != 1 or readme.count(end) != 1:
        raise ValueError(f"{name}: missing or duplicate README slot")
    if readme.index(start) >= readme.index(end):
        raise ValueError(f"{name}: invalid README slot order")
    if "\n" in caption or "\r" in caption or any(c in caption for c in "<>[]"):
        raise ValueError("Caption must be single-line plain text, without markup")
    body = f"{start}\n![{slot['title']} — actual owner media]({slot['path']})\n\n"
    body += f"*Owner capture · {slot['captured']}. {caption}*\n{end}"
    return readme[:readme.index(start)] + body + readme[readme.index(end)+len(end):]


def plan_promotion(stage, manifest, readme, selected, captions):
    planned = []
    for slot in manifest["slots"]:
        if slot["id"] not in selected:
            continue
        name = slot["id"]
        image = stage / (name + ".png")
        receipt = json.loads(receipt_path(stage, slot).read_text())
        if receipt.get("id") != name or receipt.get("source") != slot["source_kind"]:
            raise ValueError(f"{name}: invalid receipt")
        info = inspect_png(image)
        if any(receipt.get(k) != v for k, v in info.items()):
            raise ValueError(f"{name}: image changed after capture; recapture required")
        if receipt.get("scope_clean") is not True or receipt.get("stable_during_capture") is not True:
            raise ValueError(f"{name}: dirty or changed source; recapture required")
        revision = receipt.get("revision", "")
        if not SHA.fullmatch(revision):
            raise ValueError(f"{name}: invalid capture revision")
        date = dt.date.fromisoformat(receipt["captured"])
        if date > dt.date.today():
            raise ValueError(f"{name}: future capture date")
        git(ROOT, "merge-base", "--is-ancestor", revision, "HEAD")
        baseline = identity(slot, snapshot(ROOT, revision))
        current = identity(slot, snapshot(ROOT, "HEAD"))
        working = identity(slot, snapshot(ROOT, None))
        if receipt.get("source_fingerprint") != baseline["fingerprint"] or receipt.get("source_components") != baseline["components"]:
            raise ValueError(f"{name}: capture receipt fingerprint does not match revision")
        if baseline != current:
            raise ValueError(f"{name}: publication branch has relevant source drift")
        if current != working:
            raise ValueError(f"{name}: publication checkout has dirty relevant source")
        caption = captions.get(name, "").strip()
        if not caption:
            raise ValueError(f"{name}: an accurate reviewed caption is required")
        updated = dict(slot, path=f"docs/showcase/readme/{name}.png", status="current",
                       source=receipt["source"], captured=receipt["captured"],
                       capture_revision=revision, approved=True, blob=info["blob"],
                       source_fingerprint=baseline["fingerprint"], source_components=baseline["components"])
        readme = replace_slot(readme, updated, caption)
        planned.append((slot, updated, image))
    return readme, planned


def promote(args, manifest):
    stage = private_dir(args.stage)
    if git(ROOT, "branch", "--show-current") in ("", "main", "master"):
        raise ValueError("Promotion requires a dedicated review branch, not main or detached HEAD")
    if git(ROOT, "status", "--porcelain", "--", "README.md", "docs/showcase"):
        raise ValueError("Publication README/showcase must be clean before promotion")
    captions = json.loads(args.captions.read_text(encoding="utf-8"))
    selected = set(args.slot)
    readme, planned = plan_promotion(stage, manifest, README.read_text(encoding="utf-8"), selected, captions)
    # Validate everything before touching the publication checkout.
    print("Approved public slots:", ", ".join(s["id"] for s, _, _ in planned))
    if not args.approve_public or not args.attest_running_revision:
        raise ValueError("Both explicit public approval and running-revision attestation are required")
    for slot, updated, image in planned:
        target = ROOT / updated["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(image, target)
        slot.update(updated)
    if all(s["status"] == "current" for s in manifest["slots"]):
        readme = readme.replace("The showcase is being refreshed against the latest application. The published screenshots below are **dated, genuine owner-library captures**, not current-build demonstrations. New captures will be embedded only after real-media visual verification.",
                                "The screenshots below are actual owner-library and portfolio captures; each is dated and revision-bound.")
    README.write_text(readme, encoding="utf-8")
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    subprocess.run([sys.executable, str(ROOT / "tools/showcase/check_readme.py")], check=True)
    print("Staged in working tree only. Inspect git diff and commit to the draft branch yourself.")


def main():
    manifest = load_manifest()
    choices = [s["id"] for s in manifest["slots"]]
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    cap = sub.add_parser("capture")
    cap.add_argument("--source", type=Path, required=True)
    cap.add_argument("--stage", type=Path, required=True)
    cap.add_argument("--slot", action="append", choices=choices)
    cap.add_argument("--force", action="store_true", help="Recapture unchanged slots for a data-only refresh")
    rev = sub.add_parser("review")
    rev.add_argument("--stage", type=Path, required=True)
    pro = sub.add_parser("promote")
    pro.add_argument("--stage", type=Path, required=True)
    pro.add_argument("--slot", action="append", choices=choices, required=True)
    pro.add_argument("--captions", type=Path, required=True)
    pro.add_argument("--approve-public", action="store_true")
    pro.add_argument("--attest-running-revision", action="store_true")
    args = p.parse_args()
    try:
        if args.action == "capture":
            capture(args, manifest)
        elif args.action == "review":
            gallery(private_dir(args.stage), manifest)
        else:
            promote(args, manifest)
    except (ValueError, OSError, subprocess.CalledProcessError, KeyError) as exc:
        p.exit(1, f"Showcase stopped: {exc}\n")


if __name__ == "__main__":
    main()
