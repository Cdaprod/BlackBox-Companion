"""Read-only real-media MCP adapter probe. Run in an isolated, networkless runtime.

Mount the catalog and durable store read-only. Output contains aggregates only.
This measures assembled bytes and decoder output, not a presented client frame.
"""
import argparse
import asyncio
from collections import Counter
import hashlib
import hmac
import math
import resource
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace

from bridge.browser_previews import BrowserPreviews
from bridge.durable_representations import DurableRepresentations
from bridge.mcp_footage import FootageBrowser, CHUNK, MAX_BYTES
from bridge.retrieval import Retrieval


class ReadOnlyCatalog:
    def __init__(self, path, scratch):
        self.path = Path(path).resolve()
        self.inventory = SimpleNamespace(path=Path(scratch) / "inventory.sqlite3")
        # Keep a read connection open while probing a WAL database mounted
        # read-only; reopening after the last reader closes may require
        # creating the shared-memory sidecar on the read-only mount.
        self.anchor = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True,
                                      check_same_thread=False)
        self.anchor.execute("SELECT count(*) FROM sqlite_master").fetchone()

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        try:
            yield db
        finally:
            db.close()

    def get(self, asset):
        with self.db() as db:
            row = db.execute("SELECT id,source,revision FROM media_assets WHERE id=?", (asset,)).fetchone()
        if not row:
            raise ValueError("Asset unavailable")
        return dict(zip(("asset_id", "source", "revision"), row))


