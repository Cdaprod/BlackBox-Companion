"""Read-only audit of local replicas. This command never removes media."""
import argparse
import hashlib
import http.client
import json
import os
import re
import stat
import time
from collections import Counter
from pathlib import Path

from fastapi import HTTPException
from bridge.desktop_representations import DesktopStore, MAX_ITEM
from bridge.durable_representations import identity, ENCODER
from tools.publish_desktop_representation import private_directory, current_authorized

SHA = re.compile(r"^[0-9a-f]{64}$")
CHUNK = 1024 * 1024
MIN_AGE = 86400


def digest_stream(stream):
    h = hashlib.sha256()
    count = 0
    while block := stream.read(CHUNK):
        count += len(block)
        h.update(block)
    return count, h.hexdigest()


def audit(root, store, authorize, *, offset=0, limit=64, max_bytes=MAX_ITEM, now=None):
    """Verify bounded replicas; actual eviction also requires a separate quiescence grant."""
    if offset < 0 or not 1 <= limit <= 256 or not 1 <= max_bytes <= 4*MAX_ITEM:
        raise ValueError("Invalid audit bounds")
    root = private_directory(Path(root))
    now = time.time() if now is None else now
    folders = sorted(p for p in root.iterdir() if SHA.fullmatch(p.name)
                     and p.is_dir() and not p.is_symlink())
    page = folders[offset:offset+limit]
    states, candidates, budget_used = Counter(), 0, 0
    for folder in page:
        try:
            manifest, marker, video = (folder / n for n in ("manifest.json", "desktop.json", "video.mp4"))
            if any(p.is_symlink() for p in (manifest, marker, video)):
                raise ValueError("unsafe_path")
            if not manifest.is_file() or not marker.is_file() or not video.is_file():
                states["no_local_and_remote_pair"] += 1
                continue
            m, loc = json.loads(manifest.read_bytes()), json.loads(marker.read_bytes())
            size, digest, asset, rev = m["size"], m["digest"], m["asset"], m["revision"]
            if (m["encoder"] != ENCODER or identity(asset, rev) != folder.name
                    or type(size) is not int or not 0 < size <= MAX_ITEM
                    or not SHA.fullmatch(digest)
                    or loc != {"store_id": store.identity, "digest": digest, "size": size}):
                raise ValueError("invalid_manifest")
            before = video.stat()
            if not stat.S_ISREG(before.st_mode) or before.st_size != size:
                raise ValueError("invalid_local")
            if now-before.st_mtime < MIN_AGE:
                states["retention_grace"] += 1
                continue
            if not authorize(asset, rev):
                states["authorization_denied"] += 1
                continue
            if budget_used + size > max_bytes:
                states["verification_budget"] += 1
                continue
            with video.open("rb") as f:
                if digest_stream(f) != (size, digest):
                    raise ValueError("local_integrity")
            # Charge attempted verification, including interrupted reads.
            budget_used += size
            with store.open_range(digest, size, 0, size) as response:
                if digest_stream(response) != (size, digest):
                    raise ValueError("remote_integrity")
            after = video.stat()
            if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                    after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError("local_changed")
            if not authorize(asset, rev):
                states["authorization_denied"] += 1
                continue
            states["verified_requires_quiescence"] += 1
            candidates += size
        except (OSError, ValueError, KeyError, TypeError, HTTPException, http.client.HTTPException):
            states["verification_failed"] += 1
    return {"mode": "dry_run", "examined": len(page), "states": dict(states),
            "verified_redundant_bytes": candidates, "verification_reserved_bytes": budget_used,
            "next_offset": offset+len(page) if offset+len(page) < len(folders) else None,
            "deletion_allowed": False, "requires": ["separate_deletion_authorization",
                "active_playback_quiescence", "fresh_remote_and_catalog_revalidation"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--credentials-dir", type=Path, required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--ca-sha256", required=True)
    parser.add_argument("--catalog-container", default="blackbox-companion-blackbox-bridge-1")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=64)
    parser.add_argument("--max-bytes", type=int, default=MAX_ITEM)
    args = parser.parse_args()
    directory = private_directory(args.credentials_dir)
    for p in (directory / "credentials.json", directory / "ca.pem"):
        s = p.lstat()
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
            raise ValueError("Private credential files required")
    cfg = json.loads((directory / "credentials.json").read_bytes())
    store = DesktopStore(args.origin, cfg["store_id"], cfg["read_token"],
                         ca_file=directory / "ca.pem", ca_sha256=args.ca_sha256)
    result = audit(args.root, store, lambda a, r: current_authorized(args.catalog_container, a, r),
                   offset=args.offset, limit=args.limit, max_bytes=args.max_bytes)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
