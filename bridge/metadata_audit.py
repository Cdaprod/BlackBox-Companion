"""Isolated synthetic receipt ledger; no routes, grant issuer, or live registry writes."""
import json
import math
import sqlite3
import time

try:
    from .metadata_authorizations import PINS, hex_id, request_intent
    from .metadata_observations import valid_value, text_value
    from .metadata_proposals import digest
except ImportError:
    from metadata_authorizations import PINS, hex_id, request_intent
    from metadata_observations import valid_value, text_value
    from metadata_proposals import digest

PRE = frozenset(('denied','busy','replay','cancelledBeforeSubmission','conflictBeforeSubmission','unavailableBeforeSubmission'))
POST = frozenset(('verified','submittedUnverified'))
LIMIT = 200
WINDOW = 300


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def revision(value):
    return text_value(value, 800) and len(value) <= 200


def values_hash(caption, words):
    if caption is not None and not valid_value('caption',caption): raise ValueError('Invalid caption')
    if not isinstance(words,list) or (words and not valid_value('keywords',words)): raise ValueError('Invalid keywords')
    return digest({'caption':caption,'keywords':sorted(words)})


def expected(approval, current):
    """Reconstruct a historical fixture, not a current authorization decision."""
    intent=approval['intent']; fields=intent['fields']
    if (approval['state']!='recorded' or approval['intent_id']!=digest(intent)
        or approval['asset_id']!=current['asset_id'] or approval['source_revision']!=current['source_revision']
        or not hex_id(approval['record_id'],32) or not hex_id(current['asset_id'])
        or current['comparison_id']!=digest({k:v for k,v in current.items() if k not in ('comparison_id','checked_at')})
        or not all(approval.get(k) is False for k in ('execution_available','writeback_allowed','photos_mutated'))
        or not all(current.get(k) is False for k in ('live_provider_verified','writeback_allowed','media_written','render_authorized','publishing_allowed'))):
        raise ValueError('Invalid synthetic approval snapshot')
    c,k=current['caption'],current['keywords']
    if c['native']['state'] not in ('empty','observed') or k['native']['state'] not in ('empty','observed'):
        raise ValueError('Both native baselines required')
    caption=c['native']['value']; words=k['native']['value'] if k['native']['state']=='observed' else []
    if ((c['native']['state']=='empty' and caption is not None) or (c['native']['state']=='observed' and caption is None)
        or (k['native']['state']=='empty' and k['native']['value'] is not None) or (k['native']['state']=='observed' and not words)):
        raise ValueError('Invalid caption baseline')
    indices=fields.get('keywords',{}).get('candidate_indices',[])
    if not isinstance(indices,list) or any(type(i) is not int or not 0<=i<len(k['additions']) for i in indices):
        raise ValueError('Invalid candidate indices')
    additions=[k['additions'][i]['value'] for i in indices]
    body={**{pin:current[pin] for pin in PINS},'revision':current['source_revision'],'confirmed':True,
          'selection':{'caption':'caption' in fields,'keywords':additions}}
    if request_intent(current,body)!=intent: raise ValueError('Intent mismatch')
    before=values_hash(caption,words)
    after=values_hash(c['proposal']['value'] if 'caption' in fields else caption,words+additions)
    return before,after


