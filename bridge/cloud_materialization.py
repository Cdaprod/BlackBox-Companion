"""Scoped, revocable cloud materialization on the existing durable worker.

The ledger measures bytes delivered to Companion, not PhotoKit's opaque wire
traffic. Only a prior complete acquisition of the same current revision may
supply a size estimate. Reserve the existing maximum, never the proxy size.
"""
import hashlib
import json
import os
import time

from fastapi import HTTPException
try:from . import unknown_pilot_qualification as representative
except ImportError:import unknown_pilot_qualification as representative

GIB = 1024 ** 3
WINDOW = 86400
BACKGROUND = 5 * GIB
HEADROOM = 15 * GIB
PURPOSE = "background_materialization"
STAGES = (1, 3, 10)
UNKNOWN_LIMIT = 512 * 1024**2
UNKNOWN_ALLOCATION = GIB

SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_materialization_control(
 id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL,
 epoch INTEGER NOT NULL, stage INTEGER NOT NULL, updated REAL NOT NULL);
INSERT OR IGNORE INTO cloud_materialization_control VALUES(1,0,0,0,0);
CREATE TABLE IF NOT EXISTS cloud_materialization_jobs(
 asset TEXT NOT NULL, revision TEXT NOT NULL, owner TEXT NOT NULL,
 token TEXT NOT NULL, lease TEXT NOT NULL, expected INTEGER NOT NULL,
 state TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
 PRIMARY KEY(asset,revision));
