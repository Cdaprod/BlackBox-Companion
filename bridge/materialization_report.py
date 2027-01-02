"""Aggregate playback preparation evidence without acquiring or serving media."""
import json
import re
import shutil
import sqlite3
import time
from pathlib import Path

try:
    from .durable_representations import identity, ENCODER, CEILING
    from .qoe import distribution
    from .media_representations import ENCODER_VERSION, PROXY_WINDOW
except ImportError:
    from durable_representations import identity, ENCODER, CEILING
    from qoe import distribution
    from media_representations import ENCODER_VERSION, PROXY_WINDOW

SHA = re.compile(r"^[0-9a-f]{64}$")


def read_progress(path):
    """Read an existing worker checkpoint without creating or modifying it."""
    if not path.is_file() or path.is_symlink():
        return None
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def summarize(db, root, progress_path, broker, now=None, cache=None, owner=None):
    now = time.time() if now is None else now
    root = Path(root)
    eligible = dict(db.execute("""SELECT DISTINCT a.id,a.revision FROM media_assets a
        JOIN native_assets n ON n.asset_id=a.id
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        LEFT JOIN asset_scopes s ON s.asset_id=a.id
        WHERE a.source='apple_photos' AND json_extract(n.payload,'$.media_type')='video'
        AND json_extract(n.payload,'$.revision')=a.revision
        AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
        AND (? IS NULL OR n.agent_id=?)""", (owner, owner)))
    # Count current-revision evidence without consulting PhotoKit.
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('media_analysis','retrieval_records')")}
    def current_evidence(sql):
        return {(a, r) for a, r in db.execute(sql) if a in eligible and eligible[a] == r}
    analyzed = (current_evidence("""SELECT DISTINCT asset_id,revision FROM media_analysis
        WHERE state='completed' AND coalesce(json_extract(result,'$.purpose'),'') NOT IN ('direct_perception','quality')""")
        if 'media_analysis' in tables else None)
    vectors = (current_evidence("""SELECT DISTINCT asset_id,revision FROM retrieval_records
        WHERE vector IS NOT NULL AND CASE WHEN json_valid(space) THEN json_extract(space,'$.modality') END='shared_text_visual'""")
        if 'retrieval_records' in tables else None)
    intelligence = {"semantic_analysis_videos": len(analyzed) if analyzed is not None else None,
        "shared_vector_videos": len(vectors) if vectors is not None else None,
        "any_evidence_videos": len((analyzed or set()) | (vectors or set())) if analyzed is not None or vectors is not None else None,
        "note": "Current revision evidence, not complete intelligence coverage."}
    progress = read_progress(Path(progress_path)) if progress_path else None
    attempts, plan, recent, gates, direct = {}, {}, 0, [], set()
    last_verified = None
    if progress:
        try:
            attempts = {(a, r): (s, why) for a, r, s, why in progress.execute(
                "SELECT asset,revision,state,reason FROM attempts")}
            recent = progress.execute("""SELECT count(*) FROM attempts
                WHERE state='verified' AND finished>?""", (now-86400,)).fetchone()[0]
            last_verified = progress.execute("SELECT max(finished) FROM attempts WHERE state='verified'").fetchone()[0]
            gates = [r[0] for r in progress.execute("SELECT stage FROM gates ORDER BY stage")]
            direct = set(progress.execute("SELECT asset,revision FROM readiness WHERE direct=1"))
            if progress.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_plan'").fetchone():
                plan = dict(progress.execute("SELECT state,count(*) FROM cloud_plan GROUP BY state"))
        finally:
            progress.close()
    cloud = local = 0
    for asset, revision in eligible.items():
        state, reason = attempts.get((asset, revision), (None, None))
        if reason == "cloud_only_verified":
            cloud += 1
        elif state == "verified":
            local += 1
    local_bytes = remote_bytes = duplicate_bytes = full = remote = direct_count = 0
    invalid = 0
    direct_assets = set()
    if root.is_dir() and not root.is_symlink():
        for folder in root.iterdir():
            if not SHA.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            try:
                manifest = folder / "manifest.json"
                if manifest.is_symlink():
                    raise ValueError()
                m = json.loads(manifest.read_bytes())
                asset, rev, size = m["asset"], m["revision"], m["size"]
                if eligible.get(asset) != rev:
                    continue
                if (m["encoder"] not in (ENCODER,"source-compatible-v1") or identity(asset, rev) != folder.name
                        or type(size) is not int or size <= 0 or not SHA.fullmatch(m["digest"])):
                    raise ValueError()
                video, marker = folder / "video.mp4", folder / "desktop.json"
                local_ok = not video.is_symlink() and video.is_file() and video.stat().st_size == size
                remote_ok = False
                if marker.is_file() and not marker.is_symlink():
                    loc = json.loads(marker.read_bytes())
                    remote_ok = (bool(loc.get("store_id")) and loc.get("digest") == m["digest"]
                                 and loc.get("size") == size)
                if not local_ok and not remote_ok:
                    invalid += 1
                    continue
                full += 1
                if local_ok:
                    local_bytes += size
                if remote_ok:
                    remote += 1
                    remote_bytes += size
                if local_ok and remote_ok:
                    duplicate_bytes += size
                if float(m["source_duration"]) <= 20 and size <= 8*1024**2:
                    direct_count += 1
                    direct_assets.add((asset, rev))
            except (OSError, ValueError, TypeError, KeyError):
                invalid += 1
    cached_assets = set()
    if cache:
        # Read metadata only. The normal cache acquisition verifies integrity on use.
        with cache.lock:
            clock = cache.clock()
            for key, entry in cache.entries.items():
                if (len(key) == 6 and eligible.get(key[0]) == key[1] and key[2] == 0
                    and key[4:] == ("standard", ENCODER_VERSION)
                    and not entry.get("invalid") and entry["until"] > clock
                    and entry["size"] <= 8*1024**2
                    and key[3] == min(entry["duration"], PROXY_WINDOW)):
                    cached_assets.add(key[:2])
    budget = None
    if broker:
        policy = broker.read(db)["policy"]
        preview = broker.background_preview(db, policy["max_source_bytes"], now)
        budget = {k: preview[k] for k in ("ceiling_bytes", "accounted_bytes",
            "background_accounted_bytes", "background_hour_accounted_bytes", "background_hourly_cap_bytes",
            "background_cap_bytes", "estimated_bytes", "interactive_headroom_bytes", "safety_bytes",
            "next_quota_check_at", "reasons")}
        budget["remaining_bytes"] = max(0, budget["ceiling_bytes"]-budget["accounted_bytes"])
        budget["background_execution_enabled"] = False
        available = min(
            budget["ceiling_bytes"]-budget["interactive_headroom_bytes"]-budget["safety_bytes"]-budget["accounted_bytes"],
            budget["background_cap_bytes"]-budget["background_accounted_bytes"],
            budget["background_hourly_cap_bytes"]-budget["background_hour_accounted_bytes"])
        budget["hypothetical_estimate_slots"] = max(0, available // budget["estimated_bytes"])
        budget["note"] = "Dry-run capacity only; existing admission and explicit cloud authorization still apply."
    frames = {}
    try:
        for (raw,) in (db.execute("SELECT payload FROM qoe_sessions WHERE updated>? ORDER BY updated DESC LIMIT 10000",
                                  (now-86400,)) if owner is None else []):
            row = json.loads(raw)
            if row.get("measurement") == "presented" and isinstance(row.get("ttff_ms"), (int, float)):
                frames.setdefault(row.get("platform", "unknown"), []).append(row["ttff_ms"])
    except sqlite3.OperationalError:
        pass
    try:
        free = shutil.disk_usage(root).free
    except OSError:
        free = None
    return {"schema": 1, "observed_at": now, "eligible_videos": len(eligible),
        "intelligence_evidence": intelligence,
        "source_observations": {"last_cloud_only": cloud, "last_local_success": local,
            "unknown_or_unclassified": len(eligible)-cloud-local,
            "note": "Historical outcomes, not a current PhotoKit availability check."},
        "representations": {"full_duration": full, "desktop_published": remote,
            "direct_mcp_eligible": direct_count, "cached_mcp_startup_candidates": len(cached_assets) if cache else None,
            "mcp_startup_candidates": len(direct_assets | cached_assets) if cache else None,
            "invalid_manifests": invalid, "note": "Manifest evidence; remote objects are not rehashed here."},
        "storage": {"local_payload_bytes": local_bytes, "desktop_published_payload_bytes": remote_bytes,
            "duplicate_payload_bytes": duplicate_bytes, "local_free_bytes": free,
            "local_ceiling_bytes": CEILING},
        "preparation": {"without_full_duration_manifest": len(eligible)-full,
            "verified_last_24h": recent, "verified_per_hour_24h": recent/24,
            "last_verified_at": last_verified, "qualified_stages": gates, "cloud_plan": plan,
            "completion_eta": None, "eta_reason": "Eligibility, budget and throughput vary."},
        "retrieval": budget, "presented_ttff_ms_last_24h": {k: distribution(v) for k,v in frames.items()}}
