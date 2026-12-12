"""SQLite-isolated validation of owner and revision-scoped vector counts."""
import json
import sqlite3
import unittest
try:
    from bridge.native_intelligence_inspection import scoped_vector_count
except ImportError:
    from native_intelligence_inspection import scoped_vector_count


class ScopedVectors(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.executescript("""
            CREATE TABLE indexing_policy(id INTEGER PRIMARY KEY,payload TEXT);
            CREATE TABLE media_agents(id TEXT PRIMARY KEY,revoked INTEGER);
            CREATE TABLE media_assets(id TEXT PRIMARY KEY,revision TEXT,source TEXT);
            CREATE TABLE native_assets(agent_id TEXT,asset_id TEXT,payload TEXT);
            CREATE TABLE retrieval_records(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,
                provider TEXT,vector BLOB);
            CREATE TABLE context_nodes(node_id TEXT PRIMARY KEY,active INTEGER);
        """)
        self.db.execute("INSERT INTO indexing_policy VALUES(1,?)",
            (json.dumps({"include_screen_media":False,"asset_ids":[]}),))
        self.db.executemany("INSERT INTO media_agents VALUES(?,?)",[("owner",0),("foreign",0)])
        self.db.executemany("INSERT INTO media_assets VALUES(?,?,'apple_photos')",
            [("a","r1"),("screen","r1"),("foreign-source","r1"),("stale","r2")])
        for owner,asset,revision,kind in [
            ("owner","a","r1","camera"),("owner","screen","r1","screen_recording"),
            ("foreign","foreign-source","r1","camera"),("owner","stale","r1","camera")]:
            payload={"revision":revision,"media_type":"video","duration":12,"capture_kind":kind}
            self.db.execute("INSERT INTO native_assets VALUES(?,?,?)",(owner,asset,json.dumps(payload)))
        for record,asset,revision in [
            ("a:0","a","r1"),("a:1","a","r1"),
            ("a:inactive","a","r1"),("screen:0","screen","r1"),
            ("foreign:0","foreign-source","r1"),("stale:0","stale","r1")]:
            self.db.execute("INSERT INTO retrieval_records VALUES(?,?,?,'apple_photos',?)",
                (record,asset,revision,b"vector"))
        self.db.execute("INSERT INTO context_nodes VALUES('a:inactive',0)")
    def tearDown(self):
        self.db.close()
    def test_only_current_authorized_active_video_vectors_are_counted(self):
        self.assertEqual(scoped_vector_count(self.db,"owner"),2)
        self.assertEqual(scoped_vector_count(self.db,"foreign"),1)
    def test_screen_inclusion_respects_current_policy(self):
        self.db.execute("UPDATE indexing_policy SET payload=? WHERE id=1",
            (json.dumps({"include_screen_media":True,"asset_ids":[]}),))
        self.assertEqual(scoped_vector_count(self.db,"owner"),3)
    def test_policy_asset_scope_further_restricts(self):
        self.db.execute("UPDATE indexing_policy SET payload=? WHERE id=1",
            (json.dumps({"include_screen_media":False,"asset_ids":["screen"]}),))
        self.assertEqual(scoped_vector_count(self.db,"owner"),0)
    def test_revoked_agent_loses_all_vector_access(self):
        self.db.execute("UPDATE media_agents SET revoked=1 WHERE id='owner'")
        self.assertEqual(scoped_vector_count(self.db,"owner"),0)


if __name__=="__main__":
    unittest.main()
