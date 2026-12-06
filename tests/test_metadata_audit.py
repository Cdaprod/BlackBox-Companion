import copy
import json
import os
import tempfile
import unittest
from bridge.metadata_audit import SyntheticMutationAudit
from bridge.metadata_authorizations import PINS, request_intent
from bridge.metadata_comparison import compare
from bridge.metadata_proposals import digest
from test_metadata_comparison import proposal, observation


def fixture(n=1, outcome='verified'):
    p=proposal();p.update(asset_id='a'*64,proposal_id='b'*64,evidence_snapshot_id='c'*64)
    o=observation({'state':'empty','value':None},{'state':'observed','value':['Workshop','WORKSHOP']})
    o.update(observation_id='d'*64,metadata_fingerprint='e'*64)
    c=compare(p,o,100)
    intent=request_intent(c,{**{k:c[k] for k in PINS},'revision':'r1','confirmed':True,
                             'selection':{'caption':True,'keywords':['fabrication']}})
    approval={'record_id':f'{n:032x}','asset_id':p['asset_id'],'source_revision':'r1','state':'recorded',
              'intent':intent,'intent_id':digest(intent),'created_at':100,'expires_at':160,
              'execution_available':False,'writeback_allowed':False,'photos_mutated':False}
    r={'execution_id':f'{n+1000:032x}','grant_id':f'{n+2000:032x}','approval_record_id':approval['record_id'],
       'asset_id':p['asset_id'],'intent_id':approval['intent_id'],'revision_before':'r1',
       'revision_after':'r2' if outcome=='verified' else None,'started_at':101,'finished_at':103,
       'outcome':outcome,'submission_attempted':outcome in ('verified','submittedUnverified')}
    return approval,c,r


