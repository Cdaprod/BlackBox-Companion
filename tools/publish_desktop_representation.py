"""Publish verified local derivatives to the explicitly configured private origin.

The sweep uses the existing per-object publication and atomic location marker.
It never opens PhotoKit, deletes media or changes retrieval policy.
"""
import argparse
import fcntl
import json
import os
import re
import stat
import sqlite3
import subprocess
import tempfile
import time
from fastapi import HTTPException
from pathlib import Path

from bridge.desktop_representations import DesktopStore, MAX_ITEM
from bridge.durable_representations import identity, ENCODER, CEILING, sync_dir

CATALOG_CHECK = '''
import json,os,sqlite3,sys
asset,revision=json.load(sys.stdin)
db=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True)
row=db.execute("""SELECT 1 FROM media_assets a
 LEFT JOIN asset_scopes s ON s.asset_id=a.id
 WHERE a.id=? AND a.revision=? AND a.source='apple_photos'
 AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
 AND EXISTS(SELECT 1 FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
 WHERE n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
 AND json_extract(n.payload,'$.media_type')='video')""",(asset,revision)).fetchone()
print('allowed' if row else 'denied')
'''

def private_directory(path):
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Private directory required")
    st = path.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("Private directory permissions required")
    return path


def current_authorized(container, asset, revision):
    # Match the authenticated personal playback policy, including unclassified
    # assets. An explicit private scope is denied. Fail closed on service errors.
    p = subprocess.run(["docker", "exec", "-i", container, "python", "-c", CATALOG_CHECK],
                       input=json.dumps([asset, revision]), text=True, capture_output=True, timeout=15)
    if p.returncode:
        raise RuntimeError("Catalog authorization unavailable")
    return p.stdout.strip() == "allowed"


def publish_one(root, asset, revision, store, authorize=None):
    if not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{64})", asset) or not 0 < len(revision) <= 200:
        raise ValueError("Invalid representation identity")
    root = private_directory(root)
    if root.absolute() != root.resolve(strict=True):
        raise ValueError("Private durable root required")
    folder = root / identity(asset, revision)
    manifest, video = folder / "manifest.json", folder / "video.mp4"
    if any(p.is_symlink() for p in (folder, manifest, video)) or not manifest.is_file() or not video.is_file():
        raise ValueError("Local representation unavailable")
    meta = json.loads(manifest.read_bytes())
    if (meta["asset"] != asset or meta["revision"] != revision or meta["encoder"] != ENCODER
            or not 0 < meta["size"] <= MAX_ITEM or video.stat().st_size != meta["size"]):
        raise ValueError("Invalid local manifest")
    marker = folder / "desktop.json"
    expected = {"store_id": store.identity, "digest": meta["digest"], "size": meta["size"]}
    if marker.is_symlink() or (marker.exists() and json.loads(marker.read_bytes()) != expected):
        raise ValueError("Conflicting desktop location")
    if authorize and not authorize(asset, revision):
        raise ValueError("Current media authorization denied")
    capacity = store.capacity()
    # Count both copies while the verified local replica is retained.
    used = sum(p.stat().st_size for d in root.iterdir()
               if re.fullmatch(r"[0-9a-f]{64}", d.name) and d.is_dir() and not d.is_symlink()
               for p in d.iterdir() if p.is_file() and not p.is_symlink())
    status = store._json("/uploads/" + meta["digest"], write=True)
    offset = status.get("offset")
    if type(offset) is not int or not 0 <= offset <= meta["size"]:
        raise ValueError("Invalid desktop upload status")
    remaining = meta["size"] - offset
    if used + capacity["used_bytes"] + remaining + 4096 > CEILING:
        raise ValueError("Combined durable ceiling would be exceeded")
    store.publish(video, meta["digest"], meta["size"])
    if authorize and not authorize(asset, revision):
        raise ValueError("Current media authorization changed")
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
    return meta["size"]


