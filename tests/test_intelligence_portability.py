import sqlite3

from tools.intelligence_portability import inspect_snapshot


def make_snapshot(path, vector=b"vector"):
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE media_assets(id TEXT PRIMARY KEY, source TEXT, revision TEXT);
            CREATE TABLE retrieval_records(id TEXT PRIMARY KEY, asset_id TEXT, revision TEXT,
                space TEXT, level TEXT, provider TEXT, payload TEXT, vector BLOB);
            INSERT INTO media_assets VALUES ('asset', 'photos', 'revision');
        """)
        db.execute("INSERT INTO retrieval_records VALUES (?,?,?,?,?,?,?,?)",
                   ("record", "asset", "revision", "model", "L1", "provider", "evidence", vector))


def test_snapshot_comparison_detects_vector_change(tmp_path):
    first, restored, changed = (tmp_path / name for name in ("first.db", "restored.db", "changed.db"))
    make_snapshot(first)
    make_snapshot(restored)
    make_snapshot(changed, b"changed")
    report = inspect_snapshot(first)
    assert report["sqlite_ok"]
    assert report == inspect_snapshot(restored)
    assert report != inspect_snapshot(changed)
    assert report["external_vector_store"] == "verification_required"


def test_incomplete_snapshot_is_not_qualified(tmp_path):
    path = tmp_path / "incomplete.db"
    sqlite3.connect(path).close()
    report = inspect_snapshot(path)
    assert not report["sqlite_ok"]
    assert report["tables"]["retrieval_records"]["state"] == "missing"
