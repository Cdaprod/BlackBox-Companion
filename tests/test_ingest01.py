"""Discovery restart, revision and source-boundary qualification."""
import json
from pathlib import Path

import pytest

from bridge.assets import Runtime
from bridge.filesystem_discovery import FilesystemDiscovery
from bridge.inventory import Inventory
from bridge.native_agents import Discovery, NativeAgents
from tools.intelligence_portability import inspect_snapshot


def test_photos_delta_replay_cannot_revert_a_newer_revision(tmp_path):
    runtime = Runtime(Inventory(tmp_path / 'catalog.sqlite3'))
    native = NativeAgents(runtime)
    runtime.native = native
    agent = native.pair('Fixture')['agent_id']
    record = dict(local_identifier='local', cloud_identifier='cloud', revision='r1',
                  filename='clip.mov', duration=10, width=1920, height=1080)
    base = Discovery(assets=[record], scan_id='baseline', scanned_count=1, total=1, complete=True)
    asset = native.discover(agent, base)['assets'][0]['asset_id']
    old = Discovery(assets=[{**record, 'revision':'r2'}], baseline_scan_id='baseline', event_id='a'*64)
    first = native.discover(agent, old)
    newer = Discovery(assets=[{**record, 'revision':'r3'}], baseline_scan_id='baseline', event_id='b'*64)
    native.discover(agent, newer)
    resumed = NativeAgents(runtime)
    runtime.native = resumed
    assert resumed.discover(agent, old) == first
    assert runtime.get(asset)['revision'] == 'r3'
    conflict = Discovery(assets=[record], baseline_scan_id='baseline', event_id='a'*64)
    with pytest.raises(ValueError, match='identity conflict'):
        resumed.discover(agent, conflict)
    removed = Discovery(assets=[], baseline_scan_id='baseline', event_id='c'*64,
                        removed_local_identifiers=['local'])
    resumed.discover(agent, removed)
    resumed.discover(agent, newer)
    with runtime.db() as db:
        assert db.execute('SELECT count(*) FROM native_assets WHERE agent_id=?',(agent,)).fetchone()[0] == 0
    with pytest.raises(ValueError, match='baseline unavailable'):
        resumed.discover(agent, Discovery(assets=[], baseline_scan_id='obsolete', event_id='d'*64))


def test_filesystem_pages_resume_register_revisions_and_never_follow_links(tmp_path, monkeypatch):
    root = tmp_path / 'share'
    root.mkdir()
    (root / 'sub').mkdir()
    (root / 'a.mp4').write_bytes(b'first')
    (root / 'sub' / 'b.mov').write_bytes(b'second')
    outside = tmp_path / 'private.mp4'
    outside.write_bytes(b'private')
    (root / 'link.mp4').symlink_to(outside)
    monkeypatch.setenv('MEDIA_SOURCE_ROOTS', json.dumps({'share':str(root)}))
    monkeypatch.setenv('MEDIA_DISCOVERY_SOURCES', '["share"]')
    clock = [100.0]
    runtime = Runtime(Inventory(tmp_path / 'catalog.sqlite3'))
    native = NativeAgents(runtime)
    runtime.native = native
    scanner = FilesystemDiscovery(runtime, lambda: clock[0])
    assert scanner.step('share', 1)['registered'] == 1
    scanner = FilesystemDiscovery(runtime, lambda: clock[0])
    for _ in range(6):
        scanner.step('share', 1)
    with runtime.db() as db:
        rows = db.execute("SELECT id,locator,revision FROM media_assets WHERE source='share' ORDER BY locator").fetchall()
    assert [r[1] for r in rows] == ['a.mp4', 'sub/b.mov']
    original_id, _, revision = rows[0]
    (root / 'a.mp4').write_bytes(b'changed file')
    (root / 'new.mp4').write_bytes(b'new')
    clock[0] += 61
    for _ in range(8):
        scanner.step('share', 1)
    with runtime.db() as db:
        changed = db.execute('SELECT id,revision FROM media_assets WHERE source=? AND locator=?',('share','a.mp4')).fetchone()
        assert db.execute("SELECT count(*) FROM media_assets WHERE source='share'").fetchone()[0] == 3
    assert changed[0] == original_id and changed[1] != revision
    root.rename(tmp_path / 'offline')
    with pytest.raises(OSError):
        scanner.step('share')
    with runtime.db() as db:
        assert db.execute("SELECT count(*) FROM media_assets WHERE source='share'").fetchone()[0] == 3
    with pytest.raises(ValueError):
        scanner.step('unconfigured')


def test_snapshot_verification_is_read_only_and_detects_changed_evidence(tmp_path):
    import sqlite3
    runtime = Runtime(Inventory(tmp_path / 'live.sqlite3'))
    native = NativeAgents(runtime)
    runtime.native = native
    agent = native.pair('Fixture')['agent_id']
    native.discover(agent, Discovery(assets=[dict(local_identifier='local', revision='r1',
        filename='clip.mov', duration=1, width=160, height=90)]))
    source = sqlite3.connect(runtime.inventory.path)
    for name in ('snapshot.sqlite3','restored.sqlite3'):
        dest = sqlite3.connect(tmp_path / name)
        source.backup(dest)
        dest.close()
    source.close()
    before = inspect_snapshot(tmp_path / 'snapshot.sqlite3')
    assert before == inspect_snapshot(tmp_path / 'restored.sqlite3')
    assert before['sqlite_ok']
    with sqlite3.connect(tmp_path / 'restored.sqlite3') as db:
        db.execute("UPDATE media_assets SET revision='changed'")
    assert before != inspect_snapshot(tmp_path / 'restored.sqlite3')
