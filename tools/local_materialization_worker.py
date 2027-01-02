"""Isolated local-only queue controller for the existing durable claim API.

The signed Photos agent remains the only exporter. This process has no network
access in its supported deployment and never opens Photos or issues a lease.
It writes only local_queue entries to the existing durable_pilot table.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import threading
import sqlite3
import subprocess
import time

GIB = 1024 ** 3
MAX_ITEM = 256 * 1024 ** 2
ENCODER = "native-640x480-v1"
STAGES = (10, 50, 100, 500)
ID = re.compile(r"^(?:[0-9a-f]{32}|[0-9a-f]{64})$")


def identity(asset, revision):
    raw = json.dumps([asset, revision, "standard", ENCODER], separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def connect(path, readonly=False):
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw"),
                         uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return db


def state_db(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid():
        raise ValueError("unsafe_state_directory")
    os.chmod(root, 0o700)
    db = sqlite3.connect(root / "progress.sqlite3", timeout=5)
    db.row_factory = sqlite3.Row
    db.executescript("""
      CREATE TABLE IF NOT EXISTS control(key TEXT PRIMARY KEY,value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS attempts(
        asset TEXT, revision TEXT, agent TEXT, state TEXT NOT NULL, queued REAL,
        finished REAL, bytes INTEGER NOT NULL DEFAULT 0, reason TEXT,
        PRIMARY KEY(asset,revision));
      INSERT OR IGNORE INTO control VALUES('paused','0');
      INSERT OR IGNORE INTO control VALUES('stage','0');
      INSERT OR IGNORE INTO control VALUES('phase','0');
      INSERT OR IGNORE INTO control VALUES('cursor','0');
      INSERT OR IGNORE INTO control VALUES('audit_at','0');
      INSERT OR IGNORE INTO control VALUES('started','0');
      CREATE TABLE IF NOT EXISTS retries(asset TEXT,revision TEXT,count INTEGER NOT NULL,
        PRIMARY KEY(asset,revision));
      CREATE TABLE IF NOT EXISTS readiness(asset TEXT,revision TEXT,direct INTEGER,
        PRIMARY KEY(asset,revision));
      CREATE TABLE IF NOT EXISTS attempt_history(asset TEXT,revision TEXT,queued REAL,finished REAL,
        state TEXT,reason TEXT,bytes INTEGER,retried_at REAL,PRIMARY KEY(asset,revision,queued));
      INSERT OR IGNORE INTO control VALUES('qualification_since','0');
      CREATE TABLE IF NOT EXISTS cloud_plan(asset TEXT,revision TEXT,agent TEXT,state TEXT NOT NULL,
        priority INTEGER NOT NULL,first_seen REAL NOT NULL,checked REAL NOT NULL,
        PRIMARY KEY(asset,revision));
      CREATE INDEX IF NOT EXISTS cloud_plan_state ON cloud_plan(state,priority);
      INSERT OR IGNORE INTO control VALUES('cloud_cursor','0');
      INSERT OR IGNORE INTO control VALUES('cloud_next_scan','0');
      CREATE TABLE IF NOT EXISTS gates(stage INTEGER PRIMARY KEY,observed REAL,verified INTEGER,
        examined INTEGER,used_bytes INTEGER);
    """)
    return db


def get(db, key):
    return db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()[0]


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO control VALUES(?,?)", (key, str(value)))


def pause(db, reason):
    with db:
        put(db, "paused", "1")
        put(db, "reason", reason)


def manifest(root, asset, revision, decode=False):
    folder = root / identity(asset, revision)
    video, meta = folder / "video.mp4", folder / "manifest.json"
    if folder.is_symlink() or video.is_symlink() or meta.is_symlink():
        raise ValueError("unsafe_path")
    data = json.loads(meta.read_bytes())
    if (data["asset"] != asset or data["revision"] != revision or
        data["encoder"] != ENCODER or data["size"] != video.stat().st_size):
        raise ValueError("manifest_mismatch")
    digest = hashlib.sha256()
    with video.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != data["digest"]:
        raise ValueError("checksum")
    if decode:
        duration = float(data["duration"])
        if not 0 < duration < 10**7:
            raise ValueError("duration")
        for position in (0, max(0, duration - 1)):
            result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist",
                            "file,pipe", "-ss", str(position), "-i", str(video),
                            "-map", "0:v:0", "-frames:v", "1", "-f", "framemd5", "-"],
                           check=True, timeout=30, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            if not any(line and not line.startswith(b"#") for line in result.stdout.splitlines()):
                raise ValueError("no_decoded_frame")
    return int(data["size"])


STORE_SAMPLE = None


def storage(root, state):
    if not root.is_dir() or root.is_symlink():
        raise ValueError("store_unavailable")
    global STORE_SAMPLE
    now = time.time()
    if STORE_SAMPLE is None or now - STORE_SAMPLE[0] >= 60:
        used = 0
        for p in root.iterdir():
            if re.fullmatch(r"[0-9a-f]{64}", p.name) and p.is_dir() and not p.is_symlink():
                used += sum(f.stat().st_size for f in p.iterdir() if f.is_file() and not f.is_symlink())
        STORE_SAMPLE = (now, used)
    sampled, used = STORE_SAMPLE
    used += state.execute("SELECT coalesce(sum(bytes),0) FROM attempts WHERE state='verified' AND finished>?",
                          (sampled,)).fetchone()[0]
    free = shutil.disk_usage(root).free
    return used, free, max(0, min(20 * GIB - used, free - 5 * GIB))


def check_schema(db):
    required = {
        "durable_pilot": {"asset", "revision", "state", "agent", "token", "expires", "source_job", "kind"},
        "media_assets": {"id", "source", "revision"},
        "native_assets": {"asset_id", "agent_id", "payload"},
        "media_agents": {"id", "revoked"},
        "asset_scopes": {"asset_id", "visibility"},
        "source_local_observations": {"asset_id", "revision", "agent_id"},
        "capability_inspections": {"asset_id", "source_revision", "agent", "state", "result"},
        "acquisition_leases": {"asset", "created"},
        "durable_local_outcomes": {"token", "agent", "asset", "revision", "reason", "observed"},
        "render_source_buffers": {"owner"},
        "intelligence_demand": {"owner", "asset_id", "revision", "strength", "updated", "expires"},
    }
    for table, columns in required.items():
        actual = {r[1] for r in db.execute("PRAGMA table_info(" + table + ")")}
        if not columns <= actual:
            raise ValueError("incompatible_schema")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='durable_local_control'").fetchone():
        if db.execute("SELECT 1 FROM durable_local_control WHERE enabled=1").fetchone():
            raise ValueError("another_local_worker")


def install_scope_guards(db):
    # These guards affect only this worker's queue. The existing agent checks
    # active grants throughout export, so a scope change cancels its lease.
    for event, suffix in (("INSERT", "insert"), ("UPDATE OF visibility", "update")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS bb_local_queue_scope_{suffix}
          AFTER {event} ON asset_scopes
          WHEN NEW.visibility NOT IN ('personal','commercial_candidate')
          BEGIN UPDATE durable_pilot SET state='interrupted'
            WHERE asset=NEW.asset_id AND kind='local_queue'
              AND state IN ('pending','claimed'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS bb_local_queue_claim_guard
      BEFORE UPDATE OF state ON durable_pilot
      WHEN NEW.kind='local_queue' AND NEW.state='claimed'
       AND EXISTS (SELECT 1 FROM asset_scopes s WHERE s.asset_id=NEW.asset
                   AND s.visibility NOT IN ('personal','commercial_candidate'))
      BEGIN SELECT RAISE(ABORT,'local scope denied'); END""")


