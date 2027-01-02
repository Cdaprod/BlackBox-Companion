"""Representative qualification for the bounded unknown-size pilot.

Source identities stay in the catalog. Public status uses opaque case labels.
"""
import hashlib
import json
import math
import time

BANDS = ("10_30", "30_120", "120_300", "300_600", "over_600")
SCHEMA = """
CREATE TABLE IF NOT EXISTS unknown_pilot_qualification_policy(
 id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL);
INSERT OR IGNORE INTO unknown_pilot_qualification_policy VALUES(1,1);
CREATE TABLE IF NOT EXISTS unknown_pilot_samples(
 lease TEXT PRIMARY KEY, duration REAL NOT NULL, band TEXT NOT NULL, observation TEXT);
CREATE INDEX IF NOT EXISTS unknown_pilot_sample_band ON unknown_pilot_samples(band);
"""


def band(duration):
    if not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration < 0:
        return "unknown"
    if duration < 10: return "functional_only"
    if duration < 30: return BANDS[0]
    if duration < 120: return BANDS[1]
    if duration < 300: return BANDS[2]
    if duration <= 600: return BANDS[3]
    return BANDS[4]


def case_id(lease):
    return hashlib.sha256(lease.encode()).hexdigest()[:16]


def install(db):
    db.executescript(SCHEMA)
    # Recover only revision-matched catalog duration. No timing is inferred.
    rows = db.execute("""SELECT u.lease,json_extract(n.payload,'$.duration')
        FROM unknown_size_pilot_jobs u JOIN native_assets n ON n.asset_id=u.asset
        AND json_extract(n.payload,'$.revision')=u.revision
        WHERE NOT EXISTS(SELECT 1 FROM unknown_pilot_samples s WHERE s.lease=u.lease)""").fetchall()
    for lease, duration in rows:
        if isinstance(duration, (int, float)) and math.isfinite(duration) and duration >= 0:
            db.execute("INSERT OR IGNORE INTO unknown_pilot_samples VALUES(?,?,?,NULL)",
                       (lease, duration, band(duration)))


def enabled(db):
    return db.execute("SELECT version FROM unknown_pilot_qualification_policy WHERE id=1").fetchone()[0] == 2


def add_sample(db, lease, duration):
    if band(duration) not in BANDS:
        raise ValueError("Representative duration required")
    db.execute("INSERT INTO unknown_pilot_samples VALUES(?,?,?,NULL)", (lease, duration, band(duration)))


def observation(db, owner, lease, actual, value):
    if not isinstance(value, dict) or set(value) != {"elapsed_ms", "first_byte_ms", "delivered_bytes", "progress", "outcome"}:
        raise ValueError("Invalid acquisition observation")
    def number(v):
        return type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 86400000
    elapsed, first, delivered, progress, outcome = (value[k] for k in
        ("elapsed_ms", "first_byte_ms", "delivered_bytes", "progress", "outcome"))
    if (not number(elapsed) or (first is not None and (not number(first) or first > elapsed))
            or type(delivered) is not int or delivered != actual or delivered < 0
            or (delivered > 0 and first is None) or not isinstance(progress, list) or len(progress) > 16
            or outcome not in ("acquired", "timeout", "cancelled", "source_size_limit", "unavailable",
                               "networkpolicy", "budget", "write", "filesystem_reserve", "photos_error")):
        raise ValueError("Invalid acquisition observation")
    previous = (-1, -1)
    for p in progress:
        if (not isinstance(p, dict) or set(p) != {"elapsed_ms", "fraction"}
                or not number(p["elapsed_ms"]) or p["elapsed_ms"] > elapsed
                or type(p["fraction"]) not in (int, float) or not math.isfinite(p["fraction"])
                or not 0 <= p["fraction"] <= 1 or p["elapsed_ms"] < previous[0]
                or p["fraction"] < previous[1]):
            raise ValueError("Invalid PhotoKit progress")
        previous = (p["elapsed_ms"], p["fraction"])
    row = db.execute("""SELECT s.observation FROM unknown_pilot_samples s JOIN acquisition_leases l
        ON l.id=s.lease WHERE s.lease=? AND l.owner=?""", (lease, owner)).fetchone()
    if not row: raise ValueError("Unknown pilot observation")
    if row[0] is None:
        db.execute("UPDATE unknown_pilot_samples SET observation=? WHERE lease=?",
                   (json.dumps(value), lease))