CREATE INDEX IF NOT EXISTS cloud_materialization_state ON cloud_materialization_jobs(state);
CREATE INDEX IF NOT EXISTS cloud_local_outcome_identity ON durable_local_outcomes(asset,revision,agent,reason);
CREATE TABLE IF NOT EXISTS cloud_materialization_starts(lease TEXT PRIMARY KEY, started REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cloud_materialization_history(lease TEXT PRIMARY KEY, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unknown_size_pilot_control(
 id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL, epoch INTEGER NOT NULL,
 target_asset TEXT, target_revision TEXT, stop_reason TEXT);
INSERT OR IGNORE INTO unknown_size_pilot_control VALUES(1,0,0,NULL,NULL,NULL);
CREATE TABLE IF NOT EXISTS unknown_size_pilot_jobs(
 lease TEXT PRIMARY KEY, asset TEXT NOT NULL, revision TEXT NOT NULL,
 limit_bytes INTEGER NOT NULL, observed INTEGER NOT NULL DEFAULT 0,
 UNIQUE(asset,revision));
CREATE TABLE IF NOT EXISTS unknown_size_pilot_gates(
 stage INTEGER PRIMARY KEY, evidence TEXT NOT NULL, verified_at REAL NOT NULL);
"""


class CloudMaterialization:
    def __init__(self, store):
        self.store = store
        self.r = store.r
        self._evidence_cache = None
        with self.r.db() as db:
            db.executescript(SCHEMA)
            representative.install(db)

    @property
    def broker(self):
        return self.r.native.acquisition

    def control(self, db):
        return db.execute("SELECT enabled,epoch,stage FROM cloud_materialization_control WHERE id=1").fetchone()

    def configure(self, enabled, epoch, confirmed):
        if type(enabled) is not bool or type(epoch) is not int or confirmed is not True:
            raise ValueError("Explicit scoped authorization required")
        with self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            policy = self.broker.read(db)
            if policy["epoch"] != epoch or self.r.native.maintenance:
                raise ValueError("Policy changed or maintenance active")
            if enabled and (not policy["policy"]["enabled"] or policy["policy"]["daily_source_bytes"] != 20*GIB
                            or policy["policy"]["max_concurrent"] != 1):
                raise ValueError("Unexpected retrieval policy")
            db.execute("UPDATE cloud_materialization_control SET enabled=?,epoch=?,updated=? WHERE id=1",
                       (int(enabled), epoch, time.time()))
        return self.status()

    def configure_unknown(self, epoch, confirmed, target_asset=None, target_revision=None, enabled=True):
        """Authorize one fixed pilot; never reset its history or enlarge its limits."""
        import re
        if type(epoch) is not int or confirmed is not True or type(enabled) is not bool:
            raise ValueError("Explicit scoped authorization required")
        if enabled and (not isinstance(target_asset, str) or not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{64})", target_asset)
                        or not isinstance(target_revision, str) or not 0 < len(target_revision) <= 200):
            raise ValueError("A current target identity is required")
        with self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            policy = self.broker.read(db)
            control = db.execute("SELECT enabled,epoch,stop_reason FROM unknown_size_pilot_control WHERE id=1").fetchone()
            if epoch != policy["epoch"] or self.r.native.maintenance:
                raise ValueError("Policy changed or maintenance active")
            if not enabled:
                db.execute("UPDATE unknown_size_pilot_control SET enabled=0,stop_reason='owner_paused' WHERE id=1")
                db.execute("UPDATE acquisition_leases SET state='revoked' WHERE id IN (SELECT lease FROM unknown_size_pilot_jobs) AND state='active'")
            else:
                if (not self.control(db)[0] or self.control(db)[1] != epoch or not policy["policy"]["enabled"]
                        or policy["policy"]["daily_source_bytes"] != 20*GIB
                        or policy["policy"]["max_concurrent"] != 1 or control[0] or control[2]
                        or db.execute("SELECT 1 FROM unknown_size_pilot_jobs LIMIT 1").fetchone()):
                    raise ValueError("Pilot already used or existing policy is not eligible")
                if not db.execute("SELECT 1 FROM media_assets WHERE id=? AND revision=?", (target_asset,target_revision)).fetchone():
                    raise ValueError("Target revision changed")
                db.execute("UPDATE unknown_size_pilot_control SET enabled=1,epoch=?,target_asset=?,target_revision=?,stop_reason=NULL WHERE id=1",
                           (epoch,target_asset,target_revision))
        return self.status()

    def resume_unknown_after_timeout(self, epoch, confirmed):
        """Permit one distinct attempt after the initial 90-second zero-byte timeout.

        Never retry that source or erase its full reservation. This recovery
        cannot follow an overshoot, another failure, or a policy change.
        """
        if type(epoch) is not int or confirmed is not True:
            raise ValueError("Explicit scoped authorization required")
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            policy=self.broker.read(db)
            control=db.execute("SELECT enabled,epoch,stop_reason FROM unknown_size_pilot_control WHERE id=1").fetchone()
            rows=db.execute("""SELECT u.asset,u.observed,l.reserved,j.state,j.updated-s.started
                FROM unknown_size_pilot_jobs u JOIN cloud_materialization_jobs j ON j.lease=u.lease
                JOIN acquisition_leases l ON l.id=u.lease JOIN cloud_materialization_starts s ON s.lease=u.lease""").fetchall()
            if (epoch!=policy["epoch"] or control[1]!=epoch or control[0] or
                    control[2]!="interrupted_or_failed" or self.r.native.maintenance or
                    not self.control(db)[0] or self.control(db)[1]!=epoch or
                    not policy["policy"]["enabled"] or policy["policy"]["daily_source_bytes"]!=20*GIB or
                    policy["policy"]["max_concurrent"]!=1 or len(rows)!=1 or
                    rows[0][1]!=0 or rows[0][2]!=UNKNOWN_LIMIT or rows[0][3]!="failed" or
                    not 89<=rows[0][4]<=100 or self.unknown_status(db,time.time())["accounted_bytes"]!=UNKNOWN_LIMIT):
                raise ValueError("Initial timeout is not eligible for a distinct recovery attempt")
            candidates=db.execute("""SELECT a.id,a.revision FROM media_assets a
                JOIN native_assets n ON n.asset_id=a.id JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                LEFT JOIN asset_scopes s ON s.asset_id=a.id
                WHERE a.source='apple_photos' AND json_extract(n.payload,'$.revision')=a.revision
                  AND json_extract(n.payload,'$.media_type')='video' AND json_extract(n.payload,'$.duration')>0
                  AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
                  AND EXISTS(SELECT 1 FROM durable_local_outcomes o WHERE o.asset=a.id
                    AND o.revision=a.revision AND o.agent=n.agent_id AND o.reason='cloud_only')
                  AND NOT EXISTS(SELECT 1 FROM acquisition_leases l WHERE l.asset=a.id AND l.revision=a.revision)
                  AND NOT EXISTS(SELECT 1 FROM cloud_materialization_jobs j WHERE j.asset=a.id AND j.revision=a.revision)
                  AND NOT EXISTS(SELECT 1 FROM durable_pilot p WHERE p.asset=a.id AND p.revision=a.revision
                    AND (p.kind!='local_queue' OR p.state NOT IN ('failed','expired','interrupted','source_unavailable')))
                ORDER BY json_extract(n.payload,'$.duration'),a.id LIMIT 128""").fetchall()
            try:from .durable_representations import identity
            except ImportError:from durable_representations import identity
            target=next(((a,r) for a,r in candidates if a!=rows[0][0]
                         and not (self.store.root/identity(a,r)).exists()
                         and self.r.native.retrieval.can_access(a,"personal_mcp")),None)
            if not target:raise ValueError("No distinct eligible recovery target")
            db.execute("""UPDATE unknown_size_pilot_control SET enabled=1,target_asset=?,target_revision=?,
                stop_reason=NULL WHERE id=1""",target)
        return self.status()

    def resume_representative(self, epoch, confirmed):
        if type(epoch) is not int or confirmed is not True:
            raise ValueError("Explicit scoped authorization required")
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            policy=self.broker.read(db)
            control=db.execute("SELECT enabled,epoch,stop_reason FROM unknown_size_pilot_control WHERE id=1").fetchone()
            gates=[r[0] for r in db.execute("SELECT stage FROM unknown_size_pilot_gates ORDER BY stage")]
            active=db.execute("""SELECT 1 FROM unknown_size_pilot_jobs u JOIN acquisition_leases l
                ON l.id=u.lease WHERE l.state IN ('active','retained') LIMIT 1""").fetchone()
            if (epoch!=policy["epoch"] or tuple(control)!=(0,epoch,"owner_paused") or gates!=[1] or active
                or self.r.native.maintenance or not self.control(db)[0] or self.control(db)[1]!=epoch
                or not policy["policy"]["enabled"] or policy["policy"]["daily_source_bytes"]!=20*GIB
                or policy["policy"]["max_concurrent"]!=1 or representative.enabled(db)):
                raise ValueError("Representative pilot cannot resume in this state")
            db.execute("UPDATE unknown_pilot_qualification_policy SET version=2 WHERE id=1")
            db.execute("UPDATE unknown_size_pilot_control SET enabled=1,stop_reason=NULL WHERE id=1")
        return self.status()

    def qualify_representative(self, stage, evidence):
        try:from .durable_representations import identity
        except ImportError:from durable_representations import identity
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            gates=[r[0] for r in db.execute("SELECT stage FROM unknown_size_pilot_gates ORDER BY stage")]
            if stage not in (3,10) or gates!=([1] if stage==3 else [1,3]):
                raise ValueError("Representative gates must be recorded in order")
            saved=representative.qualify(db,stage,evidence,self.store.root,identity)
            db.execute("INSERT INTO unknown_size_pilot_gates VALUES(?,?,?)",(stage,json.dumps(saved),time.time()))
            if stage==10:
                db.execute("UPDATE unknown_size_pilot_control SET enabled=0,stop_reason='qualification_complete' WHERE id=1")
        return self.status()

    def unknown_status(self, db, now):
        control=db.execute("SELECT enabled,epoch,stop_reason FROM unknown_size_pilot_control WHERE id=1").fetchone()
        used=db.execute("""SELECT coalesce(sum(CASE WHEN m.kind='unknown' THEN max(l.reserved,u.observed)
            WHEN l.state='unused' THEN 0 WHEN l.actual>0 THEN l.actual ELSE l.reserved END),0)
            FROM unknown_size_pilot_jobs u JOIN acquisition_leases l ON l.id=u.lease
            LEFT JOIN acquisition_measurements m ON m.acquisition=l.id WHERE l.created>?""", (now-WINDOW,)).fetchone()[0]
        counts=dict(db.execute("""SELECT j.state,count(*) FROM unknown_size_pilot_jobs u
            JOIN cloud_materialization_jobs j ON j.lease=u.lease GROUP BY j.state"""))
        verified=counts.get("verified",0)
        return {"enabled":bool(control[0] and control[1]==self.broker.read(db)["epoch"]),
                "stop_reason":control[2],"allocation_bytes":UNKNOWN_ALLOCATION,"limit_bytes":UNKNOWN_LIMIT,
                "accounted_bytes":used,"remaining_bytes":max(0,UNKNOWN_ALLOCATION-used),
                "jobs":counts,"verified":verified,"stage":sum(verified>=n for n in STAGES),
                "qualified_gates":[r[0] for r in db.execute("SELECT stage FROM unknown_size_pilot_gates ORDER BY stage")],
                "network_wire_bytes":None, **({"representative":representative.status(db,self.store.root)} if representative.enabled(db) else {})}

    def qualify_unknown(self, stage, evidence):
        """Record authenticated desktop playback probe receipts before advancing."""
        with self.r.db() as db:
            v2=representative.enabled(db)
        if v2:return self.qualify_representative(stage,evidence)
        import math
        if type(stage) is not int or stage not in STAGES or not isinstance(evidence,list) or len(evidence)!=stage:
            raise ValueError("Invalid qualification stage")
        for e in evidence:
            if (not isinstance(e,dict) or set(e)!={"digest","first_ms","seek_ms","replay_ms","source_leases_before","source_leases_after"}
                or not isinstance(e["digest"],str) or len(e["digest"])!=64
                or any(type(e[k]) not in (int,float) or not math.isfinite(e[k]) or e[k]<0 for k in ("first_ms","seek_ms","replay_ms"))
                or type(e["source_leases_before"]) is not int or e["source_leases_before"]<0
                or e["source_leases_before"]!=e["source_leases_after"]):
                raise ValueError("Invalid playback qualification evidence")
        try:from .durable_representations import identity
        except ImportError:from durable_representations import identity
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            previous=[n for n in STAGES if n<stage]
            gates={r[0] for r in db.execute("SELECT stage FROM unknown_size_pilot_gates")}
            if stage in gates or any(n not in gates for n in previous):
                raise ValueError("Qualification gates must be recorded in order")
            rows=db.execute("""SELECT j.asset,j.revision,j.token FROM unknown_size_pilot_jobs u
                JOIN cloud_materialization_jobs j ON j.lease=u.lease WHERE j.state='verified'
                ORDER BY j.updated,j.token LIMIT ?""",(stage,)).fetchall()
            expected=[]
            for asset,revision,token in rows:
                manifest=self.store.root/identity(asset,revision)/"manifest.json"
                if manifest.is_symlink():raise ValueError("Invalid manifest")
                m=json.loads(manifest.read_bytes())
                if m.get("cloud_job")!=token or m.get("asset")!=asset or m.get("revision")!=revision:
                    raise ValueError("Qualification manifest changed")
                expected.append(m["digest"])
            if len(expected)!=stage or sorted(expected)!=sorted(e["digest"] for e in evidence):
                raise ValueError("Qualification does not match verified publications")
            db.execute("INSERT INTO unknown_size_pilot_gates VALUES(?,?,?)",(stage,json.dumps(evidence),time.time()))
            if stage==STAGES[-1]:
                db.execute("UPDATE unknown_size_pilot_control SET enabled=0,stop_reason='qualification_complete' WHERE id=1 AND stop_reason='awaiting_final_qualification'")
        return self.status()

    def finish_unknown(self, db, owner, lease, actual, state, measurement):
        """Handle native receipts for the fixed pilot, including callback overshoot."""
        row=db.execute("""SELECT l.reserved,l.state,l.actual,u.limit_bytes,j.state FROM acquisition_leases l
            JOIN unknown_size_pilot_jobs u ON u.lease=l.id JOIN cloud_materialization_jobs j ON j.lease=l.id
            WHERE l.id=? AND l.owner=?""",(lease,owner)).fetchone()
        if not row or type(actual) is not int or not 0<=actual<=2**63-1:
            raise ValueError("Invalid pilot receipt")
        reserved,old,prior,limit,job_state=row
        if state=='retained':
            if old!='active' or not 0<actual<limit or not self.broker.active_in(db,owner,lease):
                raise ValueError("Invalid pilot source receipt")
            db.execute("UPDATE acquisition_leases SET actual=?,state='retained',expires=? WHERE id=?",(actual,time.time()+900,lease))
        elif state=='completed':
            if old!='retained' or not 0<actual<limit or actual!=prior:
                raise ValueError("Pilot completion requires retained source")
            db.execute("UPDATE acquisition_leases SET state='completed' WHERE id=?",(lease,))
        elif state in ('failed','cancelled'):
            # A callback can exceed the threshold before cancellation takes effect.
            # Charge at least the full reservation and any observed overshoot.
            if old in ('failed','cancelled'):
                # A late receipt may reveal overshoot after crash recovery.
                observed=max(actual,prior)
                db.execute("UPDATE unknown_size_pilot_jobs SET observed=max(observed,?) WHERE lease=?",(observed,lease))
                db.execute("UPDATE acquisition_leases SET reserved=max(reserved,?) WHERE id=?",(observed,lease))
                db.execute("UPDATE acquisition_measurements SET observed=max(observed,?) WHERE acquisition=?",(observed,lease))
                total,bg=self.accounting(db,time.time())
                if total>20*GIB-HEADROOM or bg>BACKGROUND or self.unknown_status(db,time.time())["accounted_bytes"]>UNKNOWN_ALLOCATION:
                    db.execute("UPDATE cloud_materialization_control SET enabled=0 WHERE id=1")
                return {"recorded":True,"state":old}
            if old in ('completed','unused'):
                return {"recorded":False,"state":old}
            observed=max(actual,prior)
            db.execute("UPDATE unknown_size_pilot_jobs SET observed=max(observed,?) WHERE lease=?",(observed,lease))
            db.execute("UPDATE acquisition_leases SET reserved=max(reserved,?),actual=0,state=? WHERE id=?",(observed,state,lease))
            db.execute("INSERT OR REPLACE INTO acquisition_measurements VALUES(?,'unknown',?,?)",(lease,observed,time.time()))
            reason='received_limit' if observed>=limit else 'interrupted_or_failed'
            # Permit at most one observed timeout recovery on a different source.
            # The failed reservation remains charged and the source cannot be retried.
            sample=db.execute("SELECT observation FROM unknown_pilot_samples WHERE lease=?",(lease,)).fetchone()
            timed_out=bool(representative.enabled(db) and state=="failed" and observed<limit
                and sample and sample[0] and json.loads(sample[0]).get("outcome")=="timeout")
            timeout_count=0
            if timed_out:
                timeout_count=sum(json.loads(r[0]).get("outcome")=="timeout" for r in db.execute(
                    "SELECT observation FROM unknown_pilot_samples WHERE observation IS NOT NULL"))
            if not (timed_out and timeout_count==1):
                db.execute("UPDATE unknown_size_pilot_control SET enabled=0,stop_reason=? WHERE id=1",(reason,))
            db.execute("UPDATE cloud_materialization_jobs SET state='failed',updated=? WHERE lease=? AND state IN ('claimed','preempting','staged')",(time.time(),lease))
            total,bg=self.accounting(db,time.time())
            if total>20*GIB-HEADROOM or bg>BACKGROUND or self.unknown_status(db,time.time())["accounted_bytes"]>UNKNOWN_ALLOCATION:
                db.execute("UPDATE cloud_materialization_control SET enabled=0 WHERE id=1")
        else:
            raise ValueError("Invalid pilot receipt state")
        if state in ('retained','completed'):
            db.execute("UPDATE unknown_size_pilot_jobs SET observed=max(observed,?) WHERE lease=?",(actual,lease))
        return {"recorded":True}

    def valid(self, db, owner, lease):
        c = self.control(db)
        if not c[0] or c[1] != self.broker.read(db)["epoch"] or self.r.native.maintenance:
            return False
        unknown=db.execute("SELECT 1 FROM unknown_size_pilot_jobs WHERE lease=?",(lease,)).fetchone()
        if unknown:
            u=db.execute("SELECT enabled,epoch FROM unknown_size_pilot_control WHERE id=1").fetchone()
            if not u[0] or u[1]!=self.broker.read(db)["epoch"]:
                return False
        return bool(db.execute("""SELECT 1 FROM cloud_materialization_jobs j
            JOIN durable_pilot p ON p.token=j.token AND p.asset=j.asset AND p.revision=j.revision
            WHERE j.owner=? AND j.lease=? AND j.state='claimed' AND p.state='claimed'
            AND p.expires>?""", (owner, lease, time.time())).fetchone())

    @staticmethod
    def accounting(db, now):
        rows = db.execute("""SELECT l.created,l.purpose,
          CASE WHEN m.kind='unknown' THEN l.reserved
               WHEN m.kind IN ('pre_transfer','partial') THEN l.actual
               WHEN l.state='unused' THEN 0 WHEN l.actual>0 THEN l.actual ELSE l.reserved END
          FROM acquisition_leases l LEFT JOIN acquisition_measurements m ON m.acquisition=l.id
          WHERE l.created>?""", (now-WINDOW,)).fetchall()
        return sum(r[2] for r in rows), sum(r[2] for r in rows if r[1] == PURPOSE)

    @staticmethod
    def source_evidence(db, cap):
        """Classify observed cloud candidates without acquiring any source.

        These are revision-bound evidence counts, not admission grants. The
        worker rechecks authorization, capacity and the ledger before claiming.
        """
        row = db.execute("""WITH candidates AS (
          SELECT DISTINCT a.id,a.revision,n.agent_id,json_extract(n.payload,'$.duration') duration
          FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
          JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
          LEFT JOIN asset_scopes s ON s.asset_id=a.id
          WHERE a.source='apple_photos' AND json_extract(n.payload,'$.revision')=a.revision
            AND json_extract(n.payload,'$.media_type')='video'
            AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
            AND EXISTS(SELECT 1 FROM durable_local_outcomes o WHERE o.asset=a.id
              AND o.revision=a.revision AND o.agent=n.agent_id AND o.reason='cloud_only')
            AND NOT EXISTS(SELECT 1 FROM cloud_materialization_jobs j
              WHERE j.asset=a.id AND j.revision=a.revision)
            AND NOT EXISTS(SELECT 1 FROM durable_pilot p WHERE p.asset=a.id AND p.revision=a.revision
              AND (p.kind!='local_queue' OR p.state NOT IN ('failed','expired','interrupted','source_unavailable')))
        ), evidence AS (
          SELECT c.*, (SELECT max(l.actual) FROM acquisition_leases l
            WHERE l.asset=c.id AND l.revision=c.revision AND l.owner=c.agent_id
              AND l.state='completed' AND l.actual>0
              AND l.purpose IN ('visual','native_render','render_source','interactive_preview','preview')) size
          FROM candidates c
        ) SELECT count(*),coalesce(sum(size IS NULL),0),coalesce(sum(size>?),0),
          coalesce(sum(size<=?),0),coalesce(sum(duration>120 AND size<=?),0) FROM evidence""",
          (cap, cap, cap)).fetchone()
        return {"observed_cloud_candidates": row[0], "source_size_unverified": row[1],
                "source_exceeds_byte_cap": row[2], "source_evidence_within_cap": row[3],
                "over_120_seconds_within_cap": row[4]}

    def status(self):
        with self.r.db() as db:
            c = self.control(db)
            total, background = self.accounting(db, time.time())
            history="""WITH all_jobs AS (SELECT state,created,updated FROM cloud_materialization_jobs
                UNION ALL SELECT json_extract(record,'$[6]'),json_extract(record,'$[7]'),
                json_extract(record,'$[8]') FROM cloud_materialization_history) """
            counts = dict(db.execute(history+"SELECT state,count(*) FROM all_jobs GROUP BY state"))
            now = time.time()
            recent = db.execute(history+"SELECT count(*) FROM all_jobs WHERE state='verified' AND updated>?",
                                (now-3600,)).fetchone()[0]
            daily, first, last = db.execute(history+"""SELECT count(*),min(created),max(updated) FROM all_jobs
                WHERE state='verified' AND updated>?""", (now-WINDOW,)).fetchone()
            unknown_grants = db.execute("""SELECT count(*) FROM cloud_materialization_jobs
                WHERE expected IS NULL OR expected<=0""").fetchone()[0]
            measured = db.execute("""SELECT coalesce(sum(actual),0) FROM acquisition_leases
                WHERE purpose=? AND state='completed' AND created>?""", (PURPOSE, now-WINDOW)).fetchone()[0]
            next_release = db.execute("""SELECT min(created+?) FROM acquisition_leases
                WHERE created>? AND state!='unused'""", (WINDOW, now-WINDOW)).fetchone()[0]
            policy = self.broker.read(db)
            cap = policy["policy"]["max_source_bytes"]
            cached = self._evidence_cache
            if not cached or cached[1] != cap or time.monotonic()-cached[0] > 60:
                cached = (time.monotonic(), cap, self.source_evidence(db, cap))
                self._evidence_cache = cached
            backlog = cached[2]["source_evidence_within_cap"]
            return {"enabled": bool(c[0] and c[1] == policy["epoch"]),
                    "source_evidence": cached[2], "unknown_size_grants": unknown_grants,
                    "unknown_size_pilot":self.unknown_status(db,now),
                    "network_wire_bytes": None,
                    "estimated_hours_for_evidenced_backlog": round(backlog*24/daily, 1) if daily else (0 if not backlog else None),
                    "estimate_note": "24h verified rate; evidenced backlog only, excludes budget waits and unknown sizes.",
                    "verified_last_hour": recent, "verified_last_24h": daily,
                    "first_verified_job_created_at": first, "last_verified_at": last,
                    "completed_source_bytes_24h": measured,
                    "remaining_ceiling_bytes": max(0, 20*GIB-total),
                    "next_rolling_release_at": next_release,
                    "policy_epoch": c[1], "stage": c[2], "jobs": counts,
                    "rolling_seconds": WINDOW, "accounted_bytes": total,
                    "background_accounted_bytes": background, "background_cap_bytes": BACKGROUND,
                    "protected_headroom_bytes": HEADROOM,
                    "measurement": "Companion received bytes; unknown transfers charged at reservation, not wire traffic"}

    def admission(self, db, now):
        p = self.broker.read(db)
        c = self.control(db)
        if not c[0] or c[1] != p["epoch"] or self.r.native.maintenance:
            return None
        policy = p["policy"]
        cap = policy["max_source_bytes"]
        if not policy["enabled"] or policy["daily_source_bytes"] != 20*GIB or policy["max_concurrent"] != 1:
            return None
        total, bg = self.accounting(db, now)
        if total+cap > 20*GIB-HEADROOM or bg+cap > BACKGROUND:
            return None
        if db.execute("""SELECT 1 FROM acquisition_leases WHERE state='active' AND expires>?
            UNION ALL SELECT 1 FROM acquisition_leases WHERE state='retained'
              AND purpose IN ('native_render','background_materialization')
            UNION ALL SELECT 1 FROM render_source_buffers LIMIT 1""", (now,)).fetchone():
            return None
        if db.execute("""SELECT count(*) FROM acquisition_leases WHERE created>? AND state!='unused'""",
                      (now-3600,)).fetchone()[0] >= policy["max_per_hour"]:
            return None
        if db.execute("""SELECT 1 FROM cloud_materialization_jobs
            WHERE state IN ('claimed','staged','preempting') LIMIT 1""").fetchone():
            return None
        return p, cap

    def reoffer(self, db, owner):
        # A lost claim response may be retried, but a started transfer never is.
        row = db.execute("""SELECT j.token,j.lease,j.expected,l.reserved,n.local_id,
            json_extract(n.payload,'$.duration') FROM cloud_materialization_jobs j
            JOIN acquisition_leases l ON l.id=j.lease
            JOIN native_assets n ON n.asset_id=j.asset AND n.agent_id=j.owner
            WHERE j.owner=? AND j.state='claimed' AND l.state='active'
            AND NOT EXISTS(SELECT 1 FROM cloud_materialization_starts s WHERE s.lease=j.lease)
            ORDER BY j.created LIMIT 1""", (owner,)).fetchone()
        if not row or not self.broker.active_in(db, owner, row[1]):
            return None
        return {"token": row[0], "local_identifier": row[4],
                "duration": row[5], "max_bytes": self.store_item_limit, "network_allowed": True,
                "acquisition": {"id": row[1], "max_source_bytes": row[3],
                  "unmetered_only": self.broker.read(db)["policy"]["unmetered_only"],
                  "expected_source_bytes": row[2], "unknown_size":row[2]==0, "purpose": PURPOSE}}

    def begin(self, owner, token):
        # The native agent must obtain this one-shot grant immediately before
        # requesting network access, including after a claim retry.
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT lease FROM cloud_materialization_jobs
                WHERE token=? AND owner=? AND state='claimed'""", (token, owner)).fetchone()
            if not row or not self.broker.active_in(db, owner, row[0]):
                return {"started": False}
            changed = db.execute("INSERT OR IGNORE INTO cloud_materialization_starts VALUES(?,?)",
                                 (row[0], time.time())).rowcount
            return {"started": bool(changed)}

    def revoke_paused(self):
        # A stopped controller cannot leave a live grant behind. Keep the
        # reservation charged and let the native cleanup path remove its copy.
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            control = self.control(db)
            if control[0] and control[1] == self.broker.read(db)["epoch"]:
                return
            rows = db.execute("""SELECT token,lease FROM cloud_materialization_jobs
                WHERE state='claimed'""").fetchall()
            for token, lease in rows:
                db.execute("INSERT OR REPLACE INTO acquisition_measurements VALUES(?,'unknown',0,?)",
                           (lease, time.time()))
                db.execute("UPDATE acquisition_leases SET state='revoked',actual=0 WHERE id=?",
                           (lease,))
                db.execute("UPDATE cloud_materialization_jobs SET state='failed',updated=? WHERE token=?",
                           (time.time(), token))
                db.execute("UPDATE durable_pilot SET state='interrupted' WHERE token=? AND state='claimed'",
                           (token,))

    def yield_to_foreground(self, db):
        # Revoke authority immediately. Admission waits for native cleanup;
        # a preempted source is not automatically acquired a second time.
        rows = db.execute("""SELECT l.id FROM acquisition_leases l
            JOIN cloud_materialization_jobs j ON j.lease=l.id
            WHERE l.purpose=? AND l.state IN ('active','retained','revoked')
            AND j.state IN ('claimed','preempting')""", (PURPOSE,)).fetchall()
        for (lease,) in rows:
            db.execute("UPDATE acquisition_leases SET state='revoked' WHERE id=?", (lease,))
            db.execute("""UPDATE cloud_materialization_jobs SET state='preempting',updated=?
                WHERE lease=? AND state='claimed'""", (time.time(), lease))
        return bool(rows)

    @staticmethod
    def oldest_turn(db):
        # One in four admissions favors age over demand so low-ranked assets
        # can progress. This never changes the independent admission checks.
        total=db.execute("SELECT count(*) FROM cloud_materialization_jobs").fetchone()[0]
        total+=db.execute("SELECT count(*) FROM cloud_materialization_history").fetchone()[0]
        return total % 4 == 3

    def prioritize_playback(self, owner, local, asset, revision):
        """Hint an already eligible job; never grant or enlarge acquisition authority."""
        with self.r.db() as db:
            control = self.control(db)
            policy = self.broker.read(db)
            if (not control[0] or control[1] != policy["epoch"] or self.r.native.maintenance
                    or not policy["policy"]["enabled"] or not policy["policy"]["paused"]
                    or policy["policy"]["daily_source_bytes"] != 20*GIB):
                return False
            running = db.execute("""SELECT 1 FROM cloud_materialization_jobs
                WHERE asset=? AND revision=? AND owner=? AND state IN ('claimed','staged')""",
                (asset, revision, owner)).fetchone()
            if running:
                return True
            row = db.execute("""SELECT 1 FROM media_assets a
                JOIN native_assets n ON n.asset_id=a.id AND n.agent_id=? AND n.local_id=?
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                JOIN acquisition_leases l ON l.asset=a.id AND l.revision=a.revision AND l.owner=n.agent_id
                LEFT JOIN asset_scopes s ON s.asset_id=a.id
                WHERE a.id=? AND a.revision=? AND a.source='apple_photos'
                  AND json_extract(n.payload,'$.revision')=a.revision
                  AND json_extract(n.payload,'$.media_type')='video'
                  AND json_type(n.payload,'$.duration') IN ('integer','real')
                  AND json_extract(n.payload,'$.duration')>0
                  AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
                  AND EXISTS(SELECT 1 FROM durable_local_outcomes o WHERE o.asset=a.id
                    AND o.revision=a.revision AND o.agent=n.agent_id AND o.reason='cloud_only')
                  AND l.state='completed' AND l.actual>0
                  AND l.purpose IN ('visual','native_render','render_source','interactive_preview','preview')
                  AND NOT EXISTS(SELECT 1 FROM cloud_materialization_jobs j
                    WHERE j.asset=a.id AND j.revision=a.revision)
                GROUP BY a.id HAVING max(l.actual)<=?""",
                (owner, local, asset, revision, policy["policy"]["max_source_bytes"])).fetchone()
            if not row:
                return False
            prior = db.execute("SELECT state,kind FROM durable_pilot WHERE asset=? AND revision=?",
                               (asset, revision)).fetchone()
            if prior and (prior[1] != "local_queue" or prior[0] not in
                          ("failed","expired","interrupted","source_unavailable")):
                return False
            if db.execute("""SELECT 1 FROM acquisition_leases WHERE asset=? AND revision=?
                AND state IN ('active','retained')""", (asset, revision)).fetchone():
                return False
        if not self.r.native.retrieval.can_access(asset, "personal_mcp"):
            return False
        # The cloud worker still independently checks every admission constraint.
        return self.r.native.record_interest(owner, local, revision, "play")

    def claim_unknown(self, db, owner, policy, now):
        """Called under the same writer lock as normal cloud admission."""
        u=db.execute("SELECT enabled,epoch,target_asset,target_revision FROM unknown_size_pilot_control WHERE id=1").fetchone()
        if not u[0] or u[1]!=policy["epoch"]:
            return None
        status=self.unknown_status(db,now)
        v2=representative.enabled(db)
        progress=len(representative.representative_rows(db)) if v2 else status["verified"]
        if progress>=STAGES[-1] or status["remaining_bytes"]<UNKNOWN_LIMIT:
            return None
        # The accepted functional gate does not count toward representative gates.
        if any((progress if v2 and n>1 else status["verified"])>=n
               and n not in status["qualified_gates"] for n in STAGES):
            return None
        wanted_bands=representative.candidate_bands(db) if v2 else [None]
        total,bg=self.accounting(db,now)
        if total+UNKNOWN_LIMIT>20*GIB-HEADROOM or bg+UNKNOWN_LIMIT>BACKGROUND:
            return None
        p=policy["policy"]
        if UNKNOWN_LIMIT>p["temporary_budget_bytes"] or db.execute("SELECT count(*) FROM acquisition_leases WHERE created>? AND state!='unused'",(now-3600,)).fetchone()[0]>=p["max_per_hour"]:
            return None
        first=not db.execute("SELECT 1 FROM unknown_size_pilot_jobs WHERE asset=? AND revision=?",(u[2],u[3])).fetchone()
        for wanted in wanted_bands:
            rows=db.execute("""SELECT a.id,a.revision,n.local_id,json_extract(n.payload,'$.duration')
                FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                LEFT JOIN asset_scopes s ON s.asset_id=a.id
                WHERE n.agent_id=? AND a.source='apple_photos' AND json_extract(n.payload,'$.revision')=a.revision
                  AND json_extract(n.payload,'$.media_type')='video' AND json_extract(n.payload,'$.duration')>0
                  AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
                  AND (?=0 OR EXISTS(SELECT 1 FROM materialization_intents i
                    WHERE i.asset=a.id AND i.revision=a.revision))
                  AND (?=0 OR (a.id=? AND a.revision=?))
                  AND (? IS NULL OR CASE
                    WHEN json_extract(n.payload,'$.duration')>=10 AND json_extract(n.payload,'$.duration')<30 THEN '10_30'
                    WHEN json_extract(n.payload,'$.duration')>=30 AND json_extract(n.payload,'$.duration')<120 THEN '30_120'
                    WHEN json_extract(n.payload,'$.duration')>=120 AND json_extract(n.payload,'$.duration')<300 THEN '120_300'
                    WHEN json_extract(n.payload,'$.duration')>=300 AND json_extract(n.payload,'$.duration')<=600 THEN '300_600'
                    WHEN json_extract(n.payload,'$.duration')>600 THEN 'over_600' ELSE 'functional_only' END=?)
                  AND EXISTS(SELECT 1 FROM durable_local_outcomes o WHERE o.asset=a.id AND o.revision=a.revision AND o.agent=n.agent_id AND o.reason='cloud_only')
                  AND NOT EXISTS(SELECT 1 FROM acquisition_leases l WHERE l.asset=a.id AND l.revision=a.revision AND l.owner=n.agent_id
                    AND (l.state IN ('active','retained') OR (l.state='completed' AND l.actual>0 AND l.purpose IN ('visual','native_render','render_source','interactive_preview','preview'))))
                  AND NOT EXISTS(SELECT 1 FROM cloud_materialization_jobs j WHERE j.asset=a.id AND j.revision=a.revision)
                  AND NOT EXISTS(SELECT 1 FROM unknown_size_pilot_jobs j WHERE j.asset=a.id AND j.revision=a.revision)
                  AND NOT EXISTS(SELECT 1 FROM durable_pilot d WHERE d.asset=a.id AND d.revision=a.revision
                    AND (d.kind!='local_queue' OR d.state NOT IN ('failed','expired','interrupted','source_unavailable')))
                ORDER BY a.rowid LIMIT 128""",(owner,int(os.getenv('BLACKBOX_ORIGINAL_MATERIALIZATION') == '1'),int(first),u[2],u[3],wanted,wanted)).fetchall()
            try:from .durable_representations import identity
            except ImportError:from durable_representations import identity
            for asset,revision,local,duration in rows:
                if (self.store.root/identity(asset,revision)).exists() or not self.r.native.retrieval.can_access(asset,"personal_mcp"):
                    continue
                token,lease=os.urandom(24).hex(),os.urandom(24).hex()
                db.execute("""INSERT INTO acquisition_leases
                  (id,owner,asset,revision,purpose,epoch,state,reserved,created,expires)
                  VALUES(?,?,?,?,?,?,'active',?,?,?)""",(lease,owner,asset,revision,PURPOSE,policy["epoch"],UNKNOWN_LIMIT,now,now+360))
                db.execute("""INSERT INTO durable_pilot(asset,revision,state,agent,token,expires,kind)
                  VALUES(?,?,'claimed',?,?,?,'cloud_queue') ON CONFLICT(asset,revision) DO UPDATE SET
                  state='claimed',agent=excluded.agent,token=excluded.token,expires=excluded.expires,kind='cloud_queue',source_job=NULL""",
                  (asset,revision,owner,token,now+900))
                db.execute("INSERT INTO cloud_materialization_jobs VALUES(?,?,?,?,?,0,'claimed',?,?)",(asset,revision,owner,token,lease,now,now))
                db.execute("INSERT INTO unknown_size_pilot_jobs(lease,asset,revision,limit_bytes) VALUES(?,?,?,?)",(lease,asset,revision,UNKNOWN_LIMIT))
                if v2:representative.add_sample(db,lease,duration)
                return {"token":token,"local_identifier":local,"revision":revision,"duration":duration,
                        "max_bytes":self.store_item_limit,"network_allowed":True,
                        "acquisition":{"id":lease,"max_source_bytes":UNKNOWN_LIMIT,"unknown_size":True,
                         "unmetered_only":p["unmetered_only"],"expected_source_bytes":0,"purpose":PURPOSE}}
        return None

    def claim(self, owner):
        # Desktop availability is checked before granting any cloud acquisition.
        try:
            from .desktop_representations import DesktopStore
        except ImportError:
            from desktop_representations import DesktopStore
        if not self.store.root or os.getenv("BLACKBOX_DESKTOP_PREFER") != "1":
            return None
        with self.r.db() as db:
            existing = self.reoffer(db, owner)
            if existing:
                return existing
            if not self.admission(db, time.time()):
                return None
        if self.store.usage()["available_bytes"] < self.store_item_limit:
            return None
        remote = DesktopStore.configured()
        if not remote:
            return None
        try:
            capacity = remote.capacity()
            if type(capacity.get("available_bytes")) is not int or capacity["available_bytes"] < self.store_item_limit:
                return None
        except HTTPException:
            return None
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            admission = self.admission(db, now)
            if not admission:
                return None
            policy, cap = admission
            unknown=self.claim_unknown(db,owner,policy,now)
            if unknown:
                return unknown
            # A completed full source acquisition of this revision and owner
            # provides a conservative size observation. Unknowns remain deferred.
            rows = db.execute("""SELECT a.id,a.revision,n.local_id,
                json_extract(n.payload,'$.duration'),max(l.actual),
                coalesce((SELECT max(d.strength) FROM intelligence_demand d
                   WHERE d.asset_id=a.id AND d.revision=a.revision AND d.owner=n.agent_id
                     AND d.expires>?),0), min(l.created)
              FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
              JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
              JOIN acquisition_leases l ON l.asset=a.id AND l.revision=a.revision AND l.owner=n.agent_id
              LEFT JOIN asset_scopes s ON s.asset_id=a.id
              WHERE n.agent_id=? AND a.source='apple_photos'
                AND json_extract(n.payload,'$.revision')=a.revision
                AND json_extract(n.payload,'$.media_type')='video'
                AND json_type(n.payload,'$.duration') IN ('integer','real')
                AND json_extract(n.payload,'$.duration')>0
                AND (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate'))
                AND (?=0 OR EXISTS(SELECT 1 FROM materialization_intents i
                  WHERE i.asset=a.id AND i.revision=a.revision))
                AND l.state='completed' AND l.actual>0
                AND EXISTS(SELECT 1 FROM durable_local_outcomes o WHERE o.asset=a.id
                  AND o.revision=a.revision AND o.agent=n.agent_id AND o.reason='cloud_only')
                AND l.purpose IN ('visual','native_render','render_source','interactive_preview','preview')
                AND NOT EXISTS(SELECT 1 FROM cloud_materialization_jobs j WHERE j.asset=a.id AND j.revision=a.revision)
                AND NOT EXISTS(SELECT 1 FROM durable_pilot p WHERE p.asset=a.id AND p.revision=a.revision
                  AND (p.kind!='local_queue' OR p.state NOT IN ('failed','expired','interrupted','source_unavailable')))
                AND NOT EXISTS(SELECT 1 FROM acquisition_leases x WHERE x.asset=a.id AND x.revision=a.revision
                  AND x.state IN ('active','retained'))
              GROUP BY a.id,a.revision,n.local_id HAVING max(l.actual)<=?
              ORDER BY CASE WHEN ? THEN 0 ELSE coalesce((SELECT -i.priority FROM materialization_intents i
                WHERE i.asset=a.id AND i.revision=a.revision),
                CASE WHEN EXISTS(SELECT 1 FROM playback_preparation_intents i
                WHERE i.asset=a.id AND i.revision=a.revision) THEN -5 ELSE 0 END) END,
                CASE WHEN ? THEN min(l.created) END ASC,6 DESC,7 ASC,a.id LIMIT 128""",
              (now, owner, int(os.getenv('BLACKBOX_ORIGINAL_MATERIALIZATION') == '1'),
               cap, self.oldest_turn(db), self.oldest_turn(db))).fetchall()
            try:
                from .durable_representations import identity
            except ImportError:
                from durable_representations import identity
            for asset, revision, local, duration, expected, _, _ in rows:
                if (self.store.root / identity(asset, revision)).exists() and not self.store.needs_original(asset, revision):
                    continue
                if not self.r.native.retrieval.can_access(asset, "personal_mcp"):
                    continue
                prior = db.execute("SELECT state,kind FROM durable_pilot WHERE asset=? AND revision=?",
                                   (asset, revision)).fetchone()
                if prior and (prior[1] != "local_queue" or prior[0] not in ("failed","expired","interrupted","source_unavailable")
                    or not db.execute("""SELECT 1 FROM durable_local_outcomes WHERE asset=? AND revision=?
                       AND agent=? AND reason='cloud_only'""", (asset, revision, owner)).fetchone()):
                    continue
                if prior and db.execute("SELECT 1 FROM render_source_buffers WHERE id=(SELECT token FROM durable_pilot WHERE asset=? AND revision=?)",
                                        (asset, revision)).fetchone():
                    continue
                token, lease = os.urandom(24).hex(), os.urandom(24).hex()
                db.execute("""INSERT INTO acquisition_leases
                  (id,owner,asset,revision,purpose,epoch,state,reserved,created,expires)
                  VALUES(?,?,?,?,?,?,'active',?,?,?)""",
                  (lease, owner, asset, revision, PURPOSE, policy["epoch"], cap, now, now+180))
                db.execute("""INSERT INTO durable_pilot(asset,revision,state,agent,token,expires,kind)
                  VALUES(?,?,'claimed',?,?,?,'cloud_queue')
                  ON CONFLICT(asset,revision) DO UPDATE SET state='claimed',agent=excluded.agent,
                    token=excluded.token,expires=excluded.expires,kind='cloud_queue',source_job=NULL""",
                  (asset, revision, owner, token, now+900))
                db.execute("""INSERT INTO cloud_materialization_jobs VALUES(?,?,?,?,?,?,'claimed',?,?)""",
                           (asset, revision, owner, token, lease, expected, now, now))
                return {"token": token, "local_identifier": local, "revision": revision,
                        "duration": duration, "max_bytes": self.store_item_limit, "network_allowed": True,
                        "acquisition": {"id": lease, "max_source_bytes": cap,
                         "unmetered_only": policy["policy"]["unmetered_only"],
                         "expected_source_bytes": expected, "purpose": PURPOSE}}
        return None

    def local_result(self, owner, token, local):
        """A network-disabled native probe found local media or could not classify it."""
        if type(local) is not bool:
            raise ValueError("Invalid local probe")
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT lease FROM cloud_materialization_jobs
                WHERE token=? AND owner=? AND state='claimed'""", (token, owner)).fetchone()
            if not row or not self.broker.active_in(db, owner, row[0]):
                raise ValueError("Background grant expired")
            lease = db.execute("SELECT state,actual FROM acquisition_leases WHERE id=?", (row[0],)).fetchone()
            if tuple(lease) != ("active", 0):
                raise ValueError("Source transfer already started")
            db.execute("INSERT INTO acquisition_measurements VALUES(?,'pre_transfer',0,?)", (row[0], time.time()))
            db.execute("UPDATE acquisition_leases SET state='unused' WHERE id=?", (row[0],))
            db.execute("UPDATE cloud_materialization_jobs SET state=?,updated=? WHERE token=?",
                       ("local" if local else "deferred", time.time(), token))
            if local:
                db.execute("UPDATE durable_pilot SET kind='local_queue' WHERE token=?", (token,))
            else:
                db.execute("UPDATE durable_pilot SET state='source_unavailable' WHERE token=?", (token,))
        return {"state": "local" if local else "deferred"}

    @property
    def store_item_limit(self):
        try:
            from .durable_representations import MAX_ITEM
        except ImportError:
            from durable_representations import MAX_ITEM
        return MAX_ITEM

    def recover_unknown(self):
        # A lost native process cannot prove its final received-byte count.
        with self.store.lock, self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            stale=db.execute("""SELECT u.lease FROM unknown_size_pilot_jobs u
                JOIN cloud_materialization_jobs j ON j.lease=u.lease JOIN acquisition_leases l ON l.id=u.lease
                WHERE j.state IN ('claimed','preempting') AND
                (l.state IN ('revoked','expired','failed','cancelled') OR (l.state='active' AND l.expires<=?))""",(time.time(),)).fetchall()
            for (lease,) in stale:
                self.finish_unknown(db,db.execute("SELECT owner FROM acquisition_leases WHERE id=?",(lease,)).fetchone()[0],
                                    lease,0,"failed","unknown")

    def reconcile(self):
        """Finish only newly staged jobs after full authenticated remote verification."""
        try:
            from .durable_representations import identity, sync_dir
            from .desktop_representations import DesktopStore
        except ImportError:
            from durable_representations import identity, sync_dir
            from desktop_representations import DesktopStore
        if not self.store.root:
            return
        self.revoke_paused()
        self.recover_unknown()
        with self.r.db() as db:
            jobs = db.execute("""SELECT asset,revision,token,lease,state,updated
                FROM cloud_materialization_jobs WHERE state IN ('claimed','staged')""").fetchall()
        for asset, revision, token, lease, state, updated in jobs:
            folder = self.store.root / identity(asset, revision)
            manifest, video, marker = (folder / n for n in ("manifest.json", "video.mp4", "desktop.json"))
            try:
                if folder.is_symlink() or manifest.is_symlink() or video.is_symlink() or marker.is_symlink():
                    continue
                if not manifest.is_file():
                    if time.time()-updated > 1200:
                        with self.r.db() as db:
                            db.execute("UPDATE cloud_materialization_jobs SET state='failed',updated=? WHERE token=?",
                                       (time.time(), token))
                            db.execute("UPDATE cloud_materialization_control SET enabled=0 WHERE id=1")
                    continue
                m = json.loads(manifest.read_bytes())
                if m.get("asset") != asset or m.get("revision") != revision:
                    continue
                if m.get("cloud_job") != token:
                    with self.r.db() as db:
                        exists = db.execute("""SELECT 1 FROM original_publications
                            WHERE asset=? AND revision=? AND token=? AND state='published'""",
                            (asset, revision, token)).fetchone() if getattr(self.store,"original",None) else None
                    if not exists:
                        continue
                with self.r.db() as db:
                    l = db.execute("SELECT state FROM acquisition_leases WHERE id=?", (lease,)).fetchone()
                if not l or l[0] != "completed" or not marker.is_file():
                    continue
                remote = DesktopStore.configured()
                if not remote:
                    continue
                loc = json.loads(marker.read_bytes())
                expected_location={"store_id": remote.identity, "digest": m["digest"], "size": m["size"]}
                if m.get("encoder")=="source-compatible-v1":expected_location["kind"]="original"
                if loc != expected_location:
                    continue
                digest = hashlib.sha256()
                opener=remote.open_original_range if m.get("encoder")=="source-compatible-v1" else remote.open_range
                with opener(m["digest"], m["size"], 0, m["size"]) as response:
                    remaining = m["size"]
                    while remaining:
                        block = response.read(min(1024*1024, remaining))
                        if not block:
                            raise OSError("Incomplete remote verification")
                        digest.update(block)
                        remaining -= len(block)
                if digest.hexdigest() != m["digest"]:
                    continue
                # Only the new, token-bound temporary copy is eligible for cleanup.
                if video.exists() and m.get('cloud_job') == token:
                    h = hashlib.sha256()
                    with video.open("rb") as f:
                        for block in iter(lambda: f.read(1024*1024), b""):
                            h.update(block)
                    if video.stat().st_size != m["size"] or h.hexdigest() != m["digest"]:
                        continue
                    video.unlink()
                    sync_dir(folder)
                with self.r.db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("UPDATE cloud_materialization_jobs SET state='verified',updated=? WHERE token=?",
                               (time.time(), token))
                    count = db.execute("SELECT count(*) FROM cloud_materialization_jobs WHERE state='verified'").fetchone()[0]
                    count += db.execute("SELECT count(*) FROM cloud_materialization_history WHERE json_extract(record,'$[6]')='verified'").fetchone()[0]
                    stage = sum(count >= n for n in STAGES)
                    db.execute("UPDATE cloud_materialization_control SET stage=? WHERE id=1", (stage,))
                    if db.execute("SELECT 1 FROM unknown_size_pilot_jobs WHERE lease=?",(lease,)).fetchone():
                        if representative.enabled(db):
                            count=len(representative.representative_rows(db))
                            sample=db.execute("SELECT observation FROM unknown_pilot_samples WHERE lease=?",(lease,)).fetchone()
                            if not sample or not sample[0]:
                                db.execute("UPDATE unknown_size_pilot_control SET enabled=0,stop_reason='missing_acquisition_observation' WHERE id=1")
                        else:
                            count=db.execute("""SELECT count(*) FROM unknown_size_pilot_jobs u JOIN cloud_materialization_jobs j
                                ON j.lease=u.lease WHERE j.state='verified'""").fetchone()[0]
                        if count>=STAGES[-1]:
                            db.execute("UPDATE unknown_size_pilot_control SET enabled=0,stop_reason='awaiting_final_qualification' WHERE id=1")
            except (OSError, ValueError, KeyError, HTTPException):
                # Leave both copies intact and retry after the next poll.
                continue
