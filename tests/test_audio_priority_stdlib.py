"""Executable stdlib regression for the real native audio SQL admission query.

Runs in isolated in-memory SQLite. No Photos access, source downloads or
runtime mutation. Protects operator-demand priority and source cooldown gates.
"""
import ast
import json
import pathlib
import sqlite3
import textwrap
import time
import unittest


def claim_query():
    source=pathlib.Path(__file__).resolve().parents[1].joinpath('bridge/transcription.py').read_text()
    tree=ast.parse(source)
    candidates=[
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute)
        and node.func.attr=='execute' and node.args
        and isinstance(node.args[0],ast.Constant) and isinstance(node.args[0].value,str)
        and 'SELECT n.asset_id' in node.args[0].value
        and 'FROM native_assets n' in node.args[0].value
    ]
    if len(candidates)!=1:raise AssertionError('NativeAudio.claim query must be unique')
    return candidates[0]


class DemandAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.executescript("""
          CREATE TABLE media_agents(id TEXT PRIMARY KEY,revoked INTEGER);
          CREATE TABLE media_assets(id TEXT PRIMARY KEY,revision TEXT,source TEXT);
          CREATE TABLE native_assets(agent_id TEXT,asset_id TEXT,local_id TEXT,payload TEXT);
          CREATE TABLE audio_chunks(owner TEXT,asset TEXT,revision TEXT,start_us INTEGER,end_us INTEGER,
            state TEXT,epoch INTEGER,next_attempt REAL);
          CREATE TABLE intelligence_demand(owner TEXT,asset_id TEXT,revision TEXT,expires REAL);
          CREATE TABLE source_acquisition_failures(agent_id TEXT,asset_id TEXT,revision TEXT,
            reason TEXT,next_attempt REAL);
          CREATE TABLE media_analysis(key TEXT,asset_id TEXT,revision TEXT,updated REAL,state TEXT);
          CREATE TABLE native_jobs(key TEXT,agent_id TEXT,payload TEXT);
          CREATE TABLE indexing_progress(asset_id TEXT,revision TEXT,state TEXT);
          CREATE TABLE semantic_enrichment(asset_id TEXT,revision TEXT,state TEXT);
          CREATE TABLE temporal_depth_jobs(asset_id TEXT,revision TEXT,state TEXT);
        """)
        self.db.execute("INSERT INTO media_agents VALUES('owner',0)")
        for asset in ('local','demanded'):
            self.db.execute("INSERT INTO media_assets VALUES(?,'r1','apple_photos')",(asset,))
            self.db.execute("INSERT INTO native_assets VALUES('owner',?,?,?)",(asset,asset,json.dumps({
                'media_type':'video','duration':20,'revision':'r1','capture_kind':'camera'})))
        self.now=time.time()
        self.db.execute("INSERT INTO source_acquisition_failures VALUES('owner','demanded','r1','network_required',0)")
        self.db.execute("INSERT INTO intelligence_demand VALUES('owner','demanded','r1',?)",(self.now+600,))
    def tearDown(self):
        self.db.close()
    def offers(self):
        return self.db.execute(claim_query(),(
            self.now,1,'owner',False,self.now,True,True,'[]',1,self.now)).fetchall()

    def test_live_demand_takes_priority_over_cheaper_undemanded_source(self):
        rows=self.offers()
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0][0],'demanded')
        self.assertEqual(rows[0][5],1)
        self.assertEqual(rows[0][6],1) # Prior acquisition risk remains explicit.
        self.assertEqual(rows[1][0],'local')

    def test_expired_interest_reverts_to_local_first(self):
        self.db.execute("UPDATE intelligence_demand SET expires=?",(self.now-1,))
        self.assertEqual(self.offers()[0][0],'local')

    def test_retry_cooldown_prevents_risky_demand_admission(self):
        self.db.execute("INSERT INTO audio_chunks VALUES('owner','demanded','r1',0,20000000,'retry_pending',1,?)",(self.now+600,))
        self.assertEqual([r[0] for r in self.offers()],['local'])

    def test_stopped_source_cannot_override_operator_policy(self):
        self.db.execute("INSERT INTO semantic_enrichment VALUES('demanded','r1','stopped')")
        self.assertEqual([r[0] for r in self.offers()],['local'])


if __name__=='__main__':
    unittest.main()