def eligible(db, asset, rev, agent):
    return db.execute("""
      SELECT 1 FROM media_assets a
      JOIN native_assets n ON n.asset_id=a.id AND n.agent_id=?
      JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
      LEFT JOIN asset_scopes s ON s.asset_id=a.id
      WHERE a.id=? AND a.revision=? AND a.source='apple_photos'
      AND json_extract(n.payload,'$.revision')=a.revision
      AND json_extract(n.payload,'$.media_type')='video'
      AND json_type(n.payload,'$.duration') IN ('integer','real')
      AND json_extract(n.payload,'$.duration')>0
      AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
    """, (agent, asset, rev)).fetchone() is not None


def candidate(db, state):
    """Interleave recent local hints with a complete, independent catalog scan.

    A historical local observation is not proof of current residency. In
    particular, a stale hint must not prevent examination of other videos.
    The signed worker still verifies every candidate with networking off.
    """
    now = time.time()
    with state:
        for key, value in (("catalog_cursor_v2", 0), ("hint_cursor_v2", 0),
                           ("original_cursor_v2", 0), ("turn_v2", 0), ("audit_at_v2", now)):
            state.execute("INSERT OR IGNORE INTO control VALUES(?,?)", (key, str(value)))
        if now - float(get(state, "audit_at_v2")) >= 7 * 86400:
            put(state, "catalog_cursor_v2", 0)
            put(state, "hint_cursor_v2", 0)
            put(state, "original_cursor_v2", 0)
            put(state, "audit_at_v2", now)

    recent = db.execute("""
      SELECT a.rowid,a.id,a.revision,n.agent_id FROM source_local_observations o
      JOIN media_assets a ON a.id=o.asset_id AND a.revision=o.revision
      JOIN native_assets n ON n.asset_id=a.id AND n.agent_id=o.agent_id
      JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
      LEFT JOIN asset_scopes s ON s.asset_id=a.id
      WHERE o.observed>? AND a.source='apple_photos'
      AND json_extract(n.payload,'$.media_type')='video'
      AND json_extract(n.payload,'$.revision')=a.revision
      AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
      ORDER BY o.observed DESC,a.rowid DESC LIMIT 256
    """, (now - 86400,)).fetchall()
    for row in recent:
        if not state.execute("SELECT 1 FROM attempts WHERE asset=? AND revision=?",
                             (row[1], row[2])).fetchone():
            return "recent", row[0], row[1], row[2], row[3]

    # Existing, expiring interaction hints may prioritize local-only work.
    # A hint is never permission: ownership, revision and scope are rechecked,
    # and the native export still runs with networking disabled.
    turn = int(get(state, "turn_v2"))
    if turn % 4 == 1:
        demand = db.execute("""
          SELECT a.rowid,a.id,a.revision,n.agent_id FROM intelligence_demand d
          JOIN media_assets a ON a.id=d.asset_id AND a.revision=d.revision
          JOIN native_assets n ON n.asset_id=a.id AND n.agent_id=d.owner
          JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
          WHERE d.expires>? AND d.strength>=2 AND a.source='apple_photos'
          AND json_extract(n.payload,'$.revision')=a.revision
          AND json_extract(n.payload,'$.media_type')='video'
          ORDER BY d.strength DESC,d.updated DESC LIMIT 128
        """, (now,)).fetchall()
        for row in demand:
            if (not state.execute("SELECT 1 FROM attempts WHERE asset=? AND revision=?",
                                  (row[1], row[2])).fetchone()
                and eligible(db, row[1], row[2], row[3])):
                return "demand", row[0], row[1], row[2], row[3]

    # Alternate historical hints and a complete scan. The two cursors are
    # independent, so neither an old hint backlog nor catalog ordering can
    # starve the other lane. Existing attempts and gates remain intact.
    turn = int(get(state, "turn_v2"))
    lanes = ["hint", "catalog"] if turn % 2 == 0 else ["catalog", "hint"]
    # An original-item inspection is a stronger hint than a sampled frame,
    # but still not proof of current residency. Recheck with networking off.
    lanes.insert(0 if turn % 4 == 0 else len(lanes), "original")
    for lane in lanes:
        cursor = int(get(state, lane + "_cursor_v2"))
        hint_filter = {
          "hint": """AND EXISTS (SELECT 1 FROM source_local_observations o
            WHERE o.asset_id=a.id AND o.revision=a.revision AND o.agent_id=n.agent_id)""",
          "original": """AND (a.id,a.revision,n.agent_id) IN (
            SELECT c.asset_id,c.source_revision,c.agent FROM capability_inspections c
            WHERE c.state='completed' AND json_extract(c.result,'$.network_allowed')=0
            AND json_extract(c.result,'$.original_access')='original_item_resolved')"""
        }.get(lane, "")
        rows = db.execute("""
          SELECT a.rowid,a.id,a.revision,n.agent_id FROM media_assets a
          JOIN native_assets n ON n.asset_id=a.id
          JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
          LEFT JOIN asset_scopes s ON s.asset_id=a.id
          WHERE a.rowid>? AND a.source='apple_photos'
          AND json_extract(n.payload,'$.media_type')='video'
          AND json_extract(n.payload,'$.revision')=a.revision
          AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
        """ + hint_filter + " ORDER BY a.rowid,n.agent_id LIMIT 64",
          (cursor,)).fetchall()
        for row in rows:
            if not state.execute("SELECT 1 FROM attempts WHERE asset=? AND revision=?",
                                 (row[1], row[2])).fetchone():
                return lane, row[0], row[1], row[2], row[3]
            cursor = row[0]
        if cursor:
            with state:
                put(state, lane + "_cursor_v2", cursor)
    return None


