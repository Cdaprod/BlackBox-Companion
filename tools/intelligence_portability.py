"""Verify the logical identity of an existing SQLite intelligence snapshot.

This read-only audit does not copy data or verify an external vector store.
Compare a restored snapshot with the same source snapshot, not a changing live DB.
"""
import argparse
import hashlib
import json
import sqlite3
import struct
from pathlib import Path

# Deliberately exclude credentials, sessions, acquisition state and media bytes.
TABLES = {
    "media_assets": ("id", "source", "revision"),
    "native_assets": None,
    "retrieval_records": ("id", "asset_id", "revision", "space", "level", "provider", "payload", "vector"),
    "media_embeddings": ("id", "asset_id", "revision", "space", "dimensions", "vector", "payload"),
    "semantic_observations": ("id", "asset_id", "analysis_key", "start", "end", "payload"),
    "intelligence_manifest": ("asset_id", "revision", "scope", "payload"),
    "asset_contexts": None,
    "media_relationships": None,
    "virtual_clips": None,
}
REQUIRED = {"media_assets", "retrieval_records"}


def _value(value):
    if value is None:
        return b"N"
    if isinstance(value, bytes):
        return b"B" + value
    if isinstance(value, int):
        return b"I" + str(value).encode()
    if isinstance(value, float):
        return b"F" + struct.pack(">d", value)
    return b"T" + value.encode("utf-8")


def inspect_snapshot(path):
    """Hash allowlisted logical rows in one read transaction; never return rows."""
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        integrity = [r[0] for r in db.execute("PRAGMA quick_check")]
        present = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = {}
        for table, requested in TABLES.items():
            if table not in present:
                result[table] = {"state": "missing"}
                continue
            info = list(db.execute(f'PRAGMA table_info("{table}")'))
            available = {r[1] for r in info}
            columns = list(requested) if requested else [r[1] for r in info]
            if not set(columns) <= available:
                result[table] = {"state": "schema_mismatch"}
                continue
            primary = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
            quote = lambda name: '"' + name.replace('"', '""') + '"'
            order = ",".join(map(quote, primary)) if primary else "rowid"
            query = f'SELECT {",".join(map(quote, columns))} FROM "{table}" ORDER BY {order}'
            digest = hashlib.sha256(json.dumps(columns, separators=(",", ":")).encode())
            count = 0
            for row in db.execute(query):
                for value in row:
                    data = _value(value)
                    digest.update(struct.pack(">Q", len(data)))
                    digest.update(data)
                count += 1
            result[table] = {"state": "verified", "rows": count, "sha256": digest.hexdigest()}
        ok = (integrity == ["ok"]
              and all(result[t]["state"] == "verified" for t in REQUIRED)
              and all(t["state"] != "schema_mismatch" for t in result.values()))
        return {"format": 1, "sqlite_ok": ok, "tables": result,
                "external_vector_store": "verification_required"}
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--compare", type=Path, help="restored copy of the same snapshot")
    args = parser.parse_args()
    try:
        report = inspect_snapshot(args.snapshot)
        if args.compare:
            restored = inspect_snapshot(args.compare)
            report["matches"] = report == restored
        print(json.dumps(report, sort_keys=True))
        return 0 if report["sqlite_ok"] and report.get("matches", True) else 1
    except (OSError, sqlite3.Error, ValueError):
        print(json.dumps({"error": "snapshot unavailable or invalid"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
