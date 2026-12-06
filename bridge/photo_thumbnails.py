"""Ephemeral PhotoKit poster delivery, independent of media analysis.

Never writes source bytes to SQLite or filesystem. Only the authorized native
Photos agent can deliver a source- and revision-matched small JPEG.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from threading import RLock
import base64
import secrets
import time

from PIL import Image


@dataclass
class _Request:
    asset_id: str
    revision: str
    agent: str
    local_id: str
    created: float
    state: str = "queued"
    lease: str | None = None
    lease_until: float = 0
    attempts: int = 0


class PhotoThumbnailBroker:
    """Bounded single-flight queue and memory-only revision-scoped LRU.

    One request per (agent, asset, revision); one claimed batch at a time per
    native agent. The only persistent source of truth remains PhotoKit.
    """

    def __init__(self, *, budget: int = 24_000_000, ttl: float = 900, max_pending: int = 384):
        self.lock = RLock()
        self.budget = budget
        self.ttl = ttl
        self.max_pending = max_pending
        self.requests: dict[tuple[str, str, str], _Request] = {}
        self.images: OrderedDict[tuple[str, str, str], tuple[float, bytes]] = OrderedDict()
        self.misses: dict[tuple[str, str, str], float] = {}

    def _prune(self, now: float):
        for key, until in list(self.misses.items()):
            if until <= now:
                self.misses.pop(key, None)
        for key, (when, _) in list(self.images.items()):
            if now - when > self.ttl:
                self.images.pop(key, None)
        for key, entry in list(self.requests.items()):
            if entry.state == "claimed" and entry.lease_until < now:
                if entry.attempts < 2:
                    entry.state = "queued"
                    entry.lease = None
                else:
                    self.requests.pop(key, None)
            elif now - entry.created > 240:
                self.requests.pop(key, None)

    def request(self, *, agent: str, asset_id: str, revision: str, local_id: str) -> dict:
        now = time.monotonic()
        key = (agent, asset_id, revision)
        with self.lock:
            self._prune(now)
            cached = self.images.get(key)
            if cached is not None:
                self.images.move_to_end(key)
                return {"state": "ready", "jpeg": base64.b64encode(cached[1]).decode("ascii"),
                        "source": "photokit_thumbnail", "continuous_video": False}
            if key in self.requests:
                return {"state": self.requests[key].state, "retry_after": 3}
            if key in self.misses:
                return {"state": "not_local", "retry_after": 45}
            if len(self.requests) >= self.max_pending:
                return {"state": "capacity", "retry_after": 10}
            self.requests[key] = _Request(asset_id, revision, agent, local_id, now)
            return {"state": "queued", "retry_after": 3}

    def claim(self, agent: str, limit: int = 8) -> dict:
        now = time.monotonic()
        with self.lock:
            self._prune(now)
            if any(x.agent == agent and x.state == "claimed" for x in self.requests.values()):
                return {"items": []}
            items = []
            for request in self.requests.values():
                if request.agent != agent or request.state != "queued":
                    continue
                request.lease = secrets.token_urlsafe(24)
                request.lease_until = now + 120
                request.state = "claimed"
                request.attempts += 1
                items.append({
                    "key": request.lease,
                    "asset_id": request.asset_id,
                    "local_identifier": request.local_id,
                    "revision": request.revision,
                })
                if len(items) >= limit:
                    break
            return {"items": items}

    def complete(self, agent: str, items: list[dict], validate_source) -> dict:
        if len(items) > 8:
            raise ValueError("Thumbnail batch exceeds bounded capacity")
        now = time.monotonic()
        accepted = 0
        with self.lock:
            self._prune(now)
            for result in items:
                key = (agent, result["asset_id"], result["revision"])
                pending = self.requests.get(key)
                if (pending is None or pending.state != "claimed" or
                        pending.lease != result["key"] or pending.lease_until < now or
                        not validate_source(agent, pending)):
                    continue
                # Missing local Photos representation is not fabricated as a poster.
                jpeg = result.get("jpeg")
                self.requests.pop(key, None)
                if not jpeg:
                    # Local-only PhotoKit failure is a negative cache hit, not
                    # an invitation to endlessly resubmit another source job.
                    self.misses[key] = now + 90
                    continue
                try:
                    raw = base64.b64decode(jpeg, validate=True)
                    if len(raw) > 200_000 or len(raw) < 100 or not raw.startswith(b"\xff\xd8"):
                        continue
                    with Image.open(BytesIO(raw)) as decoded:
                        if decoded.format != "JPEG" or max(decoded.size) > 512:
                            continue
                        decoded.verify()
                except (ValueError, OSError, TypeError):
                    continue
                self.misses.pop(key, None)
                self.images.pop(key, None)
                self.images[key] = (now, raw)
                accepted += 1
            total = sum(len(frame) for _, frame in self.images.values())
            while self.images and total > self.budget:
                _, (_, old) = self.images.popitem(last=False)
                total -= len(old)
        return {"accepted": accepted, "stored_on_disk": False}

    def revoke(self, agent: str):
        with self.lock:
            for key in list(self.images):
                if key[0] == agent:
                    self.images.pop(key, None)
            for key in list(self.misses):
                if key[0] == agent:
                    self.misses.pop(key, None)
            for key in list(self.requests):
                if key[0] == agent:
                    self.requests.pop(key, None)