def read(row,n=1,caption='Suggested caption',words=None,revision='r2'):
    return {'read_id':f'{n+3000:032x}','receipt_id':row['receipt_id'],'asset_id':row['receipt']['asset_id'],
            'revision_before':revision,'revision_after':revision,'observed_at':104,'caption':caption,
            'keywords':['fabrication','WORKSHOP','Workshop'] if words is None else words}


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.now=105;self.audit=SyntheticMutationAudit(synthetic_only=True,clock=lambda:self.now)
        self.addCleanup(self.audit.close)

    def test_reported_match_not_verification(self):
        args=fixture();row=self.audit.record(*args)
        self.assertEqual(row['state'],'provider_reported_match_unverified');self.assertIsNone(row['verification_id'])
        self.assertTrue(row['reconciliation']['invalidate_prior_metadata_evidence'])
        final=self.audit.verify(row['execution_id'],read(row))
        self.assertEqual(final['state'],'synthetic_values_match');self.assertNotEqual(final['receipt_id'],final['verification_id'])
        for flag in ('live_provider_verified','photos_mutated','execution_available','writeback_allowed','media_written','render_authorized','publishing_allowed'):self.assertIs(final[flag],False)
        self.assertFalse(final['reconciliation']['registry_update_allowed'])
        self.assertEqual(final['reconciliation']['revision_policy'],'rediscovery_required')
        for value in ('Suggested caption','fabrication','Workshop'):self.assertNotIn(value,json.dumps(final))
        self.assertEqual(self.audit.record(*args),final)
        self.assertEqual(self.audit.status(row['execution_id']),final)
        self.assertNotEqual(final['baseline_values_hash'],final['expected_values_hash'])
        with self.assertRaises(ValueError):self.audit.status('f'*32)
        self.assertEqual(self.audit.verify(row['execution_id'],read(row)),final)

    def test_uncertain_and_conflicting_receipts(self):
        for n,caption,words,rev,expected in [(1,'Suggested caption',None,'r2','synthetic_values_match_after_uncertain'),(2,None,['Workshop','WORKSHOP'],'r1','synthetic_baseline_observed_after_attempt'),(3,'Other',['fabrication'],'r2','synthetic_metadata_conflict')]:
            row=self.audit.record(*fixture(n,'submittedUnverified'))
            self.assertEqual(row['state'],'uncertain_completion')
            self.assertEqual(self.audit.verify(row['execution_id'],read(row,n,caption,words,rev))['state'],expected)
        row=self.audit.record(*fixture(4));self.assertEqual(self.audit.verify(row['execution_id'],read(row,4,revision='r3'))['state'],'synthetic_revision_conflict')
        row=self.audit.record(*fixture(5));self.assertEqual(self.audit.verify(row['execution_id'],read(row,5,revision='r2',words=['fabrication','Workshop']))['state'],'synthetic_metadata_conflict')

    def test_pre_submission_outcomes(self):
        for n,outcome in enumerate(('denied','busy','replay','cancelledBeforeSubmission','conflictBeforeSubmission','unavailableBeforeSubmission'),1):
            row=self.audit.record(*fixture(n,outcome))
            self.assertEqual(row['state'],'pre_submission_conflict' if outcome=='conflictBeforeSubmission' else 'pre_submission_rejected')
            self.assertEqual(row['reconciliation']['refresh_current_reference'],outcome=='conflictBeforeSubmission')
            with self.assertRaises(ValueError):self.audit.verify(row['execution_id'],read(row,n))

    def test_exact_binding_and_input_rejection(self):
        a,c,r=fixture()
        for changes in ({'submission_attempted':1},{'revision_after':None},{'intent_id':'f'*64},{'revision_before':'r9'},{'started_at':160},{'finished_at':106},{'extra':'x'},{'execution_id':r['grant_id']}):
            with self.assertRaises(ValueError):self.audit.record(a,c,{**r,**changes})
        bad=copy.deepcopy(a);bad['intent']['fields']['caption']['result_hash']='f'*64;bad['intent_id']=digest(bad['intent'])
        with self.assertRaises(ValueError):self.audit.record(bad,c,{**r,'intent_id':bad['intent_id']})
        with self.assertRaises(ValueError):self.audit.record(a,{**c,'caption':{}},r)
        row=self.audit.record(a,c,r)
        for changes in ({'revision_before':'r9'},{'observed_at':102},{'observed_at':106},{'receipt_id':'f'*64},{'asset_id':'f'*64},{'read_id':r['grant_id']},{'keywords':['x','x']}):
            with self.assertRaises(ValueError):self.audit.verify(r['execution_id'],{**read(row),**changes})
        self.audit.verify(r['execution_id'],read(row))
        with self.assertRaises(ValueError):self.audit.verify(r['execution_id'],read(row,2))

    def test_durable_replay_capacity_and_expiry(self):
        with self.assertRaises(ValueError):SyntheticMutationAudit()
        with tempfile.TemporaryDirectory() as d:
            path=os.path.join(d,'audit.sqlite');args=fixture()
            ledger=SyntheticMutationAudit(path,synthetic_only=True,clock=lambda:self.now,capacity=1)
            row=ledger.record(*args);ledger.close()
            ledger=SyntheticMutationAudit(path,synthetic_only=True,clock=lambda:self.now,capacity=1)
            try:
                self.assertEqual(ledger.record(*args),row)
                for changes in ({'outcome':'submittedUnverified','revision_after':None},{'execution_id':'9'*32},{'grant_id':'8'*32}):
                    with self.assertRaises(ValueError):ledger.record(args[0],args[1],{**args[2],**changes})
                with self.assertRaises(ValueError):ledger.record(*fixture(2))
                self.now=403
                with self.assertRaises(ValueError):ledger.verify(row['execution_id'],read(row))
                self.assertEqual(ledger.record(*args),row)
                self.assertEqual(ledger.db.execute('SELECT count(*) FROM synthetic_mutation_audit').fetchone()[0],1)
            finally:ledger.close()
        self.now=403
        with self.assertRaises(ValueError):self.audit.record(*fixture())

    def test_same_revision_requires_refresh_and_duplicate_read_identity(self):
        a,c,r=fixture();r['revision_after']='r1';row=self.audit.record(a,c,r)
        self.assertEqual(self.audit.verify(row['execution_id'],read(row,revision='r1'))['state'],'synthetic_values_match')
        second=self.audit.record(*fixture(2))
        with self.assertRaises(ValueError):self.audit.verify(second['execution_id'],read(second))
        self.now=104
        with self.assertRaises(ValueError):self.audit.verify(second['execution_id'],read(second,2))