def verified_rows(db):
    return db.execute("""SELECT u.lease,j.asset,j.revision,j.token,s.duration,s.band,s.observation
        FROM unknown_size_pilot_jobs u JOIN cloud_materialization_jobs j ON j.lease=u.lease
        LEFT JOIN unknown_pilot_samples s ON s.lease=u.lease
        WHERE j.state='verified' ORDER BY j.updated,j.token""").fetchall()


def representative_rows(db):
    return [r for r in verified_rows(db) if r[5] in BANDS and r[6] is not None
            and json.loads(r[6]).get("outcome") == "acquired"]


def candidate_bands(db):
    rows = representative_rows(db)
    counts = {b: sum(r[5] == b for r in rows) for b in BANDS}
    seen = {r[5] for r in rows}
    target, required = (3, 3) if len(rows) < 3 else (10, 5)
    slots_after = target - len(rows) - 1
    # A fallback must leave enough slots to satisfy the diversity gate.
    return [b for b in sorted(BANDS, key=lambda b: (counts[b], BANDS.index(b)))
            if len(seen | {b}) + slots_after >= required]


def status(db, root=None):
    rows = representative_rows(db)
    counts = {b: sum(r[5] == b for r in rows) for b in BANDS}
    gates = dict(db.execute("SELECT stage,evidence FROM unknown_size_pilot_gates WHERE stage>1"))
    playback = {}
    for evidence in gates.values():
        for e in json.loads(evidence):
            playback[e["case_id"]] = {k: e[k] for k in ("first_ms", "seek_ms", "replay_ms", "measurement", "canonical_bytes", "presented_frames", "continuous_decode")}
    cases = []
    timeout_rows = []
    last_verified = None
    for lease, state, obs, updated in db.execute("""SELECT u.lease,j.state,s.observation,j.updated
        FROM unknown_size_pilot_jobs u JOIN cloud_materialization_jobs j ON j.lease=u.lease
        LEFT JOIN unknown_pilot_samples s ON s.lease=u.lease ORDER BY j.updated"""):
        if obs and json.loads(obs).get("outcome") == "timeout":
            timeout_rows.append(updated)
        if state == "verified":
            last_verified = updated
    sustained = db.execute("""SELECT count(*),min(j.updated),max(j.updated),
        coalesce(sum(j.updated>?),0),coalesce(sum(j.updated>?),0)
        FROM unknown_size_pilot_jobs u JOIN cloud_materialization_jobs j ON j.lease=u.lease
        WHERE j.state='verified'""",(time.time()-3600,time.time()-86400)).fetchone()
    recovered = bool(timeout_rows and any(r[6] and json.loads(r[6]).get("outcome")=="acquired"
        for r in rows) and last_verified and last_verified > min(timeout_rows))
    target = db.execute("""SELECT u.lease,s.duration,j.state FROM unknown_size_pilot_jobs u
        JOIN cloud_materialization_jobs j ON j.lease=u.lease
        LEFT JOIN unknown_pilot_samples s ON s.lease=u.lease
        ORDER BY j.created,j.token LIMIT 1""").fetchone()
    targeted = ({"case_id":case_id(target[0]),"duration_seconds":target[1],
                 "state":target[2],"resolution":"unresolved; no automatic retry"}
                if target and target[2]!="verified" else None)
    for lease, duration, b, obs, state in db.execute("""SELECT u.lease,s.duration,s.band,s.observation,j.state
        FROM unknown_size_pilot_jobs u JOIN cloud_materialization_jobs j ON j.lease=u.lease
        LEFT JOIN unknown_pilot_samples s ON s.lease=u.lease ORDER BY j.created,j.token"""):
        ident = case_id(lease)
        canonical_bytes = None
        if root and state == "verified":
            asset, revision = db.execute("""SELECT j.asset,j.revision FROM cloud_materialization_jobs j
                WHERE j.lease=?""",(lease,)).fetchone()
            try:
                from .durable_representations import identity
            except ImportError:
                from durable_representations import identity
            try:
                canonical_bytes = json.loads((root / identity(asset, revision) / "manifest.json").read_bytes())["size"]
            except (OSError, ValueError, KeyError):
                pass
        cases.append({"case_id":ident,"duration_seconds":duration,"band":b,"state":state,
                      "canonical_bytes":canonical_bytes,
                      "acquisition":json.loads(obs) if obs else None,"playback":playback.get(ident)})
    return {"policy_version":2 if enabled(db) else 1,"representative_verified":len(rows),
            "bands":counts,"cases":cases,"required_bands":list(BANDS),
            "targeted_regression":targeted,
            "sustained":{"verified":sustained[0],"first_verified_at":sustained[1],
                         "last_verified_at":sustained[2],"last_hour":sustained[3],"last_24h":sustained[4]},
            "dimensions":{"functional_acquisition":"qualified" if db.execute(
                "SELECT 1 FROM unknown_size_pilot_gates WHERE stage=1").fetchone() else "pending",
                "representative_acquisition":"qualified" if all(counts.values()) and len(rows)>=10 else "pending",
                "long_duration_acquisition":"qualified" if counts["300_600"] and counts["over_600"] else "pending",
                "timeout_recovery":"observed_distinct_recovery" if recovered else "not_yet_observed",
                "budget_accounting":"ledger_enforced","canonical_publication":"verified_per_case",
                "independent_playback":"qualified_per_recorded_gate",
                "sustained_background_operation":"requires_separate_observation"}}


