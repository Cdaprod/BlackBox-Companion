"""Resumable discovery of explicitly enabled, existing filesystem roots.

Discovery registers references only. It never imports media, starts analysis,
acquires Photos originals, or removes catalog records when a mount disappears.
"""
import asyncio
import heapq
import json
import os
from pathlib import Path
import time
import uuid


VIDEO_EXTENSIONS = {'.mov', '.mp4', '.mkv', '.webm', '.m4v', '.avi'}


class FilesystemDiscovery:
    def __init__(self, runtime, clock=time.time):
        self.runtime, self.clock = runtime, clock
        with runtime.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS filesystem_discovery_sources(
                    source TEXT PRIMARY KEY, next_scan REAL NOT NULL DEFAULT 0,
                    owner TEXT, lease_until REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS filesystem_discovery_dirs(
                    source TEXT NOT NULL, directory TEXT NOT NULL, cursor TEXT NOT NULL DEFAULT '',
                    done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(source,directory));
            """)

    def enabled(self):
        names = json.loads(os.getenv('MEDIA_DISCOVERY_SOURCES', '[]'))
        if not isinstance(names, list) or any(not isinstance(n, str) for n in names):
            raise ValueError('Invalid filesystem discovery source configuration')
        return sorted(set(n for n in names if n in self.runtime.sources()
                          and n not in ('productions', 'apple_photos')))

    def step(self, source, limit=100):
        """Process one bounded directory page. A lease protects concurrent workers."""
        if source not in self.enabled() or not 1 <= limit <= 100:
            raise ValueError('Filesystem discovery source or limit not authorized')
        root = Path(self.runtime.sources()[source]).resolve(strict=True)
        if not root.is_dir():
            raise ValueError('Filesystem discovery source unavailable')
        now, owner = self.clock(), uuid.uuid4().hex
        with self.runtime.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO filesystem_discovery_sources(source) VALUES(?)', (source,))
            row = db.execute('SELECT next_scan,owner,lease_until FROM filesystem_discovery_sources WHERE source=?',
                             (source,)).fetchone()
            if row[0] > now or (row[1] and row[2] > now):
                return {'state': 'waiting', 'registered': 0}
            db.execute('UPDATE filesystem_discovery_sources SET owner=?,lease_until=? WHERE source=?',
                       (owner, now + 300, source))
            if not db.execute('SELECT 1 FROM filesystem_discovery_dirs WHERE source=? LIMIT 1', (source,)).fetchone():
                db.execute('INSERT INTO filesystem_discovery_dirs(source,directory) VALUES(?,?)', (source, ''))
            directory = db.execute("""SELECT directory,cursor FROM filesystem_discovery_dirs
                WHERE source=? AND done=0 ORDER BY directory LIMIT 1""", (source,)).fetchone()
        registered = 0
        try:
            if not directory:
                with self.runtime.db() as db:
                    db.execute('DELETE FROM filesystem_discovery_dirs WHERE source=?', (source,))
                    db.execute('UPDATE filesystem_discovery_sources SET next_scan=? WHERE source=? AND owner=?',
                               (self.clock() + 60, source, owner))
                return {'state': 'complete', 'registered': 0}
            relative, cursor = directory
            path = root / relative
            if relative and (not path.exists() or path.is_symlink()):
                # A directory may disappear during a scan. Do not detach any
                # assets; a later full pass will discover it if it returns.
                if not root.is_dir():
                    raise ValueError('Filesystem discovery source unavailable')
                with self.runtime.db() as db:
                    db.execute('UPDATE filesystem_discovery_dirs SET done=1 WHERE source=? AND directory=?',
                               (source, relative))
                return {'state': 'advanced', 'registered': 0}
            if path.resolve(strict=True) != path or not path.is_relative_to(root):
                raise ValueError('Discovery directory changed')
            # Keep memory bounded even for a large directory. Revisit only the
            # current directory on resume; names added before its cursor are
            # picked up on the next scan.
            with os.scandir(path) as entries:
                def eligible():
                    for entry in entries:
                        if entry.name <= cursor or entry.name.startswith('.') or entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False) or (
                            entry.is_file(follow_symlinks=False) and Path(entry.name).suffix.lower() in VIDEO_EXTENSIONS
                        ):
                            yield entry.name, entry.is_dir(follow_symlinks=False)
                page = heapq.nsmallest(limit + 1, eligible())
            children = []
            for name, is_dir in page[:limit]:
                locator = str(Path(relative) / name)
                if is_dir:
                    children.append(locator)
                else:
                    checked = self.runtime.path(source, locator)
                    revision, _ = self.runtime.revision(checked)
                    with self.runtime.db() as db:
                        current = db.execute('SELECT id,revision FROM media_assets WHERE source=? AND locator=?',
                                             (source, locator)).fetchone()
                        metadata = current and db.execute('SELECT 1 FROM retrieval_records WHERE id=? AND revision=?',
                            ('asset:' + current[0], revision)).fetchone() if getattr(self.runtime, 'native', None) else None
                    if current and current[1] == revision and (metadata or not hasattr(self.runtime, 'native')):
                        continue
                    # The existing registration path validates the root and
                    # revision and updates existing catalog metadata.
                    self.runtime.register(source, locator)
                    registered += 1
            with self.runtime.db() as db:
                db.execute('BEGIN IMMEDIATE')
                lease = db.execute('SELECT owner FROM filesystem_discovery_sources WHERE source=?', (source,)).fetchone()
                if not lease or lease[0] != owner:
                    return {'state': 'superseded', 'registered': registered}
                for child in children:
                    db.execute('INSERT OR IGNORE INTO filesystem_discovery_dirs(source,directory) VALUES(?,?)',
                               (source, child))
                db.execute('UPDATE filesystem_discovery_dirs SET cursor=?,done=? WHERE source=? AND directory=?',
                           (page[min(len(page), limit)-1][0] if page else cursor, int(len(page) <= limit), source, relative))
            return {'state': 'advanced', 'registered': registered}
        finally:
            with self.runtime.db() as db:
                db.execute('UPDATE filesystem_discovery_sources SET owner=NULL,lease_until=0 WHERE source=? AND owner=?',
                           (source, owner))

    async def run(self):
        while True:
            for source in self.enabled():
                try:
                    await asyncio.to_thread(self.step, source)
                except (OSError, ValueError):
                    # An unavailable root is not evidence that its assets
                    # were deleted. Retry later without advancing the cursor.
                    continue
            await asyncio.sleep(2)
