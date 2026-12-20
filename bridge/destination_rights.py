"""Owner recorded rights review, bound to an exact local deliverable review.

An attestation is evidence supplied by the operator, not independent legal
verification or permission to upload. No source visibility is changed.
"""
import hashlib
import json
import re
import time
import uuid


def source_lineage(lineage):
    hashes = lineage.get('source_content_sha256', {})
    if not isinstance(hashes, dict) or not hashes:
        raise ValueError('Source content lineage unavailable')
    revisions = {}

    def visit(node):
        if isinstance(node, dict):
            source = node.get('source')
            if 'asset_id' in node and 'revision' in node:
                source = node
            if isinstance(source, dict) and 'asset_id' in source and 'revision' in source:
                asset, revision = source['asset_id'], source['revision']
                if not isinstance(asset, str) or not isinstance(revision, str) or not revision:
                    raise ValueError('Invalid source revision')
                if asset in revisions and revisions[asset] != revision:
                    raise ValueError('Conflicting source revisions')
                revisions[asset] = revision
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(lineage.get('segments', []))
    visit(lineage.get('tracks', []))
    if set(hashes) != set(revisions) or any(not re.fullmatch(r'[a-f0-9]{64}', h or '') for h in hashes.values()):
        raise ValueError('Incomplete source revision lineage')
    return [{'asset_id': asset, 'revision': revisions[asset], 'sha256': hashes[asset]}
            for asset in sorted(hashes)]


class DestinationRights:
    def __init__(self, runtime, clock=time.time):
        self.r, self.clock = runtime, clock
        with runtime.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS destination_rights_reviews(
                id TEXT PRIMARY KEY, review_id TEXT NOT NULL, created REAL NOT NULL,
                payload TEXT NOT NULL)""")
            db.execute("""CREATE INDEX IF NOT EXISTS destination_rights_review_lookup
                ON destination_rights_reviews(review_id,created,id)""")

    def current(self, review):
        with self.r.db() as db:
            row = db.execute("""SELECT payload FROM destination_rights_reviews
                WHERE review_id=? ORDER BY created DESC, rowid DESC LIMIT 1""",
                (review['review_id'],)).fetchone()
        if not row:
            return {'state': 'not_reviewed', 'scope': self.scope(review), 'decisions': [],
                    'rights_cleared': False, 'publication_authorized': False}
        return json.loads(row[0])

    @staticmethod
    def scope(review):
        return 'commercial' if review['requires_commercial_scope'] else 'personal'

    def record(self, review, decisions, confirmed):
        if confirmed is not True:
            raise PermissionError('Explicit rights review confirmation required')
        sources = review['source_lineage']
        expected = {(s['asset_id'], s['revision'], s['sha256']) for s in sources}
        seen = set()
        normalized = []
        for item in decisions:
            if set(item) != {'asset_id','revision','sha256','decision','evidence_ref'}:
                raise ValueError('Invalid rights decision fields')
            identity = (item['asset_id'], item['revision'], item['sha256'])
            if identity not in expected or identity in seen:
                raise ValueError('Rights decision does not match exact source')
            seen.add(identity)
            decision, ref = item['decision'], item['evidence_ref']
            if decision not in ('permitted', 'restricted', 'unknown'):
                raise ValueError('Invalid rights decision')
            if not isinstance(ref, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{0,128}', ref):
                raise ValueError('Use an opaque local evidence reference')
            if decision == 'permitted' and not ref:
                raise ValueError('Permission requires a local evidence reference')
            normalized.append(dict(item))
        if seen != expected or not expected:
            raise ValueError('Every source requires a rights decision')
        normalized.sort(key=lambda d:(d['asset_id'], d['revision']))
        payload = {'review_id':review['review_id'], 'scope':self.scope(review),
                   'decisions':normalized, 'state':'owner_attested' if all(
                       d['decision']=='permitted' for d in normalized) else 'review_required',
                   'rights_cleared':all(d['decision']=='permitted' for d in normalized),
                   'basis':'operator_attestation_not_independently_verified',
                   'publication_authorized':False, 'created_at':self.clock()}
        payload['attestation_id'] = hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()
        with self.r.db() as db:
            db.execute('INSERT OR IGNORE INTO destination_rights_reviews VALUES(?,?,?,?)',
                       (payload['attestation_id'],review['review_id'],payload['created_at'],json.dumps(payload)))
        return payload

    def revoke(self, review, confirmed):
        if confirmed is not True:
            raise PermissionError('Explicit revocation confirmation required')
        return self.record(review, [dict(s, decision='unknown', evidence_ref='')
                                    for s in review['source_lineage']], True)


class LocalDestinationReceipts:
    """Durable metadata only; response delivery cannot prove an OS download."""
    def __init__(self, runtime):
        self.r=runtime
        with runtime.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS local_destination_receipts(
                id TEXT PRIMARY KEY, created REAL NOT NULL, payload TEXT NOT NULL)""")

    def validated(self, review, validation, kind):
        if not validation.get('full_decode') or not re.fullmatch(r'[a-f0-9]{64}',validation.get('sha256','')):
            raise ValueError('Validated output identity required')
        key=uuid.uuid4().hex
        receipt={'receipt_id':key,'review':review,'output_validation':validation,'kind':kind,
                 'state':'validated','temporary_released':False,'created_at':time.time(),
                 'publication_authorized':False,'download_saved_verified':False}
        with self.r.db() as db:
            db.execute('INSERT INTO local_destination_receipts VALUES(?,?,?)',
                       (key,receipt['created_at'],json.dumps(receipt,sort_keys=True)))
        return key

    def event(self,key,event):
        if event not in ('response_sent','temporary_released'):raise ValueError('Invalid receipt event')
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT payload FROM local_destination_receipts WHERE id=?',(key,)).fetchone()
            if not row:raise ValueError('Receipt unavailable')
            value=json.loads(row[0])
            if event=='response_sent':value['state']='response_sent'
            else:value['temporary_released']=True
            db.execute('UPDATE local_destination_receipts SET payload=? WHERE id=?',
                       (json.dumps(value,sort_keys=True),key))

    def list(self,limit=20):
        if not 1<=limit<=50:raise ValueError('Invalid receipt page size')
        with self.r.db() as db:
            rows=db.execute('SELECT payload FROM local_destination_receipts ORDER BY created DESC,rowid DESC LIMIT ?',
                            (limit,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def get(self,key):
        if not re.fullmatch('[a-f0-9]{32}',key):raise ValueError('Invalid receipt identity')
        with self.r.db() as db:
            row=db.execute('SELECT payload FROM local_destination_receipts WHERE id=?',(key,)).fetchone()
        if not row:raise ValueError('Receipt unavailable')
        return json.loads(row[0])
