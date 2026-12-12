"""Durable, single-account inventory. Remote identifiers are required, never guessed."""
from __future__ import annotations
import csv
import io
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Video(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=200)
    filename: str = Field(min_length=1, max_length=500)
    collection: Literal['submitted', 'workspace']
    title: str = Field(default='', max_length=1000)
    description: str = Field(default='', max_length=10000)
    keywords: list[str] = Field(default_factory=list, max_length=200)
    status: str = Field(default='', max_length=200)
    batch: str = Field(default='', max_length=500)
    thumbnail_url: str = Field(default='', max_length=500000)
    metadata: dict = Field(default_factory=dict)


class Snapshot(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source: str = Field(min_length=1, max_length=200)
    observed_at: datetime
    collection: Literal['submitted', 'workspace']
    expected_total: int = Field(ge=0, le=100000)
    videos: list[Video] = Field(max_length=100000)
    earnings: dict[str, str] | None = None


def now():
    return datetime.now(timezone.utc).isoformat()


class Inventory:
    def __init__(self, path=None):
        self.path = Path(path or os.getenv('INVENTORY_DB', '.blackbox/inventory.sqlite3'))
        self._schema_ready=False
        self._schema_lock=threading.Lock()

    def connect(self):
        if not self._schema_ready:self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        db=sqlite3.connect(self.path,timeout=30)
        db.row_factory=sqlite3.Row
        if not self._schema_ready:
            with self._schema_lock:
                if not self._schema_ready:
                    # Local authoritative database: readers must not wait behind indexing writes.
                    db.execute('PRAGMA journal_mode=WAL')
                    db.executescript('''
                    CREATE TABLE IF NOT EXISTS portal_details (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload TEXT NOT NULL, observed_at TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS videos (id TEXT PRIMARY KEY, collection TEXT NOT NULL,
                      payload TEXT NOT NULL, observed_at TEXT NOT NULL, synced_at TEXT NOT NULL, present INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS syncs (id INTEGER PRIMARY KEY, source TEXT, collection TEXT,
                      observed_at TEXT, synced_at TEXT, count INTEGER);
                    CREATE TABLE IF NOT EXISTS portal_sync_policy (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS earnings (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT,
                      observed_at TEXT, source TEXT);
                    ''')
                    self._schema_ready=True
        return db

    def cached_details(self, asset_id, fingerprint, max_age=86400):
        db = self.connect()
        try:
            row = db.execute('SELECT payload, observed_at FROM portal_details WHERE id=? AND fingerprint=?', (asset_id, fingerprint)).fetchone()
            if row and (datetime.now(timezone.utc)-datetime.fromisoformat(row['observed_at'])).total_seconds() < max_age:
                return json.loads(row['payload'])
            return None
        finally:
            db.close()

    def cache_details(self, asset_id, fingerprint, details):
        db = self.connect()
        try:
            with db:
                db.execute('INSERT OR REPLACE INTO portal_details VALUES (?,?,?,?)', (asset_id, fingerprint, json.dumps(details), now()))
        finally:
            db.close()

    def sync(self, snapshot: Snapshot):
        return self.sync_batch([snapshot])[0]

    def sync_batch(self, snapshots):
        # One SQLite transaction across submitted, workspace and earnings.
        validated = []
        for snapshot in snapshots:
            ids = [v.id for v in snapshot.videos]
            if len(ids) != len(set(ids)) or len(ids) != snapshot.expected_total:
                raise ValueError('Incomplete snapshot or duplicate remote IDs; inventory was not changed')
            if any(v.collection != snapshot.collection for v in snapshot.videos):
                raise ValueError('Snapshot contains another collection')
            if snapshot.observed_at.tzinfo is None:
                raise ValueError('observed_at must include a timezone')
            if snapshot.observed_at > datetime.now(timezone.utc):
                raise ValueError('Snapshot cannot be dated in the future')
            validated.append((snapshot, snapshot.observed_at.astimezone(timezone.utc).isoformat()))
        collections = [s.collection for s, _ in validated]
        all_ids = [v.id for s, _ in validated for v in s.videos]
        if len(collections) != len(set(collections)) or len(all_ids) != len(set(all_ids)):
            raise ValueError('Capture repeats a collection or includes the same asset in multiple collections')
        stamp, results = now(), []
        db = self.connect()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                for snapshot, observed in validated:
                    latest = db.execute('SELECT observed_at FROM syncs WHERE collection=? ORDER BY observed_at DESC LIMIT 1', (snapshot.collection,)).fetchone()
                    if latest and observed < latest['observed_at']:
                        raise ValueError('Snapshot is older than the current inventory')
                    db.execute('UPDATE videos SET present=0 WHERE collection=?', (snapshot.collection,))
                    for video in snapshot.videos:
                        previous = db.execute('SELECT observed_at FROM videos WHERE id=?', (video.id,)).fetchone()
                        if previous and previous['observed_at'] > observed:
                            raise ValueError('Asset has a newer observation in another collection')
                        db.execute('INSERT OR REPLACE INTO videos VALUES (?,?,?,?,?,1)',
                                   (video.id, video.collection, video.model_dump_json(), observed, stamp))
                    db.execute('INSERT INTO syncs(source,collection,observed_at,synced_at,count) VALUES(?,?,?,?,?)',
                               (snapshot.source, snapshot.collection, observed, stamp, len(snapshot.videos)))
                    if snapshot.earnings is not None:
                        previous = db.execute('SELECT observed_at FROM earnings WHERE id=1').fetchone()
                        if not previous or observed >= previous['observed_at']:
                            db.execute('INSERT OR REPLACE INTO earnings VALUES(1,?,?,?)',
                                       (json.dumps(snapshot.earnings), observed, snapshot.source))
                    results.append({'count': len(snapshot.videos), 'collection': snapshot.collection, 'observed_at': observed, 'synced_at': stamp})
            return results
        finally:
            db.close()

    def list(self, collection=None, query='', offset=0, limit=100):
        if collection not in (None, 'submitted', 'workspace'):
            raise ValueError('Invalid collection')
        if not 0 <= offset or not 1 <= limit <= 1000:
            raise ValueError('offset must be positive and limit must be 1–1000')
        db = self.connect()
        try:
            rows = db.execute('SELECT * FROM videos WHERE present=1 ORDER BY id').fetchall()
            videos = [dict(json.loads(r['payload']), observed_at=r['observed_at'], synced_at=r['synced_at']) for r in rows]
            videos = [v for v in videos if (collection is None or v['collection'] == collection) and
                      query.casefold() in ' '.join([v['filename'], v['title'], v['description'], *v['keywords']]).casefold()]
            latest = db.execute('SELECT * FROM syncs ORDER BY id DESC LIMIT 10').fetchall()
            return {'total': len(videos), 'offset': offset, 'videos': videos[offset:offset+limit],
                    'sync_history': [dict(r) for r in latest]}
        finally:
            db.close()

    def creator_history(self,limit=20,offset=0):
        """Dated cached portfolio projection, without portal or thumbnail access."""
        if not 1<=limit<=50 or not 0<=offset<=1000000:raise ValueError('Invalid creator history page')
        db=self.connect()
        try:
            db.execute('BEGIN')
            collections=[]
            for collection in ('submitted','workspace'):
                latest=db.execute('SELECT observed_at,count FROM syncs WHERE collection=? ORDER BY observed_at DESC,id DESC LIMIT 1',(collection,)).fetchone()
                count=db.execute('SELECT count(*) FROM videos WHERE present=1 AND collection=?',(collection,)).fetchone()[0]
                collections.append({'collection':collection,'observed_at':latest['observed_at'] if latest else None,
                    'count':count,'snapshot_available':latest is not None})
            rows=db.execute("SELECT id,collection,payload,present,observed_at FROM videos ORDER BY observed_at DESC,id LIMIT ? OFFSET ?",(limit+1,offset)).fetchall()
            items=[]
            for row in rows[:limit]:
                record=json.loads(row['payload'])
                items.append({'external_id':row['id'],'collection':row['collection'],'title':record.get('title','')[:300],
                    'filename':record.get('filename','')[:300],'provider_status':record.get('status','')[:200],
                    'observed_at':row['observed_at'],'present_in_latest_snapshot':bool(row['present']),
                    'source':'cached_blackbox_portal_observation','publication_verified':False,
                    'local_source_lineage_verified':False})
            return {'collections':collections,'items':items,'next_offset':offset+limit if len(rows)>limit else None,
                    'provider':'blackbox','network_accessed':False,'publication_history_verified':False}
        finally:db.close()

    def get(self, video_id):
        db = self.connect()
        try:
            r = db.execute('SELECT * FROM videos WHERE id=?', (video_id,)).fetchone()
            if not r:
                raise ValueError('Video not found')
            return dict(json.loads(r['payload']), present=bool(r['present']), observed_at=r['observed_at'], synced_at=r['synced_at'])
        finally:
            db.close()

    def portal_sync_state(self):
        db = self.connect()
        try:
            row = db.execute('SELECT payload FROM portal_sync_policy WHERE id=1').fetchone()
            return json.loads(row['payload']) if row else {}
        finally:
            db.close()

    def save_portal_sync_state(self, state):
        db = self.connect()
        try:
            with db:
                db.execute('INSERT OR REPLACE INTO portal_sync_policy VALUES(1,?)', (json.dumps(state),))
        finally:
            db.close()

    def update_portal_earnings(self, values, observed_at):
        # Account-only observations never change portfolio membership or freshness.
        if not values:
            return
        db = self.connect()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                previous = db.execute('SELECT observed_at FROM earnings WHERE id=1').fetchone()
                if not previous or observed_at >= previous['observed_at']:
                    db.execute('INSERT OR REPLACE INTO earnings VALUES(1,?,?,?)',
                               (json.dumps(values), observed_at, 'authenticated BlackBox account summary'))
        finally:
            db.close()

    def earnings(self):
        db = self.connect()
        try:
            row = db.execute('SELECT * FROM earnings WHERE id=1').fetchone()
            return {'available': False, 'reason': 'No earnings snapshot synchronized'} if not row else {
                'available': True, 'values': json.loads(row['payload']), 'observed_at': row['observed_at'], 'source': row['source']}
        finally:
            db.close()

    def export(self, collection=None, format='json'):
        # Export the entire inventory, independent of display pagination.
        result = self.list(collection, limit=1000)
        videos = result['videos']
        while len(videos) < result['total']:
            videos.extend(self.list(collection, offset=len(videos), limit=1000)['videos'])
        if format == 'json':
            return json.dumps({'exported_at': now(), 'videos': videos}, ensure_ascii=False)
        if format != 'csv':
            raise ValueError('format must be json or csv')
        out = io.StringIO(newline='')
        writer = csv.writer(out)
        columns = ['id', 'collection', 'filename', 'title', 'description', 'keywords', 'status', 'batch', 'observed_at']
        writer.writerow(columns)
        for v in videos:
            cells = ['; '.join(v[c]) if c == 'keywords' else str(v[c]) for c in columns]
            # Prevent spreadsheet formula execution from untrusted portal fields.
            writer.writerow(["'" + x if x.lstrip().startswith(('=', '+', '-', '@')) else x for x in cells])
        return out.getvalue()

    def match(self, filenames):
        if len(filenames) > 10000:
            raise ValueError('At most 10000 filenames per request')
        videos = json.loads(self.export())['videos']
        index = {}
        for name in filenames:
            basename = name.replace('\\', '/').rsplit('/', 1)[-1].casefold()
            index.setdefault(basename, []).append(name)
        return {'method': 'filename only; candidates require verification, no filesystem access', 'matches': [
            {'id': v['id'], 'filename': v['filename'], 'candidates': index.get(v['filename'].casefold(), [])} for v in videos]}