def distribution(values):
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    return {"n": len(ordered), "p50_ms": round(statistics.median(ordered), 2),
            "p95_ms": round(ordered[(95 * len(ordered) + 99) // 100 - 1], 2)}


def inventory(catalog, root):
    """Metadata evidence only; old locality observations are not current proof."""
    def stats(values):
        values = sorted(v for v in values if isinstance(v, (int, float)) and math.isfinite(v) and v > 0)
        if not values:
            return {"n": 0}
        return {"n": len(values), "sum": round(sum(values), 2),
                "p50": round(statistics.median(values), 2),
                "p95": round(values[(95 * len(values) + 99) // 100 - 1], 2)}
    with catalog.db() as db:
        total = db.execute("SELECT count(*) FROM media_assets").fetchone()[0]
        rows = list(db.execute("""SELECT a.id,a.revision,a.size,n.payload FROM media_assets a
            JOIN native_assets n ON n.asset_id=a.id AND json_extract(n.payload,'$.revision')=a.revision
            WHERE json_extract(n.payload,'$.media_type')='video' GROUP BY a.id"""))
        local = set(db.execute("SELECT asset_id,revision FROM source_local_observations"))
        network = set(db.execute("SELECT asset_id,revision FROM source_acquisition_failures WHERE reason='source_network_required'"))
        key_row = db.execute("SELECT secret FROM qoe_keys WHERE id=1").fetchone()
        frames = set(r[0] for r in db.execute("""SELECT DISTINCT s.asset FROM qoe_sessions s
            JOIN qoe_events e ON e.session=s.session WHERE json_extract(e.payload,'$.kind')='first_frame'"""))
    metadata = [json.loads(row[3]) for row in rows]
    current = {(a, rev) for a, rev, _, _ in rows}
    durable_sizes, direct = [], 0
    with os.scandir(root) as entries:
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            try:
                manifest = json.loads((Path(entry.path) / "manifest.json").read_text())
                asset, rev = manifest["asset"], manifest["revision"]
                identity = hashlib.sha256(json.dumps([asset, rev, "standard", "native-640x480-v1"],
                    separators=(",", ":")).encode()).hexdigest()
                video = Path(entry.path) / "video.mp4"
                if ((asset, rev) not in current or entry.name != identity or video.is_symlink()
                        or video.stat().st_size != manifest["size"]):
                    continue
                durable_sizes.append(manifest["size"])
                if manifest["source_duration"] <= 20 and manifest["size"] <= MAX_BYTES:
                    direct += 1
            except (OSError, ValueError, KeyError):
                continue
    observed = sum(bool(key_row) and hmac.new(bytes(key_row[0]), ("asset:" + a).encode(),
                   hashlib.sha256).hexdigest() in frames for a, _, _, _ in rows)
    return {"registered_assets": total, "current_catalog_videos": len(rows),
            "duration_seconds": stats([m.get("duration") for m in metadata]),
            "original_bytes": stats([row[2] for row in rows]),
            "orientation": dict(Counter("portrait" if m.get("height", 0) > m.get("width", 0)
                else "landscape" if m.get("width", 0) > m.get("height", 0) else "unknown" for m in metadata)),
            "historical_local_observations": sum((a, rev) in local for a, rev, _, _ in rows),
            "historical_network_required": sum((a, rev) in network for a, rev, _, _ in rows),
            "recorded_first_frame_assets": observed, "other_playback_history": "unknown",
            "durable_manifest_size_matches": len(durable_sizes), "durable_bytes": stats(durable_sizes),
            "direct_mcp_size_duration_candidates": direct,
            "limitations": "local/network observations may be stale or overlap; manifests not fully decoded"}


async def probe(catalog, root, samples):
    retrieval = Retrieval.__new__(Retrieval)
    retrieval.r = catalog
    native = SimpleNamespace(retrieval=retrieval)
    catalog.native = native
    broker = BrowserPreviews(catalog, native)
    native.browser_previews = broker
    # Use the actual lookup and authorization code without initializing or
    # mutating the production store or its database.
    durable = DurableRepresentations.__new__(DurableRepresentations)
    durable.r, durable.root = catalog, Path(root)
    durable.lock, durable.verified = threading.RLock(), {}
    broker.durable = durable

    def no_encode(*args, **kwargs):
        raise AssertionError("Cache-only probe attempted encoding")

    broker.encoder.encode = no_encode
    browser = FootageBrowser(lambda: catalog)
    eligible = []
    try:
        with os.scandir(root) as entries:
            for _, entry in zip(range(1000), entries):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                try:
                    manifest = json.loads((Path(entry.path) / "manifest.json").read_text())
                    asset, revision = manifest["asset"], manifest["revision"]
                    if not retrieval.can_access(asset, "personal_mcp"):
                        continue
                    found = durable.lookup(asset, revision)
                    if (not found or found[1]["source_duration"] > 20
                            or found[1]["size"] > MAX_BYTES):
                        continue
                    eligible.append((asset, revision))
                    if len(eligible) >= 5:
                        break
                except (OSError, KeyError, ValueError):
                    continue
        assembled, decoded = [], []
        successes = 0
        for asset, revision in eligible:
            for _ in range(samples):
                key = None
                try:
                    start = time.perf_counter()
                    result = await browser.open(asset, revision, 0, "standard", cache_only=True)
                    key = result["session_id"]
                    if result["state"] != "ready" or result["cache_state"] != "durable":
                        raise ValueError("Not a direct durable result")
                    size = result["size"]
                    parts = [browser.chunk(key, offset)[1] for offset in range(0, size, CHUNK)]
                    data = b"".join(parts)
                    if len(data) != size:
                        raise ValueError("Incomplete transfer")
                    assembled.append((time.perf_counter() - start) * 1000)
                    proc = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0",
                        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"],
                        input=data, capture_output=True, timeout=20, check=True)
                    if not proc.stdout:
                        raise ValueError("No decoded frame")
                    decoded.append((time.perf_counter() - start) * 1000)
                    successes += 1
                finally:
                    if key:
                        browser.close(key)
        return {"scope": "read-only catalog; candidate MCP adapter; no host presentation",
                "eligible_assets_sampled": len(eligible), "trials_per_asset": samples,
                "successful_decodes": successes, "assembled": distribution(assembled),
                "intent_to_ffmpeg_decoded_frame": distribution(decoded),
                "encoding_allowed": False, "source_acquisition_requested": False}
    finally:
        broker.cache.close()


async def probe_windows(catalog, root):
    """Decode two adjacent durable windows through the real MCP adapter."""
    retrieval = Retrieval.__new__(Retrieval)
    retrieval.r = catalog
    native = SimpleNamespace(retrieval=retrieval)
    catalog.native = native
    broker = BrowserPreviews(catalog, native)
    native.browser_previews = broker
    durable = DurableRepresentations.__new__(DurableRepresentations)
    durable.r, durable.root = catalog, Path(root)
    durable.lock, durable.verified = threading.RLock(), {}
    broker.durable = durable
    try:
        selected = None
        with os.scandir(root) as entries:
            for _, entry in zip(range(1000), entries):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                try:
                    meta = json.loads((Path(entry.path) / "manifest.json").read_text())
                    asset, rev = meta["asset"], meta["revision"]
                    if (meta["source_duration"] > 5 and retrieval.can_access(asset, "personal_mcp")
                            and durable.lookup(asset, rev)):
                        selected = asset, rev
                        break
                except (OSError, ValueError, KeyError):
                    continue
        if not selected:
            return {"eligible_assets_sampled": 0}
        browser = FootageBrowser(lambda: catalog)
        timings, sizes, codecs = [], [], []
        for position in (0, 5, 0):
            began = time.perf_counter()
            result = await browser.open_window(*selected, position)
            key = result["session_id"]
            try:
                deadline = time.monotonic()+45
                while result["state"] not in ("ready", "unavailable") and time.monotonic()<deadline:
                    await asyncio.sleep(.05)
                    result = browser.status(key)
                if result["state"]!="ready":
                    raise ValueError("Durable window unavailable")
                data = b"".join(browser.chunk(key, offset)[1] for offset in range(0, result["size"], CHUNK))
                proc = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0",
                    "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"],
                    input=data, capture_output=True, timeout=20, check=True)
                if not proc.stdout:
                    raise ValueError("No decoded frame")
                timings.append(round((time.perf_counter()-began)*1000, 2))
                sizes.append(len(data))
                codecs.append(result["mime_type"])
            finally:
                browser.close(key)
        return {"eligible_assets_sampled": 1, "windows_decoded": 3,
                "intent_to_decoded_ms": timings, "window_bytes": sizes,
                "matching_codecs": len(set(codecs))==1, "source_acquisition_requested": False,
                "scope": "isolated real durable bytes; no presented frame"}
    finally:
        broker.cache.close()


async def probe_prefix(catalog, root, window):
    """Exercise one real durable prefix in the isolated candidate cache."""
    # A shorter test window can exercise the same encoder on a short source.
    # This override is confined to the probe process.
    import bridge.browser_previews as previews
    import bridge.media_representations as representations
    previews.PROXY_WINDOW = window
    representations.PROXY_WINDOW = window
    retrieval = Retrieval.__new__(Retrieval)
    retrieval.r = catalog
    native = SimpleNamespace(retrieval=retrieval)
    catalog.native = native
    broker = BrowserPreviews(catalog, native)
    native.browser_previews = broker
    durable = DurableRepresentations.__new__(DurableRepresentations)
    durable.r, durable.root = catalog, Path(root)
    durable.lock, durable.verified = threading.RLock(), {}
    broker.durable = durable
    try:
        selected = None
        with os.scandir(root) as entries:
            for _, entry in zip(range(1000), entries):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                try:
                    meta = json.loads((Path(entry.path) / "manifest.json").read_text())
                    asset, rev = meta["asset"], meta["revision"]
                    if (meta["source_duration"] > window and retrieval.can_access(asset, "personal_mcp")
                            and durable.lookup(asset, rev)):
                        selected = asset, rev
                        break
                except (OSError, ValueError, KeyError):
                    continue
        if not selected:
            return {"eligible_assets_sampled": 0}
        asset, revision = selected
        began = time.perf_counter()
        if not broker.schedule_durable_prefix(asset, revision):
            raise ValueError("Background admission busy")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            ready = broker.cached_window(catalog.get(asset), revision, 0, None, "standard")
            if ready:
                broker.cache.release(ready[0])
                break
            await asyncio.sleep(.05)
        else:
            raise TimeoutError("Background prefix did not publish")
        preparation_ms = round((time.perf_counter() - began) * 1000, 2)
        browser = FootageBrowser(lambda: catalog)
        began = time.perf_counter()
        result = await browser.open(asset, revision, 0, "standard", cache_only=True)
        key = result["session_id"]
        try:
            data = b"".join(browser.chunk(key, offset)[1] for offset in range(0, result["size"], CHUNK))
            assembled_ms = round((time.perf_counter() - began) * 1000, 2)
            proc = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0",
                "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"],
                input=data, capture_output=True, timeout=20, check=True)
            if not proc.stdout:
                raise ValueError("No decoded frame")
            return {"eligible_assets_sampled": 1, "prefix_preparation_ms": preparation_ms,
                    "cached_assembly_ms": assembled_ms, "bytes": len(data), "decoded_frames": 1,
                    "window_seconds": window,
                    "source_acquisition_requested": False, "scope": "isolated candidate; no presented frame"}
        finally:
            browser.close(key)
    finally:
        broker.cache.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--durable-root", required=True)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--windows", action="store_true", help="Decode adjacent durable MCP windows")
    parser.add_argument("--prefix-matrix", action="store_true",
                        help="Compare isolated 1, 2, 3 and 5 second real durable prefixes")
    parser.add_argument("--prepare-prefix", action="store_true",
                        help="Prepare and decode one long durable asset in the isolated cache")
    parser.add_argument("--prefix-test-seconds", type=int, default=20,
                        help="Isolated probe window length, 1–20 seconds")
    args = parser.parse_args()
    if not 1 <= args.prefix_test_seconds <= 20:
        parser.error("prefix-test-seconds must be between 1 and 20")
    if not 1 <= args.samples <= 10:
        parser.error("samples must be between 1 and 10")
    with tempfile.TemporaryDirectory() as scratch:
        catalog = ReadOnlyCatalog(args.catalog, scratch)
        result = {"inventory": inventory(catalog, args.durable_root)}
        if args.prefix_matrix:
            result["prefix_matrix"] = [asyncio.run(probe_prefix(catalog, args.durable_root, seconds))
                                       for seconds in (1, 2, 3, 5)]
        else:
            result["playback"] = asyncio.run(probe_windows(catalog, args.durable_root) if args.windows else
                probe_prefix(catalog, args.durable_root, args.prefix_test_seconds) if args.prepare_prefix else
                probe(catalog, args.durable_root, args.samples))
        usage = resource.getrusage(resource.RUSAGE_SELF)
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
        result["resources"] = {"process_cpu_ms": round((usage.ru_utime + usage.ru_stime) * 1000, 1),
            "child_cpu_ms": round((children.ru_utime + children.ru_stime) * 1000, 1),
            "process_peak_rss_native_units": usage.ru_maxrss,
            "rss_units": "bytes on macOS; KiB on Linux"}
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