class SyntheticMutationAudit:
    """Scratch ledger only. Capacity fails closed rather than forgetting replay IDs."""
    def __init__(self,path=':memory:',*,synthetic_only=False,clock=time.time,capacity=LIMIT):
        if synthetic_only is not True or type(capacity) is not int or not 1<=capacity<=LIMIT:
            raise ValueError('Explicit synthetic ledger required')
        self.clock,self.capacity=clock,capacity
        self.db=sqlite3.connect(path)
        self.db.row_factory=sqlite3.Row
        self.db.executescript('''CREATE TABLE IF NOT EXISTS synthetic_mutation_audit(
            execution_id TEXT PRIMARY KEY, approval_id TEXT NOT NULL UNIQUE,
            grant_id TEXT NOT NULL UNIQUE, receipt_id TEXT NOT NULL UNIQUE,
            receipt TEXT NOT NULL, baseline_hash TEXT NOT NULL, expected_hash TEXT NOT NULL,
            recorded_at REAL NOT NULL, verification_id TEXT UNIQUE, verification TEXT);''')

    def close(self): self.db.close()

    def _row(self,key):
        return self.db.execute('SELECT * FROM synthetic_mutation_audit WHERE execution_id=?',(key,)).fetchone()

    def _view(self,row):
        r=json.loads(row['receipt']); v=json.loads(row['verification']) if row['verification'] else None
        outcome=r['outcome']
        if outcome in PRE:
            state='pre_submission_conflict' if outcome=='conflictBeforeSubmission' else 'pre_submission_rejected'
        elif v:
            state=v['state']
        else:
            state='provider_reported_match_unverified' if outcome=='verified' else 'uncertain_completion'
        invalidate=r['submission_attempted'] or outcome=='conflictBeforeSubmission'
        return {'schema_version':1,'basis':'synthetic_only','execution_id':r['execution_id'],
                'approval_record_id':r['approval_record_id'],'intent_id':r['intent_id'],'grant_id':r['grant_id'],
                'receipt_id':row['receipt_id'],'receipt':r,'recorded_at':row['recorded_at'],
                'baseline_values_hash':row['baseline_hash'],'expected_values_hash':row['expected_hash'],
                'verification_id':row['verification_id'],'verification':v,'state':state,
                'reconciliation':{'invalidate_prior_metadata_evidence':invalidate,
                    'invalidate_prior_approval':True,'refresh_current_reference':invalidate,
                    'revision_policy':'rediscovery_required' if invalidate else 'no_revision_change_inferred',
                    'registry_update_allowed':False,'carry_forward_semantic_or_render_evidence':False},
                'live_provider_verified':False,'photos_mutated':False,'execution_available':False,
                'writeback_allowed':False,'media_written':False,'render_authorized':False,'publishing_allowed':False}

    def status(self,execution_id):
        if not hex_id(execution_id,32): raise ValueError('Invalid execution identity')
        row=self._row(execution_id)
        if not row: raise ValueError('Unknown execution')
        return self._view(row)

    def record(self,approval,current,receipt):
        keys={'execution_id','grant_id','approval_record_id','intent_id','asset_id','revision_before','revision_after',
              'started_at','finished_at','outcome','submission_attempted'}
        if (not isinstance(receipt,dict) or set(receipt)!=keys
            or not all(hex_id(receipt[k],32) for k in ('execution_id','grant_id','approval_record_id'))
            or len({receipt[k] for k in ('execution_id','grant_id','approval_record_id')})!=3
            or not all(hex_id(receipt[k]) for k in ('intent_id','asset_id'))
            or not revision(receipt['revision_before']) or not isinstance(receipt['outcome'],str)
            or receipt['outcome'] not in PRE|POST or type(receipt['submission_attempted']) is not bool
            or receipt['submission_attempted']!=(receipt['outcome'] in POST)
            or (not revision(receipt['revision_after']) if receipt['outcome']=='verified' else receipt['revision_after'] is not None)
            or not all(finite(receipt[k]) for k in ('started_at','finished_at'))): raise ValueError('Invalid synthetic receipt')
        r=receipt; before,after=expected(approval,current)
        if (r['approval_record_id']!=approval['record_id'] or r['intent_id']!=approval['intent_id']
            or r['asset_id']!=approval['asset_id'] or r['revision_before']!=approval['source_revision']):
            raise ValueError('Receipt identity mismatch')
        receipt_id=digest({'schema_version':1,'basis':'synthetic_only','receipt':r,'baseline_hash':before,'expected_hash':after})
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            prior=self._row(r['execution_id'])
            if prior:
                if prior['receipt_id']!=receipt_id: raise ValueError('Conflicting execution replay')
                return self._view(prior)
            now=self.clock()
            if (not all(finite(x) for x in (now,approval['created_at'],approval['expires_at'],current['checked_at']))
                or not approval['created_at']<=current['checked_at']<=r['started_at']<approval['expires_at']
                or not finite(current['native_expires_at']) or approval['expires_at']>min(approval['created_at']+60,current['native_expires_at'])
                or not r['started_at']<=r['finished_at']<=now or now-r['finished_at']>=WINDOW):
                raise ValueError('Synthetic receipt outside audit window')
            if self.db.execute('SELECT 1 FROM synthetic_mutation_audit WHERE approval_id=? OR grant_id=?',(r['approval_record_id'],r['grant_id'])).fetchone():
                raise ValueError('Approval or grant already recorded')
            if self.db.execute('SELECT count(*) FROM synthetic_mutation_audit').fetchone()[0]>=self.capacity:
                raise ValueError('Synthetic audit capacity reached')
            self.db.execute('INSERT INTO synthetic_mutation_audit VALUES(?,?,?,?,?,?,?,?,NULL,NULL)',
                (r['execution_id'],r['approval_record_id'],r['grant_id'],receipt_id,json.dumps(r),before,after,now))
            return self._view(self._row(r['execution_id']))

    def verify(self,execution_id,read):
        keys={'read_id','receipt_id','asset_id','revision_before','revision_after','observed_at','caption','keywords'}
        if (not isinstance(read,dict) or set(read)!=keys or not hex_id(execution_id,32)
            or not hex_id(read['read_id'],32) or not all(hex_id(read[k]) for k in ('receipt_id','asset_id'))
            or not revision(read['revision_before']) or read['revision_before']!=read['revision_after']
            or not finite(read['observed_at'])): raise ValueError('Invalid synthetic verification read')
        fingerprint=values_hash(read['caption'],read['keywords'])
        proof={k:v for k,v in read.items() if k not in ('caption','keywords')}
        proof['values_hash']=fingerprint
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row=self._row(execution_id)
            if not row: raise ValueError('Unknown execution')
            r=json.loads(row['receipt'])
            if (not r['submission_attempted'] or read['receipt_id']!=row['receipt_id'] or read['asset_id']!=r['asset_id']
                or read['read_id'] in (r['execution_id'],r['grant_id'],r['approval_record_id'])): raise ValueError('Read identity mismatch')
            verification_id=digest({'schema_version':1,'basis':'synthetic_only','execution_id':execution_id,'read':proof})
            if row['verification_id']:
                if row['verification_id']!=verification_id: raise ValueError('Conflicting verification replay')
                return self._view(row)
            now=self.clock()
            if (not finite(now) or not r['finished_at']<=read['observed_at']<=now or now<row['recorded_at']
                or now-r['finished_at']>=WINDOW): raise ValueError('Verification window expired')
            if self.db.execute('SELECT 1 FROM synthetic_mutation_audit WHERE json_extract(verification,\'$.read_id\')=?',(read['read_id'],)).fetchone():
                raise ValueError('Verification read already recorded')
            if r['revision_after'] is not None and read['revision_after']!=r['revision_after']:
                state='synthetic_revision_conflict'
            elif fingerprint==row['expected_hash']:
                state='synthetic_values_match' if r['outcome']=='verified' else 'synthetic_values_match_after_uncertain'
            elif fingerprint==row['baseline_hash']:
                state='synthetic_baseline_observed_after_attempt'
            else: state='synthetic_metadata_conflict'
            proof['state']=state;proof['verified_at']=now
            self.db.execute('UPDATE synthetic_mutation_audit SET verification_id=?,verification=? WHERE execution_id=?',
                            (verification_id,json.dumps(proof),execution_id))
            return self._view(self._row(execution_id))
