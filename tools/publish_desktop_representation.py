"""Explicitly publish one existing verified derivative to a configured desktop store.

Never run as part of indexing or startup. The local copy is retained.
"""
import argparse
import json
import os
import re
import tempfile
from pathlib import Path

from bridge.desktop_representations import DesktopStore, MAX_ITEM
from bridge.durable_representations import identity, ENCODER, CEILING, sync_dir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--asset", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--publish", action="store_true", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{64})", args.asset) or not 0 < len(args.revision) <= 200:
        raise SystemExit("Invalid representation identity")
    root = args.root.resolve(strict=True)
    if args.root.absolute() != root or root.stat().st_mode & 0o077:
        raise SystemExit("Private durable root required")
    folder = root / identity(args.asset, args.revision)
    manifest, video = folder / "manifest.json", folder / "video.mp4"
    if any(p.is_symlink() for p in (folder, manifest, video)) or not manifest.is_file() or not video.is_file():
        raise SystemExit("Local representation unavailable")
    meta = json.loads(manifest.read_bytes())
    if (meta["asset"] != args.asset or meta["revision"] != args.revision or meta["encoder"] != ENCODER
            or not 0 < meta["size"] <= MAX_ITEM or video.stat().st_size != meta["size"]):
        raise SystemExit("Invalid local manifest")
    store = DesktopStore.configured()
    if not store:
        raise SystemExit("Desktop storage is not configured")
    marker = folder / "desktop.json"
    expected = {"store_id": store.identity, "digest": meta["digest"], "size": meta["size"]}
    if marker.is_symlink() or (marker.exists() and json.loads(marker.read_bytes()) != expected):
        raise SystemExit("Conflicting desktop location")
    capacity = store.capacity()
    # Count both copies until an independently authorized migration removes one.
    used = sum(p.stat().st_size for d in root.iterdir()
               if re.fullmatch(r"[0-9a-f]{64}", d.name) and d.is_dir() and not d.is_symlink()
               for p in d.iterdir() if p.is_file() and not p.is_symlink())
    status = store._json("/uploads/" + meta["digest"], write=True)
    offset = status.get("offset")
    if type(offset) is not int or not 0 <= offset <= meta["size"]:
        raise SystemExit("Invalid desktop upload status")
    remaining = meta["size"] - offset
    if used + capacity["used_bytes"] + remaining + 4096 > CEILING:
        raise SystemExit("Combined durable ceiling would be exceeded")
    store.publish(video, meta["digest"], meta["size"])
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, prefix=".desktop-", delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(expected, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, marker)
        sync_dir(folder)
    finally:
        tmp.unlink(missing_ok=True)
    print(json.dumps({"published": True, "bytes": meta["size"]}))


if __name__ == "__main__":
    main()
