"""Durable, revision-bound narrative suggestions; no media access or execution."""
from datetime import datetime, timezone
import re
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

# Legacy display prefixes are provider-reported hints, not verified event labels.
CAPTURE_PREFIX = re.compile(r'^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z) · .+$')
MAX_CAPTURE_REFERENCES = 100_000
MAX_SESSION_MEMBERS = 100

def capture_timestamp(payload):
    stamp = payload.get('creation_date_ms')
    if stamp is not None:
        if type(stamp) is int and -62135596800000 <= stamp <= 253402300799999:
            return stamp, 'typed_provider_creation_date'
        return None
    filename = payload.get('filename')
    match = CAPTURE_PREFIX.fullmatch(filename) if isinstance(filename, str) else None
    if not match:return None
    try:
        date = datetime.strptime(match.group(1), '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        return round(date.timestamp()*1000), 'legacy_provider_display_prefix'
    except (ValueError, OverflowError, OSError):return None

def capture_sessions(db, start_ms, end_ms, *, limit=30, gap_minutes=30):
    """Bounded, read-only temporal discovery without vector prerequisites."""
    if type(start_ms) is not int or type(end_ms) is not int or not -62135596800000 <= start_ms < end_ms <= 253402300799999 or end_ms-start_ms>366*86400000:
        raise ValueError('Require an explicit UTC range of at most 366 days')
    if type(limit) is not int or not 1<=limit<=50 or type(gap_minutes) is not int or not 1<=gap_minutes<=120:
        raise ValueError('Invalid discovery bounds')
    row=db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()
    policy=json.loads(row[0]) if row else {}
    sql="""SELECT a.id,a.revision,n.payload FROM native_assets n
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        JOIN media_assets a ON a.id=n.asset_id AND a.source='apple_photos'
        WHERE json_extract(n.payload,'$.revision')=a.revision
        AND json_extract(n.payload,'$.local_identifier')=n.local_id
        AND json_extract(n.payload,'$.media_type')='video'
        AND CAST(json_extract(n.payload,'$.duration') AS REAL)>0
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id
            AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)"""
    args=[]
    if not policy.get('include_screen_media',False):
        sql+=" AND coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording')"
    if policy.get('asset_ids'):
        sql+=' AND a.id IN ('+','.join('?' for _ in policy['asset_ids'])+')'
        args.extend(policy['asset_ids'])
    rows=db.execute(sql+' ORDER BY a.id,n.agent_id LIMIT ?',args+[MAX_CAPTURE_REFERENCES+1]).fetchall()
    if len(rows)>MAX_CAPTURE_REFERENCES:raise ValueError('Capture registry exceeds bounded discovery scan')
    refs={}
    for asset,revision,raw in rows:
        item=refs.setdefault((asset,revision),[])
        try:
            payload=json.loads(raw);observed=capture_timestamp(payload);duration=payload.get('duration')
            if observed is None or type(duration) not in (int,float) or not 0<duration<=86400:continue
            item.append((observed[0],observed[1],duration))
        except (TypeError,ValueError,AttributeError):continue
    dated=[];unknown=conflicting=0
    for (asset,revision),values in refs.items():
        if not values:unknown+=1;continue
        if len({stamp//1000 for stamp,_,_ in values})!=1 or len({v[2] for v in values})!=1:
            conflicting+=1;continue
        typed=[v for v in values if v[1]=='typed_provider_creation_date']
        if len({v[0] for v in typed})>1:conflicting+=1;continue
        stamp,basis,duration=(typed or values)[0]
        if start_ms<=stamp<end_ms:
            dated.append({'asset_id':asset,'revision':revision,'capture_time_ms':stamp,
                          'time_basis':basis,'duration_seconds':duration})
    dated.sort(key=lambda v:(v['capture_time_ms'],v['asset_id']))
    groups=[];current=[]
    def flush():
        if len(current)<2:return
        evidence=[{k:v[k] for k in ('asset_id','revision','capture_time_ms','time_basis')} for v in current]
        groups.append({'session_id':identity(evidence),'kind':'capture_proximity_candidate',
                       'start_ms':current[0]['capture_time_ms'],'end_ms':current[-1]['capture_time_ms'],
                       'sources':list(current),'basis':'provider capture-time proximity; not a verified event',
                       'requires_review':True,'render_authorized':False})
    for item in dated:
        stamp=item['capture_time_ms']
        if current and (stamp-current[-1]['capture_time_ms']>gap_minutes*60000
                        or stamp-current[0]['capture_time_ms']>12*3600000 or len(current)>=MAX_SESSION_MEMBERS):
            flush();current=[]
        current.append(item)
    flush()
    return {'schema_version':1,'range_start_ms':start_ms,'range_end_ms':end_ms,
            'eligible_videos':len(refs),'unknown_capture_time':unknown,'conflicting_capture_time':conflicting,
            'dated_in_range':len(dated),'session_count':len(groups),'sessions':groups[-limit:][::-1],
            'truncated':len(groups)>limit,'scope':'current authorized video references in indexing scope; no vector prerequisite',
            'time_zone':'UTC','execution_authorized':False}

def contextual_candidates(db, channels, limit=20):
    """Fuse per-asset evidence from existing retrieval channels, not raw scores.
    No assertion of same event, project, identity or verified relevance.
    """
    if type(limit) is not int or not 2<=limit<=50:raise ValueError('Invalid candidate limit')
    from collections import defaultdict
    try:
        from .frame_caption_admission import active_lineage
    except ImportError:
        from frame_caption_admission import active_lineage
    policy_row=db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()
    policy=json.loads(policy_row[0]) if policy_row else {}
    allowed=set(policy.get('asset_ids',[]))
    assets={};ranks=defaultdict(dict)
    for channel,reply in channels.items():
        if channel not in ('text','visual'):continue
        for rank,hit in enumerate(reply.get('matches',[])[:50],1):
            asset,rev,node=(hit.get(k) for k in ('asset_id','revision','node_id'))
            if not all(type(x) is str and x for x in (asset,rev,node)) or (allowed and asset not in allowed):continue
            refs=db.execute("""SELECT n.payload FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                JOIN media_assets a ON a.id=n.asset_id AND a.revision=? AND a.source='apple_photos'
                WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision
                AND json_extract(n.payload,'$.local_identifier')=n.local_id AND json_extract(n.payload,'$.media_type')='video'
                AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)
                AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording'))
                LIMIT 65""",(rev,asset,int(policy.get('include_screen_media',False)))).fetchall()
            if not refs or len(refs)>64:continue
            record=db.execute("""SELECT r.payload,r.vector IS NOT NULL FROM retrieval_records r
                LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.id=? AND r.asset_id=? AND r.revision=?
                AND r.provider='apple_photos' AND coalesce(c.active,1)=1""",(node,asset,rev)).fetchone()
            if not record:continue
            try:obs=json.loads(record[0])
            except (TypeError,ValueError):continue
            if not isinstance(obs,dict):continue
            predicate=obs.get('predicate')
            if node.endswith(':prepared-caption-v1') and not active_lineage(db,node):continue
            # A copied short-interval projection is not independent evidence.
            if node.endswith(':short-interval-v1'):continue
            if channel=='visual':
                if not record[1] or not (':visual:' in node or predicate=='sampled_video_sequence_embedding'):continue
            elif not (predicate in ('visible_frame_description','sampled_video_description','sampled_interval_description','sampled_visual_change') or obs.get('modality')=='audio'):
                continue
            if obs.get('modality')=='audio':
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcripts'").fetchone():continue
                receipt=node.split(':speech:',1)[0]
                if ':speech:' not in node or not db.execute("SELECT 1 FROM transcripts WHERE id=? AND asset_id=? AND revision=? AND state='completed'",(receipt,asset,rev)).fetchone():continue
            key=(asset,rev)
            if key not in assets:
                times=[v for (raw,) in refs if (v:=capture_timestamp(json.loads(raw))) is not None]
                stamp=times[0] if times and len({t[0]//1000 for t in times})==1 else (None,None)
                assets[key]={'asset_id':asset,'revision':rev,'capture_time_ms':stamp[0],'time_basis':stamp[1],'evidence':[]}
            entry=assets[key]
            ranks[key].setdefault(channel,rank)
            if len(entry['evidence'])<6 and not any(e['record_id']==node for e in entry['evidence']):
                entry['evidence'].append({'record_id':node,'channel':channel,'predicate':predicate,
                    'start_seconds':obs.get('start_seconds'),'end_seconds':obs.get('end_seconds'),
                    'excerpt':obs.get('value','')[:400] if type(obs.get('value')) is str else None})
    chosen=sorted(assets,key=lambda k:(-sum(1/(60+r) for r in ranks[k].values()),k))[:limit]
    members=[{**assets[k],'rank_signals':ranks[k]} for k in chosen]
    timeline=sorted(members,key=lambda x:(x['capture_time_ms'] is None,x['capture_time_ms'] or 0,x['asset_id']))
    return {'kind':'cross_asset_query_candidate','sources':timeline,'ranked_asset_count':len(members),
            'basis':'distinct current video assets with query-retrieved visual or textual evidence; chronology where known',
            'requires_review':True,'event_verified':False,'render_authorized':False,'execution_authorized':False,
            'coverage':'retrieved evidence only; unexplored assets are not ruled out'}
