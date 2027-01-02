"""Persistent, revision-bound owner intent for media materialization.

Only explicit UI actions call this service. Existing acquisition workers retain
all admission, authorization and reservation authority.
"""
import os
import time

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal


class Ref(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: str = Field(pattern=r"^(?:[0-9a-f]{32}|[0-9a-f]{64})$")
    revision: str = Field(min_length=1, max_length=200)


class IntentBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["query", "fetch", "select", "play"]
    assets: list[Ref] = Field(min_length=1, max_length=50)


PRIORITY = {"query": 10, "fetch": 20, "select": 30, "play": 40}


def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS materialization_intents(
        asset TEXT NOT NULL, revision TEXT NOT NULL, action TEXT NOT NULL,
        priority INTEGER NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
        PRIMARY KEY(asset,revision))""")


class MaterializationIntents:
    def __init__(self, native):
        self.n, self.r = native, native.r
        with self.r.db() as db:
            ensure_schema(db)

    def record(self, body):
        # Authorization and current revision are checked again by the workers
        # immediately before acquisition and publication.
        refs = {(ref.asset_id, ref.revision) for ref in body.assets}
        now = time.time()
        accepted = []
        with self.r.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for asset, revision in sorted(refs):
                row = db.execute("""SELECT a.revision,a.source,s.visibility,
                    json_extract(n.payload,'$.media_type')
                    FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
                    JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                    LEFT JOIN asset_scopes s ON s.asset_id=a.id
                    WHERE a.id=? AND json_extract(n.payload,'$.revision')=a.revision
                    LIMIT 1""", (asset,)).fetchone()
                if (not row or row[0] != revision or row[1] != "apple_photos"
                        or row[2] not in (None, "personal", "commercial_candidate")
                        or row[3] != "video"):
                    continue
                db.execute("""INSERT INTO materialization_intents
                    (asset,revision,action,priority,created,updated) VALUES(?,?,?,?,?,?)
                    ON CONFLICT(asset,revision) DO UPDATE SET
                    action=CASE WHEN excluded.priority>priority THEN excluded.action ELSE action END,
                    priority=max(priority,excluded.priority),updated=excluded.updated""",
                    (asset, revision, body.action, PRIORITY[body.action], now, now))
                # Reuse the existing preparation queue and governor. No network
                # request or reservation is made by this endpoint.
                db.execute("""INSERT OR IGNORE INTO playback_preparation_intents
                    (asset,revision,requested) VALUES(?,?,?)""", (asset, revision, now))
                accepted.append(asset)
        return {"accepted": len(accepted), "asset_ids": accepted}


def install(app, native, require_auth):
    service = MaterializationIntents(native)

    @app.post("/api/media/materialization/intents")
    def record(req: Request, body: IntentBatch):
        require_auth(req)
        return service.record(body)

    @app.get("/api/media/materialization/status")
    def status(req: Request, asset_id: str, revision: str):
        require_auth(req)
        service.n.playback_preparation.validate(asset_id, revision)
        with service.r.db() as db:
            intent=db.execute('SELECT action,priority FROM materialization_intents WHERE asset=? AND revision=?',
                              (asset_id,revision)).fetchone()
            original=db.execute('SELECT state,attempts FROM original_publications WHERE asset=? AND revision=?',
                                (asset_id,revision)).fetchone() if getattr(native,'durable',None) else None
            pilot=db.execute('SELECT state FROM durable_pilot WHERE asset=? AND revision=?',
                             (asset_id,revision)).fetchone() if getattr(native,'durable',None) else None
        return {'requested':bool(intent),'action':intent[0] if intent else None,
                'original_state':original[0] if original else 'not_staged',
                'publication_attempts':original[1] if original else 0,
                'worker_state':pilot[0] if pilot else None,
                'original_enabled':bool(getattr(getattr(native,'durable',None),'original',None)
                    and native.durable.original.enabled())}

    return service