def advance_candidate(state, lane, rowid):
    # Called in the same state transaction as the attempt record.
    if lane in ("hint", "catalog", "original"):
        put(state, lane + "_cursor_v2", rowid)
    put(state, "turn_v2", int(get(state, "turn_v2")) + 1)


def record_readiness(state, root, asset, revision, size):
    meta = json.loads((root / identity(asset, revision) / "manifest.json").read_bytes())
    direct = int(float(meta["duration"]) <= 20 and size <= 8 * 1024 ** 2)
    state.execute("INSERT OR REPLACE INTO readiness VALUES(?,?,?)", (asset, revision, direct))


def recover(db, state, root):
    rows = state.execute("SELECT * FROM attempts WHERE state IN ('nominated','queued')").fetchall()
    for a in rows:
        p = db.execute("SELECT state,kind,token FROM durable_pilot WHERE asset=? AND revision=?",
                       (a["asset"], a["revision"])).fetchone()
        if p is None:
            if a["state"] == "queued":
                pause(state, "queue_record_missing")
                return
            continue  # Crash before the production insert; retry admission below.
        if p["kind"] != "local_queue":
            pause(state, "queue_ownership_conflict")
            return
        if db.execute("SELECT 1 FROM acquisition_leases WHERE asset=? AND created>=? LIMIT 1",
                      (a["asset"], a["queued"])).fetchone():
            pause(state, "source_acquisition_observed")
            return
        if p["state"] in ("pending", "claimed") and a["state"] == "nominated":
            with state:
                state.execute("UPDATE attempts SET state='queued' WHERE asset=? AND revision=?",
                              (a["asset"], a["revision"]))
        if p["state"] == "complete":
            try:
                size = manifest(root, a["asset"], a["revision"], decode=True)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                pause(state, "integrity_or_decode_failure")
                return
            with state:
                state.execute("UPDATE attempts SET state='verified',bytes=?,finished=? WHERE asset=? AND revision=?",
                              (size, time.time(), a["asset"], a["revision"]))
                record_readiness(state, root, a["asset"], a["revision"], size)
        elif p["state"] in ("interrupted", "expired"):
            if not eligible(db, a["asset"], a["revision"], a["agent"]):
                with state:
                    state.execute("UPDATE attempts SET state='deferred',reason='eligibility_changed',finished=? WHERE asset=? AND revision=?",
                                  (time.time(), a["asset"], a["revision"]))
                continue
            if p["token"] and db.execute("SELECT 1 FROM render_source_buffers WHERE id=?",
                                         (p["token"],)).fetchone():
                if time.time() - a["queued"] > 3600:
                    pause(state, "cleanup_timeout")
                continue
            prior = state.execute("SELECT count FROM retries WHERE asset=? AND revision=?",
                                  (a["asset"], a["revision"])).fetchone()
            if prior and prior[0] >= 2:
                pause(state, "restart_retry_limit")
                return
            with state:
                state.execute("INSERT INTO retries VALUES(?,?,1) ON CONFLICT(asset,revision) DO UPDATE SET count=count+1",
                              (a["asset"], a["revision"]))
            try:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""UPDATE durable_pilot SET state='pending',token=NULL,expires=NULL
                  WHERE asset=? AND revision=? AND kind='local_queue' AND state IN ('interrupted','expired')""",
                           (a["asset"], a["revision"]))
                db.commit()
            except Exception:
                db.rollback()
                raise
        elif p["state"] not in ("pending", "claimed"):
            if p["state"] != "failed":
                pause(state, "unclassified_worker_failure")
                return
            # Only the authenticated native worker can attest a cloud requirement.
            # Unclassified export failures still count against qualification.
            if p["token"] and db.execute("SELECT 1 FROM render_source_buffers WHERE id=?",
                                         (p["token"],)).fetchone():
                if time.time() - a["queued"] > 3600:
                    pause(state, "cleanup_timeout")
                    return
                continue
            if (root / identity(a["asset"], a["revision"])).exists():
                pause(state, "unexpected_failed_output")
                return
            cloud = db.execute("""SELECT 1 FROM durable_local_outcomes
              WHERE token=? AND agent=? AND asset=? AND revision=? AND reason='cloud_only'
              AND observed>=?""", (p["token"], a["agent"], a["asset"], a["revision"], a["queued"])).fetchone()
            with state:
                state.execute("""UPDATE attempts SET state='deferred',reason=?,
                  finished=? WHERE asset=? AND revision=?""",
                              ("cloud_only_verified" if cloud else "local_export_unclassified",
                               time.time(), a["asset"], a["revision"]))
                if get(state, "paused") == "1" and get(state, "reason") == "unclassified_worker_failure":
                    put(state, "paused", 0)
                    put(state, "reason", "")
            # Stop if exports repeatedly fail without any verified progress.
            recent = state.execute("""SELECT state,reason FROM attempts WHERE finished IS NOT NULL
              AND (reason='local_export_unclassified' OR state IN ('verified','reused'))
              ORDER BY finished DESC LIMIT 100""").fetchall()
            if len(recent) == 100 and all(r["reason"] == "local_export_unclassified" for r in recent):
                pause(state, "sustained_local_export_failure")
                return
        elif time.time() - a["queued"] > 1800:
            pause(state, "worker_timeout")
            return


def requalify_one(db, state, root):
    """Retry legacy failures and recheck cloud-only sources under separate bounds."""
    since = float(get(state, "qualification_since"))
    if not since:
        return False
    last = state.execute("SELECT value FROM control WHERE key='recheck_empty_at'").fetchone()
    now = time.time()
    if last and now-float(last[0]) < 300:
        return False
    legacy_count = state.execute("""SELECT count(*) FROM attempt_history
      WHERE retried_at>=? AND reason='local_export_unclassified'""", (since,)).fetchone()[0]
    cloud_count = state.execute("""SELECT count(*) FROM attempt_history
      WHERE retried_at>=? AND reason='cloud_only_verified'""", (now-86400,)).fetchone()[0]
    rows = []
    # Prioritize the current qualification epoch. Older unclassified attempts
    # are revisited only after a week or with newer positive local evidence;
    # otherwise they would delay first-time preparation of other assets.
    hints = db.execute("""SELECT asset_id,revision,agent_id,observed FROM source_local_observations
      WHERE observed>? ORDER BY observed DESC LIMIT 256""", (now-86400,)).fetchall()
    if legacy_count < 512:
        rows.extend(state.execute("""SELECT * FROM attempts WHERE state='deferred'
          AND reason='local_export_unclassified' AND (finished>=? OR finished<?)
          ORDER BY finished DESC LIMIT 256""", (since, now-7*86400)).fetchall())
        for hint in hints:
            row = state.execute("""SELECT * FROM attempts WHERE asset=? AND revision=? AND agent=?
              AND state='deferred' AND reason='local_export_unclassified' AND finished<?""",
              tuple(hint)).fetchone()
            if row:
                rows.append(row)
    if cloud_count < 20:
        # Revisit a cloud-only source after a week or newer local evidence.
        rows.extend(state.execute("""SELECT * FROM attempts WHERE state='deferred'
          AND reason='cloud_only_verified' AND finished<? ORDER BY finished LIMIT 20""",
          (now-7*86400,)).fetchall())
        for hint in hints:
            row = state.execute("""SELECT * FROM attempts WHERE asset=? AND revision=? AND agent=?
              AND state='deferred' AND reason='cloud_only_verified' AND finished<?""",
              tuple(hint)).fetchone()
            if row:
                rows.append(row)
        # A newer explicit interaction can justify one earlier local-only
        # recheck. It never proves residency or permits a cloud download.
        demand = db.execute("""SELECT d.asset_id,d.revision,d.owner,d.updated
          FROM intelligence_demand d JOIN media_agents g ON g.id=d.owner AND g.revoked=0
          WHERE d.expires>? AND d.strength>=2
          ORDER BY d.strength DESC,d.updated DESC LIMIT 128""", (now,)).fetchall()
        for hint in demand:
            row = state.execute("""SELECT * FROM attempts WHERE asset=? AND revision=? AND agent=?
              AND state='deferred' AND reason='cloud_only_verified' AND finished<? AND finished<?""",
              (hint[0], hint[1], hint[2], hint[3], now-3600)).fetchone()
            if row:
                rows.append(row)
    for a in rows:
        asset, rev, agent = a["asset"], a["revision"], a["agent"]
        cloud_recheck = a["reason"] == "cloud_only_verified"
        if not eligible(db, asset, rev, agent):
            continue
        retry = state.execute("SELECT count FROM retries WHERE asset=? AND revision=?", (asset, rev)).fetchone()
        if not cloud_recheck and retry and retry[0] >= 2:
            continue
        p = db.execute("""SELECT state,kind,token FROM durable_pilot WHERE asset=? AND revision=?""",
                       (asset, rev)).fetchone()
        if not p or p["state"] != "failed" or p["kind"] != "local_queue":
            continue
        if (p["token"] and db.execute("SELECT 1 FROM render_source_buffers WHERE id=?", (p["token"],)).fetchone()
            or db.execute("SELECT 1 FROM acquisition_leases WHERE asset=? AND created>=?",
                          (asset, a["queued"])).fetchone()
            or (root / identity(asset, rev)).exists()):
            continue
        if storage(root, state)[2] < MAX_ITEM:
            pause(state, "storage_reserve")
            return True
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM durable_pilot WHERE state IN ('pending','claimed') LIMIT 1").fetchone():
                db.rollback()
                return False
            now = time.time()
            with state:
                state.execute("INSERT OR IGNORE INTO attempt_history VALUES(?,?,?,?,?,?,?,?)",
                              (asset, rev, a["queued"], a["finished"], a["state"], a["reason"], a["bytes"], now))
                if not cloud_recheck:
                    state.execute("INSERT INTO retries VALUES(?,?,1) ON CONFLICT(asset,revision) DO UPDATE SET count=count+1",
                                  (asset, rev))
                state.execute("""UPDATE attempts SET state='nominated',queued=?,finished=NULL,reason=NULL,bytes=0
                  WHERE asset=? AND revision=?""", (now, asset, rev))
            changed = db.execute("""UPDATE durable_pilot SET state='pending',token=NULL,expires=NULL
              WHERE asset=? AND revision=? AND kind='local_queue' AND state='failed'""", (asset, rev)).rowcount
            if changed != 1:
                raise ValueError("retry_ownership_changed")
            db.commit()
            with state:
                state.execute("UPDATE attempts SET state='queued' WHERE asset=? AND revision=?", (asset, rev))
            return True
        except Exception:
            db.rollback()
            raise
    with state:
        put(state, "recheck_empty_at", time.time())
    return False

def tick(db, state, root):
    check_schema(db)
    recover(db, state, root)
    if get(state, "paused") == "1":
        return
    if state.execute("SELECT 1 FROM attempts WHERE state IN ('nominated','queued')").fetchone():
        # Recover a crash between the local nomination and production insertion.
        a = state.execute("SELECT * FROM attempts WHERE state='nominated' LIMIT 1").fetchone()
        if not a:
            return
    else:
        since = float(get(state, "qualification_since"))
        if not since:
            pause(state, "qualification_required")
            return
        verified = state.execute("""SELECT count(*) FROM attempts
          WHERE state='verified' AND finished>=?""", (since,)).fetchone()[0]
        examined = state.execute("""SELECT count(*) FROM attempts
          WHERE state IN ('verified','deferred') AND finished>=?
          AND coalesce(reason,'')!='cloud_only_verified'""", (since,)).fetchone()[0]
        stage = int(get(state, "stage"))
        if stage < len(STAGES):
            target = STAGES[stage]
            if examined >= max(20, 3*target) and (verified < target or verified/max(1, examined) < .9):
                pause(state, "qualification_failure_rate")
                return
            if verified >= target and verified/max(1, examined) >= .9:
                with state:
                    used, _, _ = storage(root, state)
                    state.execute("INSERT OR REPLACE INTO gates VALUES(?,?,?,?,?)",
                                  (target, time.time(), verified, examined, used))
                    put(state, "stage", stage + 1)
        if db.execute("SELECT 1 FROM durable_pilot WHERE state IN ('pending','claimed') LIMIT 1").fetchone():
            return
        if db.execute("SELECT 1 FROM render_source_buffers WHERE owner LIKE 'durable:%' LIMIT 1").fetchone():
            return
        if requalify_one(db, state, root):
            return
        item = candidate(db, state)
        if item is None:
            return
        lane, rowid, asset, revision, agent = item
        if not ID.fullmatch(asset):
            return
        try:
            size = manifest(root, asset, revision)
        except FileNotFoundError:
            size = None
        except (OSError, ValueError, KeyError):
            pause(state, "existing_integrity_failure")
            return
        if size is not None:
            with state:
                state.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?,'reused',?,?,?,NULL)",
                              (asset, revision, agent, time.time(), time.time(), size))
                record_readiness(state, root, asset, revision, size)
                advance_candidate(state, lane, rowid)
            return
        prior = db.execute("SELECT state FROM durable_pilot WHERE asset=? AND revision=?",
                           (asset, revision)).fetchone()
        if prior:
            with state:
                state.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?,'deferred',?,?,0,'prior_attempt')",
                              (asset, revision, agent, time.time(), time.time()))
                advance_candidate(state, lane, rowid)
            return
        used, free, available = storage(root, state)
        if available < MAX_ITEM:
            pause(state, "storage_reserve")
            return
        with state:
            state.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?,'nominated',?,NULL,0,NULL)",
                          (asset, revision, agent, time.time()))
            advance_candidate(state, lane, rowid)
        a = state.execute("SELECT * FROM attempts WHERE asset=? AND revision=?", (asset, revision)).fetchone()
    asset, revision, agent = a["asset"], a["revision"], a["agent"]
    try:
        db.execute("BEGIN IMMEDIATE")
        if not eligible(db, asset, revision, agent):
            db.rollback()
            with state:
                state.execute("UPDATE attempts SET state='deferred',reason='eligibility_changed',finished=? WHERE asset=? AND revision=?",
                              (time.time(), asset, revision))
            return
        if db.execute("SELECT 1 FROM durable_pilot WHERE state IN ('pending','claimed') LIMIT 1").fetchone():
            db.rollback()
            return
        if db.execute("SELECT 1 FROM acquisition_leases WHERE asset=? AND created>=? LIMIT 1",
                      (asset, a["queued"])).fetchone():
            db.rollback()
            pause(state, "source_acquisition_observed")
            return
        db.execute("INSERT OR IGNORE INTO durable_pilot(asset,revision,state,agent,kind) VALUES(?,?,'pending',?,'local_queue')",
                   (asset, revision, agent))
        db.commit()
    except Exception:
        db.rollback()
        raise
    with state:
        state.execute("UPDATE attempts SET state='queued' WHERE asset=? AND revision=?", (asset, revision))


def budget_scenarios(db, now=None):
    """Conservative read-only scenarios; never issue or change a lease."""
    now = time.time() if now is None else now
    row = db.execute("SELECT payload FROM acquisition_policy WHERE id=1").fetchone()
    if not row:
        return {"available": False}
    policy = json.loads(row[0])
    ceiling = policy["daily_source_bytes"]
    rows = db.execute("""SELECT purpose,
      CASE WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind='unknown') THEN reserved
      WHEN EXISTS (SELECT 1 FROM acquisition_measurements m WHERE m.acquisition=acquisition_leases.id AND m.kind IN ('pre_transfer','partial')) THEN actual
      WHEN state='unused' THEN 0 WHEN actual>0 THEN actual ELSE reserved END
      FROM acquisition_leases WHERE created>?""", (now-86400,)).fetchall()
    total = sum(r[1] for r in rows)
    background = sum(r[1] for r in rows if r[0] not in ("interactive_preview", "native_render"))
    protected, safety = ceiling * 4 // 10, ceiling // 10
    maximum = max(0, ceiling-protected-safety)
    return {"available": True, "rolling_seconds": 86400, "ceiling_bytes": ceiling,
            "accounted_bytes": total, "background_accounted_bytes": background,
            "interactive_protected_bytes": protected, "safety_bytes": safety,
            "scenarios": [{"requested_gib": n, "policy_feasible": n*GIB <= maximum,
              "remaining_bytes": max(0, min(n*GIB-background, ceiling-total-protected-safety))}
              for n in (2, 5, 10, 15)], "acquisition_enabled_by_probe": False}


def plan_cloud(db, state, root, now=None, *, force=False, limit=128):
    """Persist a bounded dry-run queue; never call PhotoKit or create a lease."""
    if not 1 <= limit <= 256:
        raise ValueError("invalid_cloud_plan_batch")
    now = time.time() if now is None else now
    if get(state, "paused") == "1" or (not force and now < float(get(state, "cloud_next_scan"))):
        return 0
    cursor = int(get(state, "cloud_cursor"))
    rows = state.execute("""SELECT rowid,asset,revision,agent,finished FROM attempts
        WHERE rowid>? AND state='deferred' AND reason='cloud_only_verified'
        ORDER BY rowid LIMIT ?""", (cursor, limit)).fetchall()
    updates = []
    for rowid, asset, revision, agent, finished in rows:
        status, priority = "awaiting_authorization", 0
        if not eligible(db, asset, revision, agent):
            status = "ineligible"
        else:
            demand = db.execute("""SELECT max(strength) FROM intelligence_demand
                WHERE asset_id=? AND revision=? AND owner=? AND expires>?""",
                (asset, revision, agent, now)).fetchone()[0]
            priority = int(demand or 0)
            newer_local = db.execute("""SELECT 1 FROM source_local_observations
                WHERE asset_id=? AND revision=? AND agent_id=? AND observed>? LIMIT 1""",
                (asset, revision, agent, finished or 0)).fetchone()
            folder = root / identity(asset, revision)
            if folder.is_dir() and not folder.is_symlink() and (folder / "manifest.json").is_file():
                status = "representation_check"
            elif newer_local:
                status = "local_recheck"
        updates.append((asset, revision, agent, status, priority, now, now))
    with state:
        state.executemany("""INSERT INTO cloud_plan VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(asset,revision) DO UPDATE SET agent=excluded.agent,
            state=excluded.state,priority=excluded.priority,checked=excluded.checked""", updates)
        put(state, "cloud_cursor", rows[-1][0] if rows else 0)
        put(state, "cloud_next_scan", now + (60 if rows else 21600))
    return len(rows)


def report(state):
    counts = dict(state.execute("SELECT state,count(*) FROM attempts GROUP BY state").fetchall())
    started = float(get(state, "started"))
    total = state.execute("SELECT coalesce(sum(bytes),0) FROM attempts WHERE state='verified'").fetchone()[0]
    return {"qualification_since": float(get(state, "qualification_since")),
            "qualified_verified": (state.execute("SELECT count(*) FROM attempts WHERE state='verified' AND finished>=?",
                                                (float(get(state, "qualification_since")),)).fetchone()[0]
                                   if float(get(state, "qualification_since")) else 0),
            "paused": get(state, "paused") == "1", "reason": get(state, "reason") if
            state.execute("SELECT 1 FROM control WHERE key='reason'").fetchone() else None,
            "qualified_stages": list(STAGES[:int(get(state, "stage"))]), "counts": counts,
            "direct_mcp_eligible": state.execute("SELECT coalesce(sum(direct),0) FROM readiness").fetchone()[0],
            "gate_evidence": [dict(r) for r in state.execute("SELECT * FROM gates ORDER BY stage")],
            "cloud_plan": {"mode": "dry_run_only",
                "states": dict(state.execute("SELECT state,count(*) FROM cloud_plan GROUP BY state").fetchall()),
                "next_scan_at": float(get(state, "cloud_next_scan")),
                "acquisition_enabled": False},
            "verified_bytes": total, "elapsed_seconds": round(time.time()-started, 1) if started else 0,
            "verified_per_hour": round(counts.get("verified", 0)*3600/max(1,time.time()-started), 2) if started else 0}


def database_contention(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    return isinstance(exc, sqlite3.OperationalError) and code is not None and (code & 255) in (
        sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def recover_controller_fault(db, state, root):
    """Reopen only a previously nominated job after a successful admission preflight."""
    if get(state, "paused") != "1" or get(state, "reason") != "controller_fault":
        raise SystemExit("No controller fault to recover")
    detail = state.execute("SELECT value FROM control WHERE key='fault_detail'").fetchone()
    if detail and detail[0] not in ("sqlite_busy", "sqlite_locked"):
        raise SystemExit("Controller fault requires separate diagnosis")
    rows = state.execute("SELECT * FROM attempts WHERE state IN ('nominated','queued')").fetchall()
    if len(rows) != 1 or rows[0]["state"] != "nominated":
        raise SystemExit("Recovery requires exactly one unqueued nomination")
    a = rows[0]
    key = hashlib.sha256(json.dumps([a["asset"], a["revision"]]).encode()).hexdigest()
    prior = state.execute("SELECT value FROM control WHERE key='fault_recovered_nomination'").fetchone()
    if prior and prior[0] == key:
        raise SystemExit("This nomination already used its recovery attempt")
    check_schema(db)
    if storage(root, state)[2] < MAX_ITEM:
        raise SystemExit("Storage admission blocked")
    db.execute("BEGIN IMMEDIATE")
    try:
        if (not eligible(db, a["asset"], a["revision"], a["agent"])
            or db.execute("SELECT 1 FROM durable_pilot WHERE asset=? AND revision=?",
                          (a["asset"], a["revision"])).fetchone()
            or db.execute("SELECT 1 FROM durable_pilot WHERE state IN ('pending','claimed') LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM render_source_buffers WHERE owner LIKE 'durable:%' LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM acquisition_leases WHERE asset=? AND created>=? LIMIT 1",
                          (a["asset"], a["queued"])).fetchone()):
            raise SystemExit("Recovery admission blocked")
    finally:
        db.rollback()
    with state:
        put(state, "fault_recovered_nomination", key)
        put(state, "fault_recovery_at", time.time())
        put(state, "paused", 0)
        put(state, "reason", "")


def verify_worker_artifact(expected):
    # Verify the release artifact before opening or mutating any state.
    if expected is not None:
        actual = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        if not re.fullmatch(r"[0-9a-f]{64}", expected) or actual != expected:
            raise SystemExit("Worker artifact checksum mismatch")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "run", "status", "pause", "resume", "qualify", "recover-fault", "plan-cloud"))
    parser.add_argument("--catalog", type=Path, default=Path("/catalog/inventory.sqlite3"))
    parser.add_argument("--root", type=Path, default=Path("/durable"))
    parser.add_argument("--state", type=Path, default=Path("/state"))
    parser.add_argument("--expected-worker-sha256")
    args = parser.parse_args()
    verify_worker_artifact(args.expected_worker_sha256)
    stopping = threading.Event()
    if args.action == "run":
        signal.signal(signal.SIGTERM, lambda *_: stopping.set())
        signal.signal(signal.SIGINT, lambda *_: stopping.set())
    state = state_db(args.state)
    if args.action == "check":
        db = connect(args.catalog, readonly=True)
        check_schema(db)
        used, free, available = storage(args.root, state)
        hints = db.execute("""SELECT count(DISTINCT o.asset_id) FROM source_local_observations o
          JOIN native_assets n ON n.asset_id=o.asset_id AND n.agent_id=o.agent_id
          WHERE json_extract(n.payload,'$.media_type')='video'""").fetchone()[0]
        print(json.dumps({"schema_compatible": True, "local_video_hints": hints,
          "active_agents": db.execute("SELECT count(*) FROM media_agents WHERE revoked=0").fetchone()[0],
          "other_active_jobs": db.execute("SELECT count(*) FROM durable_pilot WHERE state IN ('pending','claimed')").fetchone()[0],
          "durable_used_bytes": used, "free_bytes": free, "available_bytes": available,
          "ffmpeg_available": bool(shutil.which("ffmpeg")),
          "budget_simulation": budget_scenarios(db)}, sort_keys=True))
        db.close()
        return
    if args.action == "recover-fault":
        db = connect(args.catalog)
        try:
            recover_controller_fault(db, state, args.root)
        finally:
            db.close()
        return
    if args.action == "status":
        print(json.dumps(report(state), sort_keys=True))
        return
    if args.action == "plan-cloud":
        db = connect(args.catalog, readonly=True)
        try:
            check_schema(db)
            print(json.dumps({"planned": plan_cloud(db, state, args.root, force=True),
                              "mode": "dry_run_only"}))
        finally:
            db.close()
        return
    if args.action == "pause":
        pause(state, "owner_pause")
        return
    if args.action == "qualify":
        # Start one new qualification epoch without erasing earlier attempts or gates.
        if (get(state, "paused") != "1" or get(state, "reason") != "owner_pause"
            or float(get(state, "qualification_since")) or int(get(state, "stage"))
            or state.execute("SELECT 1 FROM gates LIMIT 1").fetchone()):
            raise SystemExit("Qualification already started or controller is not safely paused")
        db = connect(args.catalog, readonly=True)
        check_schema(db)
        if (db.execute("SELECT 1 FROM durable_pilot WHERE state IN ('pending','claimed') LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM render_source_buffers WHERE owner LIKE 'durable:%' LIMIT 1").fetchone()
            or storage(args.root, state)[2] < MAX_ITEM):
            raise SystemExit("Qualification admission blocked")
        db.close()
        with state:
            put(state, "qualification_since", time.time())
            put(state, "paused", 0)
            put(state, "reason", "")
        return
    if args.action == "resume":
        if get(state, "paused") == "1" and report(state)["reason"] != "owner_pause":
            raise SystemExit("Resolve the recorded fault before resuming")
        with state:
            put(state, "paused", 0)
            put(state, "reason", "")
        return
    lock = (args.state / "owner.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    db = connect(args.catalog)
    check_schema(db)
    for row in db.execute("SELECT asset,revision FROM durable_pilot WHERE kind='local_queue'"):
        if not state.execute("SELECT 1 FROM attempts WHERE asset=? AND revision=?", tuple(row)).fetchone():
            raise SystemExit("Existing local queue has a different owner")
    with db:
        install_scope_guards(db)
    with state:
        if float(get(state, "started")) == 0:
            put(state, "started", time.time())
        if float(get(state, "audit_at")) == 0:
            put(state, "audit_at", time.time())
    busy_retries = 0
    try:
        while not stopping.is_set():
            try:
                tick(db, state, args.root)
                # Optional planning must not stop local preparation.
                try:
                    plan_cloud(db, state, args.root)
                except sqlite3.Error:
                    state.rollback()
                    with state:
                        put(state, "cloud_next_scan", time.time() + 60)
                busy_retries = 0
            except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
                db.rollback()
                state.rollback()
                if database_contention(exc) and busy_retries < 4:
                    busy_retries += 1
                    stopping.wait(2 ** (busy_retries - 1))
                    continue
                code = getattr(exc, "sqlite_errorcode", 0) or 0
                detail = ("sqlite_busy" if code & 255 == sqlite3.SQLITE_BUSY else
                          "sqlite_locked" if code & 255 == sqlite3.SQLITE_LOCKED else
                          type(exc).__name__)
                with state:
                    put(state, "fault_detail", detail)
                    put(state, "fault_at", time.time())
                pause(state, "controller_fault")
            stopping.wait(5)
    finally:
        db.close()
        state.close()
        lock.close()


if __name__ == "__main__":
    main()
