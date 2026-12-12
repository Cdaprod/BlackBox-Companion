"""Isolated SQLite exercise of the actual Production.replenish_project_demand.

Uses a temporary in-memory relationship ledger and fake owner-policy facade.
No media, production database or native agent is accessed.
"""
import json
import sqlite3
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

try:
    import bridge.production as production
except ImportError:
    import production


def source(asset, *records):
    return {"asset_id":asset,"revision":"r1",
            "evidence":[{"record_id":record,"channel":"text"} for record in records]}


class RefinementReconciliation(unittest.TestCase):
    def setUp(self):
        self.connection=sqlite3.connect(":memory:",isolation_level=None)
        self.connection.executescript("""
            CREATE TABLE contextual_relationships(
                id TEXT PRIMARY KEY, kind TEXT, partition_key TEXT,
                payload TEXT, state TEXT, updated REAL);
        """)
        self.original=[source("a","visual-a"),source("b","visual-b")]
        self.preview=self.original+[source("c","visual-c")]
        self.key=production.discovery_identity({
            "kind":"contextual_collection_candidate","sources":self.original})
        self.connection.execute(
            "INSERT INTO contextual_relationships VALUES(?,?,?,?,?,?)",
            (self.key,"contextual_collection_candidate","project-root",
             json.dumps({"kind":"contextual_collection_candidate","sources":self.original}),"current",1))
        @contextmanager
        def db():
            try:
                yield self.connection
            finally:
                self.connection.commit()
        self.writes=0
        def save_context(db,preview,query,automatic_parent=None):
            self.writes+=1
            payload={"kind":"contextual_collection_candidate",
                     "automatic_refinement":True,"refines_group_id":automatic_parent,
                     "sources":preview["sources"]}
            ident=production.discovery_identity(payload)
            db.execute("""UPDATE contextual_relationships SET state='superseded'
                WHERE json_extract(payload,'$.refines_group_id')=? AND state='current'""",
                (automatic_parent,))
            db.execute("INSERT OR REPLACE INTO contextual_relationships VALUES(?,?,?,?,?,?)",
                (ident,"contextual_collection_candidate","automatic",
                 json.dumps(payload),"current",self.writes+10))
            return ident
        self.worker=production.Production.__new__(production.Production)
        self.worker.r=SimpleNamespace(db=db,native=SimpleNamespace(maintenance=False))
        self.worker.editorial=SimpleNamespace(_policy=lambda db:{"enabled":True,"semantic_enrichment":True})
        self.worker.relationship_ledger=SimpleNamespace(save_context=save_context)
        self.worker.expand_saved_group=lambda key:{"query":"project","sources":self.preview}
        self.worker._project_demand=lambda preview,limit=6:{"priority_recorded":0}
        self.worker._project_replenish_after=0
        self.worker._project_replenish_cursor=0
        self.policy=patch.object(production,"relationship_policy",return_value={})
        self.valid=patch.object(production.RelationshipLedger,"valid",return_value=True)
        self.policy.start();self.valid.start()

    def tearDown(self):
        self.valid.stop();self.policy.stop()
        self.connection.close()

    def run_reconciliation(self):
        self.worker._project_replenish_after=0
        self.worker._project_replenish_cursor=0
        self.assertEqual(self.worker.replenish_project_demand(),0)

    def current_auto(self):
        return self.connection.execute("""SELECT id,updated,payload FROM contextual_relationships
            WHERE state='current' AND json_extract(payload,'$.automatic_refinement')=1""").fetchall()

    def test_same_evidence_produces_no_new_revision_or_timestamp_write(self):
        self.run_reconciliation()
        old=self.current_auto()
        self.assertEqual(len(old),1)
        self.assertEqual(self.writes,1)
        self.run_reconciliation()
        self.assertEqual(self.current_auto(),old)
        self.assertEqual(self.writes,1)

    def test_new_speech_on_existing_source_creates_single_new_variant(self):
        self.run_reconciliation()
        previous=self.current_auto()[0][0]
        self.preview=[source("a","visual-a","speech-a"),self.original[1],source("c","visual-c")]
        self.run_reconciliation()
        latest=self.current_auto()
        self.assertEqual(len(latest),1)
        self.assertNotEqual(latest[0][0],previous)
        self.assertEqual(self.writes,2)
        self.assertEqual(self.connection.execute(
            "SELECT state FROM contextual_relationships WHERE id=?",(self.key,)).fetchone()[0],"current")
        self.assertEqual(self.connection.execute(
            "SELECT state FROM contextual_relationships WHERE id=?",(previous,)).fetchone()[0],"superseded")
        self.run_reconciliation()
        self.assertEqual(self.writes,2)

    def test_evidence_withdrawal_to_original_retires_auto_without_mutating_root(self):
        self.run_reconciliation()
        self.preview=self.original
        self.run_reconciliation()
        self.assertEqual(self.current_auto(),[])
        self.assertEqual(self.writes,1)
        self.assertEqual(self.connection.execute(
            "SELECT state FROM contextual_relationships WHERE id=?",(self.key,)).fetchone()[0],"current")

if __name__=="__main__":
    unittest.main()
