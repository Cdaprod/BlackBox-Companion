"""Durable, revision-bound narrative suggestions; no media access or execution."""
import hashlib
import json
import time


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)


def identity(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def candidate(relation):
    """Only previously reconciled relationship evidence is admissible."""
    if relation.get('kind')!='shared_inferred_concepts':return None
    sources=relation.get('sources')
    shared=relation.get('shared_concepts')
    if not isinstance(sources,list) or len(sources)!=2 or not isinstance(shared,list) or len(shared)<2:return None
    if any(type(x) is not str or not x.strip() for x in shared):return None
    if len(set(shared))!=len(shared):return None
    rid=relation.get('relationship_id')
    if type(rid) is not str or not rid:return None
    clean=[]
    for source in sources:
        if not isinstance(source,dict):return None
        if any(type(source.get(k)) is not str or not source[k] for k in ('asset_id','revision','selection_id')):return None
        clean.append({k:source[k] for k in ('asset_id','revision','selection_id')})
    if len({s['asset_id'] for s in clean})!=2 or len({s['selection_id'] for s in clean})!=2:return None
    clean.sort(key=lambda s:s['asset_id'])
    evidence={k:relation[k] for k in ('kind','sources','shared_concepts','epistemic_state','provenance','uncertainty','potential_uses','speech_evidence','continuous_footage') if k in relation}
    return {'schema_version':1,'kind':'personal_narrative','relationship_id':rid,'sources':clean,
            'relationship_evidence':evidence,'shared_concepts':sorted(shared),'name':('Related footage: '+', '.join(sorted(shared)[:2]))[:100],
            'sequence_basis':'Deterministic source order; not verified chronology or narrative causality',
            'evidence_basis':'Shared inferred concepts supported within saved intervals',
            'requires_review':True,'render_authorized':False,'submission_ready':False}


class DiscoveryPlans:
    def __init__(self,production):
        self.production=production
        self.r=production.r
        self.last_reconcile=0
        with self.r.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS discovery_plans(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
    def _current_candidates(self):
        result={}
        for relation in self.production.relationships()['relationships']:
            try:
                plan=candidate(relation)
                if plan:
                    # Do not expose revoked native sources as actionable plans.
                    for source in plan['sources']:
                        a=self.r.get(source['asset_id'])
                        if a['revision']!=source['revision'] or (a.get('source')=='apple_photos' and a.get('media_type')!='video'):break
                    else:result[identity(plan)]=plan
            except (KeyError,TypeError,ValueError):continue
        return result
    def reconcile(self,force=False):
        if not force and time.monotonic()-self.last_reconcile<60:return 0
        self.last_reconcile=time.monotonic()
        plans=self._current_candidates()
        inserted=0
        with self.r.db() as db:
            for key,plan in plans.items():
                inserted+=db.execute('INSERT OR IGNORE INTO discovery_plans VALUES(?,?)',(key,canonical(plan))).rowcount
        return inserted
    def list(self):
        with self.r.db() as db:
            rows=db.execute('SELECT id,payload FROM discovery_plans ORDER BY rowid DESC LIMIT 200').fetchall()
        stored=[]
        for key,raw in rows:
            try:
                plan=json.loads(raw)
                if canonical(plan)!=raw or identity(plan)!=key:continue
                stored.append((key,plan))
            except (TypeError,ValueError):continue
        result=[]
        # One bounded snapshot validation; no repeated whole-library or model work.
        snapshots={}
        for key,plan in stored:
            try:snapshots[plan['relationship_id']]=canonical(plan['relationship_evidence'])
            except (KeyError,TypeError,ValueError):continue
        valid={}
        for relation in self.production.relationships(list(snapshots.items()))['relationships']:
            try:
                plan=candidate(relation)
                if plan:valid[identity(plan)]=(plan,relation.get('assets',[]))
            except (KeyError,TypeError,ValueError):continue
        for key,plan in stored:
            try:
                if key not in valid or valid[key][0]!=plan:continue
                for source in plan['sources']:
                    a=self.r.get(source['asset_id'])
                    if a['revision']!=source['revision'] or (a.get('source')=='apple_photos' and a.get('media_type')!='video'):break
                else:result.append({'opportunity_id':key,**plan,'assets':valid[key][1]})
            except (KeyError,TypeError,ValueError):continue
        return {'discoveries':result,'scope':'current evidence in last 200 persisted plans','execution_authorized':False}
    def draft(self,key):
        # Reconcile again at use time; no grants or implicit rendering.
        plans={p['opportunity_id']:p for p in self.list()['discoveries']}
        plan=plans.get(key)
        if not plan:raise ValueError('Discovery evidence changed or is unavailable; refresh discoveries')
        from_model=self.production.compose_discovery
        return from_model(plan)