def sweep(root, directory, origin, pin, limit, container):
    if not 1 <= limit <= 16:
        raise ValueError("Invalid sweep limit")
    directory = private_directory(directory)
    credentials = directory / "credentials.json"
    ca = directory / "ca.pem"
    for path in (credentials, ca):
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("Private credential files required")
    config = json.loads(credentials.read_bytes())
    store = DesktopStore(origin, config["store_id"], config["read_token"], config["write_token"], ca, pin)
    lock = os.open(directory / "publication.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    journal = None
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal_path = directory / "publication.sqlite3"
        fd = os.open(journal_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        st = os.fstat(fd)
        os.close(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("Private publication journal required")
        journal = sqlite3.connect(journal_path, timeout=5)
        journal.execute("""CREATE TABLE IF NOT EXISTS retries(
            identity TEXT PRIMARY KEY, failures INTEGER NOT NULL, retry_at REAL NOT NULL, error TEXT NOT NULL)""")
        journal.commit()
        cursor_file = directory / "publication.cursor"
        cursor = cursor_file.read_text().strip() if cursor_file.exists() else ""
        if cursor and not re.fullmatch(r"[0-9a-f]{64}", cursor):
            raise ValueError("Invalid publication cursor")
        root = private_directory(root)
        folders = sorted(p for p in root.iterdir() if re.fullmatch(r"[0-9a-f]{64}", p.name)
                         and p.is_dir() and not p.is_symlink())
        ordered = [p for p in folders if p.name > cursor] + [p for p in folders if p.name <= cursor]
        published = 0
        for folder in ordered[:64]:
            stop = False
            retry = journal.execute("SELECT failures,retry_at FROM retries WHERE identity=?",
                                    (folder.name,)).fetchone()
            if not retry or retry[1] <= time.time():
                try:
                    mp = folder / "manifest.json"
                    if mp.is_symlink() or not mp.is_file():
                        raise ValueError("Invalid manifest path")
                    meta = json.loads(mp.read_bytes())
                    asset, revision = meta["asset"], meta["revision"]
                    if identity(asset, revision) != folder.name:
                        raise ValueError("Invalid representation directory")
                    marker = folder / "desktop.json"
                    expected = {"store_id": store.identity, "digest": meta["digest"], "size": meta["size"]}
                    if marker.is_symlink():
                        raise ValueError("Unsafe desktop marker")
                    if marker.exists():
                        if json.loads(marker.read_bytes()) != expected:
                            raise ValueError("Conflicting desktop location")
                    elif current_authorized(container, asset, revision):
                        publish_one(root, asset, revision, store,
                                    lambda a, r: current_authorized(container, a, r))
                        published += 1
                    with journal:
                        journal.execute("DELETE FROM retries WHERE identity=?", (folder.name,))
                except (OSError, ValueError, KeyError, TypeError, RuntimeError,
                        subprocess.SubprocessError, HTTPException) as exc:
                    failures = min(16, (retry[0] if retry else 0) + 1)
                    delay = min(3600, 60 * 2**(failures-1))
                    with journal:
                        journal.execute("INSERT OR REPLACE INTO retries VALUES(?,?,?,?)",
                            (folder.name, failures, time.time()+delay, type(exc).__name__))
                    # Bound failed network attempts to one per invocation.
                    stop = True
            with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as f:
                tmp = Path(f.name)
                f.write(folder.name)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.replace(tmp, cursor_file)
                sync_dir(directory)
            finally:
                tmp.unlink(missing_ok=True)
            if stop or published >= limit:
                break
        return published
    finally:
        if journal:
            journal.close()
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--asset")
    parser.add_argument("--revision")
    parser.add_argument("--publish", action="store_true", required=True)
    parser.add_argument("--sweep", action="store_true")
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--credentials-dir", type=Path)
    parser.add_argument("--origin")
    parser.add_argument("--ca-sha256")
    parser.add_argument("--catalog-container", default="blackbox-companion-blackbox-bridge-1")
    args = parser.parse_args()
    if args.sweep:
        if args.asset or args.revision or not all((args.credentials_dir, args.origin, args.ca_sha256)):
            parser.error("Sweep requires private credentials, origin and CA pin")
        count = sweep(args.root, args.credentials_dir, args.origin, args.ca_sha256,
                      args.limit, args.catalog_container)
        print(json.dumps({"published": count}))
    else:
        if not args.asset or not args.revision:
            parser.error("A specific asset and revision are required")
        store = DesktopStore.configured()
        if not store:
            raise SystemExit("Desktop storage is not configured")
        size = publish_one(args.root, args.asset, args.revision, store)
        print(json.dumps({"published": True, "bytes": size}))


if __name__ == "__main__":
    main()