def qualify(db, stage, evidence, root, identity):
    if stage not in (3, 10) or not isinstance(evidence, list) or len(evidence) != stage:
        raise ValueError("Invalid representative gate")
    rows = representative_rows(db)[:stage]
    if len(rows) != stage or len({r[5] for r in rows}) < (3 if stage == 3 else 5):
        raise ValueError("Required duration coverage is incomplete")
    by_id = {case_id(r[0]): r for r in rows}
    if len(by_id) != stage:
        raise ValueError("Duplicate case identity")
    saved = []
    for e in evidence:
        keys = {"case_id","digest","first_ms","seek_ms","replay_ms","source_leases_before",
                "source_leases_after","measurement","continuous_decode","presented_frames"}
        if not isinstance(e, dict) or set(e) != keys or e["case_id"] not in by_id:
            raise ValueError("Invalid presentation evidence")
        lease, asset, revision, token, duration, b, obs = by_id.pop(e["case_id"])
        m = json.loads((root / identity(asset, revision) / "manifest.json").read_bytes())
        if (m.get("cloud_job") != token or m.get("asset") != asset or m.get("revision") != revision
            or m["digest"] != e["digest"] or e["measurement"] != "browser_presented_frame"
            or e["continuous_decode"] is not True or type(e["presented_frames"]) is not int
            or e["presented_frames"] < 1 or type(e["source_leases_before"]) is not int
            or e["source_leases_before"] < 0 or e["source_leases_before"] != e["source_leases_after"]
            or any(type(e[k]) not in (int,float) or not math.isfinite(e[k]) or e[k] <= 0
                   for k in ("first_ms","seek_ms","replay_ms"))):
            raise ValueError("Playback evidence does not match publication")
        saved.append({**e,"band":b,"duration_seconds":duration,"canonical_bytes":m["size"],
                      "acquisition":json.loads(obs)})
    return saved
