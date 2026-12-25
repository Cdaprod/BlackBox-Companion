"""Durable, revision-bound narrative suggestions; no media access or execution."""
from datetime import datetime, timezone
import re
import hashlib
import json
import time
import threading
import math
from itertools import product


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)


def identity(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def candidate(relation):
    """Only previously reconciled relationship evidence is admissible."""
    if not isinstance(relation,dict) or relation.get('kind')!='shared_inferred_concepts':return None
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
    def list(self,limit=None):
        if limit is not None and (type(limit) is not int or not 1<=limit<=200):
            raise ValueError('Invalid discovery limit')
        with self.r.db() as db:
            rows=db.execute('SELECT id,payload FROM discovery_plans ORDER BY rowid DESC LIMIT 200').fetchall()
        return self._validate_rows(rows,limit)

    def page(self,limit=12,before=None):
        """Bound enrichment to one raw saved-plan page, including stale rows."""
        if type(limit) is not int or not 1<=limit<=20:
            raise ValueError('Invalid saved discovery page size')
        if before is not None and (type(before) is not int or not 1<=before<=9223372036854775807):
            raise ValueError('Invalid saved discovery cursor')
        with self.r.db() as db:
            rows=db.execute(
                'SELECT rowid,id,payload FROM (SELECT rowid,id,payload FROM discovery_plans '
                'ORDER BY rowid DESC LIMIT 200) WHERE (? IS NULL OR rowid<?) '
                'ORDER BY rowid DESC LIMIT ?',(before,before,limit+1)).fetchall()
        result=self._validate_rows([(key,raw) for _,key,raw in rows[:limit]])
        result['next_before']=rows[limit-1][0] if len(rows)>limit else None
        result['scanned_rows']=min(len(rows),limit)
        return result

    def get(self,key):
        """Validate the exact saved identity without enriching unrelated plans."""
        with self.r.db() as db:
            rows=db.execute(
                'SELECT id,payload FROM discovery_plans WHERE id=?',(key,)).fetchall()
        items=self._validate_rows(rows)['discoveries']
        return items[0] if items else None

    def _validate_rows(self,rows,limit=None):
        stored=[]
        for key,raw in rows:
            try:
                plan=json.loads(raw)
                if canonical(plan)!=raw or identity(plan)!=key:continue
                stored.append((key,plan))
            except (TypeError,ValueError):continue
        result=[]
        # Full views retain the previous bounded validation. Small consumer
        # pages validate in batches, falling through stale entries without
        # building enriched cards for all 200 saved plans.
        batch_size=200 if limit is None else max(1,min(20,limit))
        for offset in range(0,len(stored),batch_size):
            batch=stored[offset:offset+batch_size]
            snapshots={}
            for key,plan in batch:
                try:snapshots[plan['relationship_id']]=canonical(plan['relationship_evidence'])
                except (KeyError,TypeError,ValueError):continue
            if not snapshots:continue
            valid={}
            for relation in self.production.relationships(list(snapshots.items()))['relationships']:
                try:
                    plan=candidate(relation)
                    if plan:valid[identity(plan)]=(plan,relation.get('assets',[]),relation.get('scene_intervals',[]))
                except (KeyError,TypeError,ValueError):continue
            for key,plan in batch:
                try:
                    if key not in valid or valid[key][0]!=plan:continue
                    for source in plan['sources']:
                        a=self.r.get(source['asset_id'])
                        if a['revision']!=source['revision'] or (a.get('source')=='apple_photos' and a.get('media_type')!='video'):break
                    else:
                        intervals={s['selection_id']:s for s in valid[key][2]}
                        result.append({'opportunity_id':key,**plan,'assets':valid[key][1],
                            'scene_intervals':[intervals[s['selection_id']] for s in plan['sources'] if s['selection_id'] in intervals]})
                except (KeyError,TypeError,ValueError):continue
                if limit is not None and len(result)>=limit:break
            if limit is not None and len(result)>=limit:break
        return {'discoveries':result,'scope':'current evidence in last 200 persisted plans','execution_authorized':False}
    def draft(self,key):
        # Reconcile again at use time; no grants or implicit rendering.
        plan=self.get(key)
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

def capture_timeline(sources):
    """Map capture metadata to a separate contiguous review clock, without media access."""
    if not isinstance(sources,list) or len(sources)>MAX_SESSION_MEMBERS:raise ValueError('Invalid timeline membership')
    seen=set()
    for s in sources:
        if not isinstance(s,dict) or any(type(s.get(k)) is not str or not s[k] for k in ('asset_id','revision')):
            raise ValueError('Invalid timeline source identity')
        if s['asset_id'] in seen:raise ValueError('Duplicate timeline source')
        seen.add(s['asset_id'])
        stamp=s.get('capture_time_ms');duration=s.get('duration_seconds')
        if type(stamp) is not int or not -62135596800000<=stamp<=253402300799999:
            raise ValueError('Invalid capture clock')
        if type(duration) not in (int,float) or not math.isfinite(duration) or not 0<duration<=86400 or round(duration*1000000)<1:
            raise ValueError('Invalid timeline duration')
    ordered=sorted(sources,key=lambda s:(s['capture_time_ms'],s['asset_id']))
    origin=ordered[0]['capture_time_ms'] if ordered else None
    cursor=0;coverage_end=None;items=[]
    for s in ordered:
        offset=(s['capture_time_ms']-origin)*1000
        duration=round(s['duration_seconds']*1000000)
        end=offset+duration
        items.append({'asset_id':s['asset_id'],'revision':s['revision'],'time_basis':s.get('time_basis','unknown'),
            'capture_offset_us':offset,'capture_end_us':end,'source_start_us':0,'source_end_us':duration,
            'sequence_start_us':cursor,'sequence_end_us':cursor+duration,
            'gap_from_prior_coverage_us':None if coverage_end is None else offset-coverage_end})
        cursor+=duration
        coverage_end=end if coverage_end is None else max(coverage_end,end)
    return {'schema_version':1,'capture_origin_ms':origin,'sources':items,
        'sequence_duration_us':cursor,'capture_span_us':coverage_end or 0,
        'basis':'provider capture timestamps and durations; overlaps and gaps are candidates only',
        'continuity_verified':False,'requires_review':True,'acquisition_authorized':False,
        'render_authorized':False,'publishing_allowed':False}

def timeline_overlap_candidates(clock,mapped,audio):
    """Project existing candidates, never align, match content or authorize an edit."""
    coords={(s['asset_id'],s['revision']):s for s in clock['sources']}
    evidence={(s['asset_id'],s['revision']):s for s in mapped}
    def span(key,interval):
        s=coords.get(key)
        if not s or not isinstance(interval,(tuple,list)) or len(interval)!=2:return None
        a,b=interval
        if type(a) is not int or type(b) is not int or not 0<=a<b<=s['source_end_us']:return None
        return {'asset_id':key[0],'revision':key[1],'source_interval_us':[a,b],
            'capture_interval_us':[s['capture_offset_us']+a,s['capture_offset_us']+b],
            'sequence_interval_us':[s['sequence_start_us']+a,s['sequence_start_us']+b]}
    acoustic=[];visual=[]
    for o in (audio or {}).get('overlaps',[])[:40]:
        first=(o.get('first_asset_id'),o.get('first_revision'))
        second=(o.get('second_asset_id'),o.get('second_revision'))
        if first==second or not all(evidence.get(k,{}).get('audio',{}).get('grant_enabled') for k in (first,second)):continue
        left=span(first,o.get('first_interval_us'));right=span(second,o.get('second_interval_us'))
        similarity=o.get('similarity');bins=o.get('matched_bins');offset=o.get('approximate_offset_us')
        if not left or not right or type(bins) is not int or bins<4 or type(offset) is not int or type(similarity) not in (int,float) or not 0<=similarity<=1:continue
        acoustic.append({'first':left,'second':right,'approximate_offset_us':offset,
            'matched_bins':bins,'similarity':similarity,'basis':'existing acoustic overlap candidate',
            'alignment_verified':False,'requires_review':True})
    # Adjacent recordings only; eight observations per source, forty pairs
    # globally. A span intersection is not a visual content match.
    keys=list(coords)
    for first,second in zip(keys,keys[1:]):
        if len(visual)>=40:break
        for a in evidence.get(first,{}).get('observations',[])[:8]:
            if a.get('modality')!='visual':continue
            left=span(first,a.get('source_interval_us'))
            if not left:continue
            for b in evidence.get(second,{}).get('observations',[])[:8]:
                if len(visual)>=40:break
                if b.get('modality')!='visual':continue
                right=span(second,b.get('source_interval_us'))
                if not right:continue
                start=max(left['capture_interval_us'][0],right['capture_interval_us'][0])
                end=min(left['capture_interval_us'][1],right['capture_interval_us'][1])
                if start>=end:continue
                visual.append({'first':{**left,'evidence_id':a['evidence_id'],'evidence_fingerprint':a['evidence_fingerprint']},
                    'second':{**right,'evidence_id':b['evidence_id'],'evidence_fingerprint':b['evidence_fingerprint']},
                    'metadata_intersection_us':[start,end],
                    'basis':'metadata-projected sampled spans; not visual content matching',
                    'visual_match_verified':False,'requires_review':True})
    return {'acoustic':acoustic,'visual':visual,'continuity_verified':False,'alignment_verified':False,
        'render_authorized':False,'candidate_limit_per_modality':40}

def timeline_dependencies(db,group,observations,policy,*,now=None,audio_evidence=None):
    """Read-only dependency projection over current source references and scheduler state.

    Window states are progress records, not independent evidence qualification.
    Mapped observation spans retain their existing evidence identity; the
    capture clock is metadata-derived, never an acoustic synchronization.
    """
    now=time.time() if now is None else now
    clock=capture_timeline(group['sources'])
    try:from .temporal_depth import windows
    except ImportError:from temporal_depth import windows
    durations={(s['asset_id'],s['revision']):s['duration_seconds'] for s in group['sources']}
    tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result=[]
    for source in clock['sources']:
        asset,rev=source['asset_id'],source['revision']
        duration=source['source_end_us']
        exact_duration=durations[(asset,rev)]
        owner=None
        if not policy.get('asset_ids') or asset in policy['asset_ids']:
            row=db.execute("""SELECT n.agent_id FROM native_assets n
                JOIN media_assets a ON a.id=n.asset_id AND a.revision=?
                JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
                WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision
                AND json_extract(n.payload,'$.local_identifier')=n.local_id
                AND json_extract(n.payload,'$.media_type')='video'
                AND json_type(n.payload,'$.duration') IN ('integer','real')
                AND json_extract(n.payload,'$.duration')=?
                AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screenshot','screen_recording'))
                AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=a.id)
                ORDER BY g.last_seen DESC,n.agent_id LIMIT 1""",(rev,asset,exact_duration,bool(policy.get('include_screen_media')))).fetchone()
            if row:owner=row[0]
        route='unclassified' if owner else 'unavailable'
        retry_at=None;receipts={};demand=False;states={};audio={'grant_enabled':False,'authorized':False,'speech_authorized':False,'chunk_states':{}}
        mapped=[]
        stopped=any(db.execute('SELECT 1 FROM '+table+" WHERE asset_id=? AND revision=? AND state='stopped' LIMIT 1",(asset,rev)).fetchone() for table in ('indexing_progress','semantic_enrichment','temporal_depth_jobs') if table in tables)
        if owner:
            if 'source_acquisition_failures' in tables:
                failure=db.execute("SELECT reason,next_attempt FROM source_acquisition_failures WHERE agent_id=? AND asset_id=? AND revision=?",(owner,asset,rev)).fetchone()
                if failure:
                    route='network_required_observed' if failure[0]=='source_network_required' else 'source_failure_observed'
                    retry_at=failure[1]
            if 'acquisition_leases' in tables:
                receipts={state:count for state,count in db.execute("SELECT state,count(*) FROM acquisition_leases WHERE owner=? AND asset=? AND revision=? GROUP BY state",(owner,asset,rev))}
            if 'intelligence_demand' in tables:
                demand=bool(db.execute("SELECT 1 FROM intelligence_demand WHERE owner=? AND asset_id=? AND revision=? AND expires>?",(owner,asset,rev,now)).fetchone())
            if 'temporal_depth_jobs' in tables:
                # A recorded job owned by another or no longer current agent
                # is not evidence that the selected source's work is complete.
                for slot,kind,state,key,job_owner,job_state in db.execute("""SELECT d.slot,d.kind,d.state,d.job_key,j.agent_id,m.state
                    FROM temporal_depth_jobs d LEFT JOIN native_jobs j ON j.key=d.job_key
                    LEFT JOIN media_analysis m ON m.key=d.job_key AND m.asset_id=d.asset_id AND m.revision=d.revision
                    WHERE d.asset_id=? AND d.revision=? ORDER BY d.slot,d.kind""",(asset,rev)):
                    states[(slot,kind)]=state if state=='stopped' or (not key and state!='completed') or (job_owner==owner and (state!='completed' or job_state=='completed')) else 'review_required'
            if 'audio_grants' in tables and 'audio_chunks' in tables:
                grant=db.execute("SELECT enabled,speech,epoch FROM audio_grants WHERE owner=?",(owner,)).fetchone()
                if grant and grant[0]:
                    allowed=bool(policy.get('enabled')) and not stopped
                    audio={'grant_enabled':True,'authorized':allowed,'speech_authorized':allowed and bool(grant[1]),
                        'chunk_states':dict(db.execute("SELECT state,count(*) FROM audio_chunks WHERE owner=? AND asset=? AND revision=? AND epoch=? GROUP BY state",(owner,asset,rev,grant[2])))}
            # Input is the existing event editorial evidence validator's bounded
            # output; never promote point samples into continuous intervals.
            for o in observations.get((asset,rev),[])[:8]:
                left,right=o.get('start'),o.get('end')
                if (type(left) not in (int,float) or type(right) not in (int,float)
                    or not math.isfinite(left) or not math.isfinite(right) or not 0<=left<=right
                    or round(right*1000000)>duration or not o.get('id') or not o.get('fingerprint')):continue
                interval=[round(left*1000000),round(right*1000000)]
                mapped.append({'evidence_id':o['id'],'evidence_fingerprint':o['fingerprint'],
                    'modality':o.get('modality','visual'),'level':o.get('level'),
                    'source_interval_us':interval,'capture_interval_us':[source['capture_offset_us']+v for v in interval],
                    'sequence_interval_us':[source['sequence_start_us']+v for v in interval],
                    'continuous_coverage_verified':False})
        exact_windows=windows(exact_duration)
        count=len(exact_windows)
        # Exact same equal-partition policy as temporal_depth.windows; show at
        # most eight unfinished windows per source, with explicit totals.
        pending=[];completed={'perception':0,'understanding':0};unavailable=not owner
        for slot,(start,end) in enumerate(exact_windows):
            values={kind:states.get((slot,kind),'unavailable' if unavailable else 'pending') for kind in completed}
            for kind in completed:completed[kind]+=int(values[kind]=='completed')
            if len(pending)<8 and any(v!='completed' for v in values.values()):
                pending.append({'slot':slot,'start_us':round(start*1000000),'end_us':round(end*1000000),**values})
        audio['expected_chunks']=math.ceil(duration/30000000)
        audio['basis']='current grant and scheduler chunk states; not continuous evidence qualification'
        result.append({'asset_id':asset,'revision':rev,'source_route':route,'local_retry_at':retry_at,
            'active_demand':demand,'stopped':stopped,'acquisition_receipt_states':receipts,'observations':mapped,
            'temporal':{'enabled':bool(policy.get('temporal_depth')),'expected_windows':count,
                'completed_job_counts':completed,'windows':pending,'window_page_limit':8,
                'basis':'scheduler progress; not continuous evidence qualification'},
            'audio':audio,'requires_review':True})
    return {'schema_version':1,'timeline_id':identity(clock),'sources':result,
        'overlap_candidates':timeline_overlap_candidates(clock,result,audio_evidence),
        'coverage_basis':'bounded existing evidence and current scheduler state; no original access',
        'acquisition_authorized':False,'render_authorized':False,'continuity_verified':False}

def event_review_manifest(group, observations, *, mode='highlights'):
    """Produce private review instructions, not an export or verified narrative.
    
    Full-event review retains each source in chronological chapters. Highlights
    use only positive evidence windows; unknown material remains in membership.
    Each chapter fits the existing browser review budget (120 thirty-second windows).
    """
    if mode not in ('short','highlights','archive'):raise ValueError('Invalid event review mode')
    timeline=capture_timeline(group['sources']) if mode=='archive' else None
    sources=sorted(group['sources'],key=lambda x:(x['capture_time_ms'],x['asset_id']))
    chapters=[];beats=[];windows=0;previous=None;remaining=60_000_000 if mode=='short' else 300_000_000
    min_interval=2_000_000
    max_scenes,max_interval=(4,15_000_000) if mode=='short' else (12,25_000_000)
    def flush():
        nonlocal beats,windows
        if beats:
            chapters.append({'index':len(chapters)+1,'beats':beats,
                             'duration_us':sum(b['end_us']-b['start_us'] for b in beats)})
        beats=[];windows=0
    # Evenly represent capture order, avoiding a highlights reel consisting only of the first few recordings.
    eligible=[s for s in sources if (o:=observations.get((s['asset_id'],s['revision']))) and min(s['duration_seconds'],o['end'])-max(0,o['start'])>=2]
    selected=eligible if len(eligible)<=max_scenes else [eligible[round(i*(len(eligible)-1)/(max_scenes-1))] for i in range(max_scenes)]
    selected_keys={(s['asset_id'],s['revision']) for s in selected}
    for source in sources:
        key=(source['asset_id'],source['revision']);evidence=observations.get(key) or {}
        duration=round(source['duration_seconds']*1_000_000)
        if duration<=0:continue
        if mode!='archive':
            if key not in selected_keys:continue
            left=max(0,round(evidence['start']*1_000_000));right=min(duration,round(evidence['end']*1_000_000),left+max_interval,left+remaining)
            if right-left<min_interval:continue
            remaining-=right-left
        else:left,right=0,duration
        stamp=source['capture_time_ms']
        if previous is not None and stamp-previous>10*60_000:flush()
        previous=stamp
        # Large recordings are split only at chapter review boundaries.
        while left<right:
            if windows>=120 or len(beats)>=12:flush()
            end=min(right,left+(120-windows)*30_000_000)
            count=(end-left+29_999_999)//30_000_000
            beats.append({'asset_id':key[0],'revision':key[1],'start_us':left,'end_us':end,
                          'capture_time_ms':stamp,'description':evidence.get('description'),
                          'evidence_id':evidence.get('id'),'evidence_fingerprint':evidence.get('fingerprint'),
                          'evidence_modality':evidence.get('modality','visual') if evidence else None,
                          'selection_basis':('recognized_speech_interval' if evidence.get('modality')=='speech' else 'sampled_evidence_window') if mode!='archive' else 'complete_source'})
            windows+=count;left=end
        if mode!='archive' and remaining<=0:break
    flush()
    return {'mode':mode,'chapters':chapters,'duration_us':sum(c['duration_us'] for c in chapters),
            **({'capture_timeline':timeline} if timeline is not None else {}),
            'source_count':len({b['asset_id'] for c in chapters for b in c['beats']}),
            'membership_count':len(sources),'requires_review':True,'render_authorized':False,
            'publishing_allowed':False,'audio_continuity_verified':False}


def capture_sessions(db, start_ms, end_ms, *, limit=30, gap_minutes=30, _all=False, _geo=False):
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
            item.append((observed[0],observed[1],duration,location_value(payload) if _geo else None))
        except (TypeError,ValueError,AttributeError):continue
    dated=[];all_stamps=[];unknown=conflicting=0
    for (asset,revision),values in refs.items():
        if not values:unknown+=1;continue
        if len({v[0]//1000 for v in values})!=1 or len({v[2] for v in values})!=1:
            conflicting+=1;continue
        typed=[v for v in values if v[1]=='typed_provider_creation_date']
        if len({v[0] for v in typed})>1:conflicting+=1;continue
        stamp,basis,duration,_=(typed or values)[0]
        all_stamps.append(stamp)
        if _all or start_ms<=stamp<end_ms:
            entry={'asset_id':asset,'revision':revision,'capture_time_ms':stamp,
                   'time_basis':basis,'duration_seconds':duration}
            if _geo:entry['_location']=consistent_location([v[3] for v in values])
            dated.append(entry)
    dated.sort(key=lambda v:(v['capture_time_ms'],v['asset_id']))
    groups=[];current=[];coverage_end=None
    def flush():
        if len(current)<2:return
        evidence=[{k:v[k] for k in ('asset_id','revision','capture_time_ms','time_basis')} for v in current]
        groups.append({'session_id':identity(evidence),'kind':'capture_proximity_candidate',
                       'start_ms':current[0]['capture_time_ms'],'end_ms':current[-1]['capture_time_ms'],
                       'sources':list(current),'basis':'provider capture-time proximity; not a verified event',
                       'requires_review':True,'render_authorized':False})
    for item in dated:
        stamp=item['capture_time_ms']
        if current and (stamp-coverage_end>gap_minutes*60000
                        or stamp-current[0]['capture_time_ms']>12*3600000 or len(current)>=MAX_SESSION_MEMBERS):
            flush();current=[];coverage_end=None
        current.append(item)
        end=stamp+round(item['duration_seconds']*1000)
        coverage_end=end if coverage_end is None else max(coverage_end,end)
    flush()
    geographic=geographic_groups(dated) if _geo else None
    dated_in_range=sum(start_ms<=v['capture_time_ms']<end_ms for v in dated)
    if _all:
        # The ledger partitions complete sessions by their first capture.
        # Group the bounded registry before selecting the requested year.
        groups=[g for g in groups if start_ms<=g['start_ms']<end_ms]
        if geographic is not None:
            geographic['sessions']=[g for g in geographic['sessions'] if start_ms<=g['start_ms']<end_ms]
            in_range=[v for v in dated if start_ms<=v['capture_time_ms']<end_ms]
            geographic['located']=sum(v.get('_location') is not None for v in in_range)
            geographic['usable']=sum(v.get('_location') is not None and
                (v['_location'][2] is None or v['_location'][2]<=GEO_RADIUS_M) for v in in_range)
    for item in dated:item.pop('_location',None)
    return {**({'geographic':geographic} if _geo else {}),'schema_version':1,'range_start_ms':start_ms,'range_end_ms':end_ms,
            'eligible_videos':len(refs),'unknown_capture_time':unknown,'conflicting_capture_time':conflicting,
            'dated_in_range':dated_in_range,'session_count':len(groups),'sessions':groups[::-1] if _all else groups[-limit:][::-1],
            'truncated':len(groups)>limit,'scope':'current authorized video references in indexing scope; no vector prerequisite',
            'time_zone':'UTC','earliest_capture_ms':min(all_stamps,default=None),'latest_capture_ms':max(all_stamps,default=None),'execution_authorized':False}

CONTEXT_DISCOVERY_TYPES=('collection','project','topic','story','tutorial')

def contextual_evidence(observation,record_id,channel):
    """A private source excerpt; recognition is evidence, never verified project identity."""
    modality='speech' if observation.get('modality')=='audio' else 'visual'
    # A poster has no timestamp; a multi-frame summary is not a continuous interval.
    membership_only=observation.get('predicate') in ('visible_poster_description','sampled_frame_caption_summary')
    return {'record_id':record_id,'channel':channel,'modality':modality,'predicate':observation.get('predicate'),
            'start_seconds':None if membership_only else observation.get('start_seconds'),'end_seconds':None if membership_only else observation.get('end_seconds'),
            'excerpt':observation.get('value','')[:400] if type(observation.get('value')) is str else None,
            'provenance':observation.get('provenance') or ('apple_speech_on_device' if modality=='speech' else 'query_retrieved_visual_evidence')}

def contextual_duration(references):
    values=[ref.get('duration') for ref in references]
    if not values or any(type(x) not in (int,float) or not math.isfinite(x) or not 0<x<=86400 for x in values):return None
    return values[0] if len(set(values))==1 else None

def contextual_delivery(sources):
    """Expose exact observed intervals without extending a transcript or inventing a scene."""
    speech=visual=multimodal=0;scenes=[]
    for source in sources:
        modalities={entry['modality'] for entry in source['evidence']}
        speech+=int('speech' in modalities);visual+=int('visual' in modalities)
        multimodal+=int({'speech','visual'}<=modalities)
        intervals=[]
        duration=source.get('duration_seconds')
        for entry in source['evidence']:
            start,end=entry.get('start_seconds'),entry.get('end_seconds')
            if not all(type(x) in (int,float) and math.isfinite(x) for x in (start,end,duration)):continue
            basis='observed_interval';observed_start,observed_end=start,end
            if entry['modality']=='visual' and 0<=start==end<duration:
                # A single sampled frame supports a bounded review window,
                # never a claim that the surrounding footage was analyzed.
                start,end=max(0,start-1.5),min(duration,end+1.5)
                basis='sampled_frame_review_context'
            if not 0<=start<end<=duration:continue
            left,right=round(start*1_000_000),round(end*1_000_000)
            if left>=right:continue
            intervals.append({'asset_id':source['asset_id'],'revision':source['revision'],'start_us':left,'end_us':right,
                'evidence_id':entry['record_id'],'evidence_modality':entry['modality'],
                'interval_basis':basis,'evidence_start_seconds':observed_start,'evidence_end_seconds':observed_end,
                'excerpt':entry['excerpt'],'provenance':entry['provenance']})
        # Retrieval rank is not temporal order.
        intervals.sort(key=lambda v:(v['start_us'],v['end_us'],v['evidence_modality']!='speech',v['evidence_id']))
        source['scene_intervals']=intervals
        scenes.extend(intervals)
    return {'scene_intervals':scenes,'modality_coverage':{'source_count':len(sources),'speech_sources':speech,
        'visual_sources':visual,'multimodal_sources':multimodal,'scope':'selected_retrieved_evidence','complete_library_coverage':False}}

def contextual_candidates(db, channels, limit=20, *, discovery_type='collection',query=None,expanded=False):
    """Fuse per-asset evidence from existing retrieval channels, not raw scores.
    No assertion of same event, project, identity or verified relevance.
    """
    if type(limit) is not int or not 2<=limit<=50:raise ValueError('Invalid candidate limit')
    if discovery_type not in CONTEXT_DISCOVERY_TYPES:raise ValueError('Invalid contextual discovery type')
    # An uncalibrated nearest-neighbor rank is not evidence of a project.
    # Ground typed queries in their explicit concepts in current text;
    # visual matches can then corroborate those already supported sources.
    anchors=set(re.findall(r'[^\W_]+',query.casefold())) if isinstance(query,str) else set()
    anchors={word for word in anchors if len(word)>=3 and word not in {'the','and','with','for','from','this','that','video','videos','project','footage','about'}}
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
        for rank,hit in enumerate(reply.get('matches',[])[:650 if expanded and channel=='text' else 50],1):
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
            elif not (predicate in ('visible_frame_description','sampled_video_description','sampled_interval_description','sampled_visual_change') or obs.get('modality')=='audio' or
                      (expanded and predicate in ('visible_poster_description','sampled_frame_caption_summary'))):
                continue
            if expanded and not evidence_fingerprint(db,asset,rev,node):continue
            if predicate=='visible_poster_description' and not node.endswith(':prepared-poster-description-v1'):continue
            if predicate=='sampled_frame_caption_summary' and not node.endswith(':prepared-caption-summary-v1'):continue
            if obs.get('modality')=='audio':
                try:from .transcription import speech_record_active
                except ImportError:from transcription import speech_record_active
                if not speech_record_active(db,node,asset,rev,obs):continue
            key=(asset,rev)
            if key not in assets:
                references=[json.loads(raw) for (raw,) in refs]
                times=[v for ref in references if (v:=capture_timestamp(ref)) is not None]
                stamp=times[0] if times and len({t[0]//1000 for t in times})==1 else (None,None)
                assets[key]={'asset_id':asset,'revision':rev,'capture_time_ms':stamp[0],'time_basis':stamp[1],
                    'duration_seconds':contextual_duration(references),'evidence':[]}
            entry=assets[key]
            ranks[key].setdefault(channel,rank)
            if len(entry['evidence'])<6 and not any(e['record_id']==node for e in entry['evidence']):
                entry['evidence'].append(contextual_evidence(obs,node,channel))
    if query is not None:
        assets={key:entry for key,entry in assets.items() if anchors and anchors <= {
            word for evidence in entry['evidence'] if evidence['channel']=='text'
            for word in re.findall(r'[^\W_]+',(evidence.get('excerpt') or '').casefold())}}
    if expanded:
        # The same source may have other validated timed observations that
        # do not repeat the query. They support review of a qualified member,
        # not independent proof of topic relevance.
        def timed(entry):
            return entry.get('start_seconds') is not None and entry.get('end_seconds') is not None
        for (asset,rev),entry in assets.items():
            existing={e['record_id'] for e in entry['evidence']}
            rows=db.execute("""SELECT id,payload FROM retrieval_records WHERE asset_id=? AND revision=? AND provider='apple_photos'
                AND json_extract(payload,'$.predicate') IN ('visible_frame_description','sampled_video_description','sampled_interval_description','sampled_visual_change','spoken_text')
                ORDER BY CASE WHEN json_extract(payload,'$.modality')='audio' THEN 0 ELSE 1 END,rowid DESC LIMIT 24""",(asset,rev)).fetchall()
            for node,raw in rows:
                if len(entry['evidence'])>=10:break
                if node in existing or node.endswith(':short-interval-v1') or not evidence_fingerprint(db,asset,rev,node):continue
                obs=json.loads(raw)
                if obs.get('modality')=='audio' and ':speech:' not in node:continue
                e=contextual_evidence(obs,node,'text')
                if timed(e):entry['evidence'].append(e);existing.add(node)
        # Prefer sources with reviewable intervals over poster-only members;
        # retain distinct membership rather than using extra hits as clips.
        chosen=sorted(assets,key=lambda k:(not bool(contextual_delivery([assets[k]])['scene_intervals']),
            -sum(1/(60+r) for r in ranks[k].values()),k))[:limit]
    else:
        chosen=sorted(assets,key=lambda k:(-sum(1/(60+r) for r in ranks[k].values()),k))[:limit]
    members=[{**assets[k],'rank_signals':ranks[k]} for k in chosen]
    timeline=sorted(members,key=lambda x:(x['capture_time_ms'] is None,x['capture_time_ms'] or 0,x['asset_id']))
    return {'kind':'cross_asset_query_candidate','discovery_type':discovery_type,'sources':timeline,'ranked_asset_count':len(members),
            **contextual_delivery(timeline),
            'basis':'distinct current video assets with query-retrieved visual or textual evidence; chronology where known',
            'requires_review':True,'event_verified':False,'project_verified':False,'render_authorized':False,'execution_authorized':False,
            'coverage':'retrieved evidence only; unexplored assets are not ruled out',
            **({'expansion':{'qualified_sources':len(assets),'selected_sources':len(members),
                'timed_sources':sum(bool(s['scene_intervals']) for s in timeline),
                'membership_only_sources':sum(not s['scene_intervals'] for s in timeline),
                'candidate_record_budget':650,'requires_review':True}} if expanded else {})}

def expand_contextual_candidates(db,channels,query,limit=50,*,discovery_type='project'):
    """Use the existing FTS index for bounded, distinct-source expansion.
    No model call, acquisition, synonym invention, or permission change.
    """
    terms=sorted({w for w in re.findall(r'[^\W_]+',query.casefold()) if len(w)>=3 and w not in
        {'the','and','with','for','from','this','that','video','videos','project','footage','about'}})
    if len(terms)>16:raise ValueError('Expanded discovery supports at most 16 query concepts')
    hits=[]
    if terms:
        expression='text:('+' OR '.join('"'+w+'"' for w in terms)+')'
        rows=db.execute("""SELECT r.id,r.asset_id,r.revision FROM retrieval_fts
            JOIN retrieval_records r ON r.rowid=retrieval_fts.rowid
            JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision AND a.source='apple_photos'
            LEFT JOIN context_nodes c ON c.node_id=r.id
            WHERE retrieval_fts MATCH ? AND r.provider='apple_photos' AND coalesce(c.active,1)=1
            AND (json_extract(r.payload,'$.predicate') IN ('visible_frame_description','sampled_video_description',
                'sampled_interval_description','sampled_visual_change','visible_poster_description','sampled_frame_caption_summary')
                OR json_extract(r.payload,'$.modality')='audio')
            ORDER BY rank,r.id LIMIT 600""",(expression,)).fetchall()
        hits=[{'node_id':node,'asset_id':asset,'revision':rev} for node,asset,rev in rows]
    # Interleave one hit per asset before additional evidence to avoid a
    # single densely sampled recording consuming the expanded shortlist.
    seed=list(channels.get('text',{}).get('matches',[])[:50])
    by_asset={};seen=set()
    for hit in seed+hits:
        key=(hit.get('asset_id'),hit.get('revision'));node=hit.get('node_id')
        if not node or node in seen:continue
        seen.add(node);bucket=by_asset.setdefault(key,[])
        if len(bucket)<6:bucket.append(hit)
    diverse=[bucket[i] for i in range(6) for bucket in by_asset.values() if i<len(bucket)]
    result=contextual_candidates(db,{**channels,'text':{'matches':diverse}},limit,
        discovery_type=discovery_type,query=query,expanded=True)
    result['expansion'].update(indexed_hits=len(hits),search_hits=len(seed),record_budget_reached=len(hits)==600)
    return result

RELATIONSHIP_SCHEMA = """
CREATE TABLE IF NOT EXISTS contextual_relationships(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, partition_key TEXT NOT NULL,
 payload TEXT NOT NULL, state TEXT NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS contextual_relationships_scope
 ON contextual_relationships(kind,partition_key,state,id);
CREATE TABLE IF NOT EXISTS contextual_relationship_cursor(
 id INTEGER PRIMARY KEY CHECK(id=1), next_year INTEGER NOT NULL, checked REAL NOT NULL);
"""

def year_bounds(year):
    if type(year) is not int or not 1<=year<=9998:raise ValueError('Invalid capture year')
    return tuple(int(datetime(y,1,1,tzinfo=timezone.utc).timestamp()*1000) for y in (year,year+1))

def current_source(db,asset,rev,policy):
    if policy.get('asset_ids') and asset not in policy['asset_ids']:return None
    rows=db.execute("""SELECT n.payload FROM native_assets n JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        JOIN media_assets a ON a.id=n.asset_id AND a.revision=? AND a.source='apple_photos'
        WHERE n.asset_id=? AND json_extract(n.payload,'$.revision')=a.revision
        AND json_extract(n.payload,'$.local_identifier')=n.local_id AND json_extract(n.payload,'$.media_type')='video'
        AND (? OR coalesce(json_extract(n.payload,'$.capture_kind'),'unknown') NOT IN ('screen_recording','screenshot'))
        AND NOT EXISTS(SELECT 1 FROM native_assets x WHERE x.agent_id=n.agent_id AND x.local_id=n.local_id AND x.asset_id!=n.asset_id)
        ORDER BY n.agent_id LIMIT 65""",(rev,asset,int(policy.get('include_screen_media',False)))).fetchall()
    if not rows or len(rows)>64:return None
    return [json.loads(row[0]) for row in rows]

def relationship_policy(db):
    row=db.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()
    return json.loads(row[0]) if row else {}

def relationship_scope(policy):
    return identity({'asset_ids':sorted(set(policy.get('asset_ids',[]))),
                     'include_screen_media':bool(policy.get('include_screen_media',False))})

def evidence_fingerprint(db,asset,rev,record_id):
    row=db.execute("""SELECT r.payload,r.vector FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.id=? AND r.asset_id=? AND r.revision=? AND r.provider='apple_photos' AND coalesce(c.active,1)=1""",
        (record_id,asset,rev)).fetchone()
    if not row:return None
    if record_id.endswith(':prepared-caption-v1'):
        try:from .frame_caption_admission import active_lineage
        except ImportError:from frame_caption_admission import active_lineage
        if not active_lineage(db,record_id):return None
    if record_id.endswith(':prepared-poster-description-v1'):
        try:from .prepared_poster_description import active_lineage
        except ImportError:from prepared_poster_description import active_lineage
        if not active_lineage(db,record_id):return None
    if record_id.endswith(':prepared-caption-summary-v1'):
        try:from .prepared_caption_summary import active
        except ImportError:from prepared_caption_summary import active
        if not active(db,record_id):return None
    if ':speech:' in record_id:
        try:from .transcription import speech_record_active
        except ImportError:from transcription import speech_record_active
        if not speech_record_active(db,record_id,asset,rev,json.loads(row[0])):return None
    return identity({'payload':json.loads(row[0]),'vector_sha256':hashlib.sha256(row[1]).hexdigest() if row[1] is not None else None})

def contextual_fingerprint(db,asset,rev,record_id,channel):
    """Pin recognized passages independently of their derived search vectors."""
    strict=evidence_fingerprint(db,asset,rev,record_id)
    if strict is None:return None
    if channel!='text' or ':speech:' not in record_id:return strict
    try:from .transcription import speech_segment
    except ImportError:from transcription import speech_segment
    segment=speech_segment(db,record_id,asset,rev)
    if segment is None:return None
    return identity({'contract':'contextual-speech-evidence-v1','asset':asset,
        'revision':rev,'record_id':record_id,'segment':segment})

def contextual_editorial_proposal(db,key,*,current=True,scene_limit=12):
    """Deterministic private review draft from an existing validated group.
    No inference, source acquisition, rendering or claims of narrative causality.
    """
    if type(scene_limit) is not int or not 2<=scene_limit<=600:raise ValueError('Invalid scene budget')
    if not isinstance(key,str) or not re.fullmatch(r'[a-f0-9]{64}',key):raise ValueError('Invalid saved group identity')
    row=db.execute("SELECT payload,state FROM contextual_relationships WHERE id=? AND kind='contextual_collection_candidate'",(key,)).fetchone()
    if not row or (current and row[1]!='current'):raise ValueError('Saved group unavailable or superseded')
    group=json.loads(row[0])
    if identity(group)!=key or not RelationshipLedger.valid(db,group,relationship_policy(db)):
        raise ValueError('Saved group evidence changed')
    # Legacy snapshots can lack interval metadata. Reconstruct only from current
    # records, preserving the exact original evidence identity.
    for source in group['sources']:
        source['duration_seconds']=contextual_duration(current_source(db,source['asset_id'],source['revision'],relationship_policy(db)))
        for entry in source['evidence']:
            obs=json.loads(db.execute('SELECT payload FROM retrieval_records WHERE id=?',(entry['record_id'],)).fetchone()[0])
            entry.update(contextual_evidence(obs,entry['record_id'],entry['channel']))
    contextual_delivery(group['sources'])
    selected=[]
    for source in group['sources']:
        choices=[s for s in source['scene_intervals'] if 0<s['end_us']-s['start_us']<=120_000_000]
        if not choices:continue
        # Prefer genuine speech spans, then interval observations, then frame
        # review context. Never truncate recognized speech to meet a target.
        best=min(choices,key=lambda s:(s['evidence_modality']!='speech',s['interval_basis']!='observed_interval',
            -(s['end_us']-s['start_us']),s['start_us'],s['evidence_id']))
        selected.append({k:best[k] for k in ('asset_id','revision','start_us','end_us','evidence_id','evidence_modality','interval_basis')})
    eligible=len(selected)
    if eligible>scene_limit:selected=[selected[round(i*(eligible-1)/(scene_limit-1))] for i in range(scene_limit)]
    plan={'schema_version':1,'kind':'contextual_editorial_review','relationship_id':key,
        'title':group.get('title','Saved group')[:100],'discovery_type':group.get('discovery_type','collection'),
        'scenes':selected,'eligible_sources':eligible,'source_count':len(group['sources']),
        'duration_us':sum(s['end_us']-s['start_us'] for s in selected),
        'sequence_basis':'Capture order where known; one preferred observed passage or review window per source',
        'speech_sources':sum(s['evidence_modality']=='speech' for s in selected),
        'requires_review':True,'narrative_verified':False,'render_authorized':False,'publishing_allowed':False}
    return {**plan,'plan_id':identity(plan),'draft_available':len(selected)>=2}


def contextual_destination_proposal(db,key,profile,config,*,current=True,scene_limit=12,duration_budget_us=None):
    """Bounded editorial review candidates; never claim rights or continuous action.

    Existing v1 proposal identities remain unchanged. This version preserves
    complete speech passages and uses a separate identity per creator policy.
    """
    if type(scene_limit) is not int or not 2<=scene_limit<=600:raise ValueError('Invalid scene budget')
    if duration_budget_us is not None and (type(duration_budget_us) is not int or not 0<duration_budget_us<=72_000_000_000):raise ValueError('Invalid duration budget')
    if not isinstance(key,str) or not re.fullmatch(r'[a-f0-9]{64}',key):raise ValueError('Invalid saved group identity')
    row=db.execute("SELECT payload,state FROM contextual_relationships WHERE id=? AND kind='contextual_collection_candidate'",(key,)).fetchone()
    if not row or (current and row[1]!='current'):raise ValueError('Saved group unavailable or superseded')
    group=json.loads(row[0]);policy=relationship_policy(db)
    if identity(group)!=key or not RelationshipLedger.valid(db,group,policy):raise ValueError('Saved group evidence changed')
    eligible=[];excluded=0
    for index,source in enumerate(group['sources']):
        if config['requires_commercial_scope']:
            scope=db.execute('SELECT visibility FROM asset_scopes WHERE asset_id=?',(source['asset_id'],)).fetchone()
            if not scope or scope[0]!='commercial_candidate':
                excluded+=1;continue
        source['duration_seconds']=contextual_duration(current_source(db,source['asset_id'],source['revision'],policy))
        for entry in source['evidence']:
            obs=json.loads(db.execute('SELECT payload FROM retrieval_records WHERE id=?',(entry['record_id'],)).fetchone()[0])
            entry.update(contextual_evidence(obs,entry['record_id'],entry['channel']))
        contextual_delivery([source])
        for scene in source['scene_intervals']:
            length=scene['end_us']-scene['start_us']
            if not 0<length<=120_000_000:continue
            if profile=='blackbox_stock':
                # Stock is independent footage, not speech or speculative frame context.
                if scene['evidence_modality']!='visual' or scene['interval_basis']!='observed_interval':continue
                lo,hi=config['preferred_seconds']
                if not lo*1_000_000<=length<=hi*1_000_000:continue
            eligible.append((index,scene))
    def rank(item):
        index,s=item
        return (s['evidence_modality']!='speech',s['interval_basis']!='observed_interval',
                -(s['end_us']-s['start_us']),index,s['start_us'],s['evidence_id'])
    def overlaps(a,b):
        return a['asset_id']==b['asset_id'] and a['start_us']<b['end_us'] and b['start_us']<a['end_us']
    # First spread across distinct sources, then add additional nonoverlapping
    # passages. For short formats use the configured upper bound, not a
    # fabricated minimum duration. No automatic truncation or padding.
    first={};rest=[]
    for item in sorted(eligible,key=rank):
        if item[0] not in first:first[item[0]]=item
        else:rest.append(item)
    chosen=[];total=0
    budget=config['preferred_output_seconds'][1]*1_000_000
    candidates=list(first.values())+rest
    if profile=='blackbox_stock':budget=12*120_000_000
    if duration_budget_us is not None:budget=duration_budget_us
    for index,scene in candidates:
        length=scene['end_us']-scene['start_us']
        if len(chosen)>=scene_limit:break
        if total+length>budget or any(overlaps(scene,old) for _,old in chosen):continue
        chosen.append((index,scene));total+=length
    chosen.sort(key=lambda item:(item[0],item[1]['start_us'],item[1]['end_us'],item[1]['evidence_id']))
    scenes=[{k:s[k] for k in ('asset_id','revision','start_us','end_us','evidence_id','evidence_modality','interval_basis')} for _,s in chosen]
    distinct=len({s['asset_id'] for s in scenes})
    speech_sources=len({s['asset_id'] for s in scenes if s['evidence_modality']=='speech'})
    plan={'schema_version':2,'kind':'contextual_editorial_review','relationship_id':key,
          'title':group.get('title','Saved group')[:100],'discovery_type':group.get('discovery_type','collection'),
          'profile':profile,'profile_digest':identity(config),'profile_version':config['version'],
          'preferred_output_seconds':config['preferred_output_seconds'],'aspect_preference':config['aspect_preference'],
          'scenes':scenes,'eligible_sources':len(first),'source_count':len(group['sources']),
          'excluded_scope_sources':excluded,'duration_us':total,'speech_sources':speech_sources,
          'sequence_basis':('Independent stock interval candidates; no concatenation' if profile=='blackbox_stock' else
             'Capture order where known; complete nonoverlapping passages, source diversity first'),
          'requires_review':True,'narrative_verified':False,'render_authorized':False,'publishing_allowed':False,
          'output_kind':'independent_stock_candidates' if profile=='blackbox_stock' else 'private_composition_review',
          'duration_preference_met':None if profile=='blackbox_stock' else config['preferred_output_seconds'][0]*1_000_000<=total<=budget,
          'missing_evidence':['rights_clearance','continuity','technical_quality','destination_review']}
    return {**plan,'plan_id':identity(plan),'draft_available':profile!='blackbox_stock' and distinct>=2}


def chapter_review_evidence(scenes, interval_index):
    """Describe only the exact current observed intervals chosen for review."""
    references=[]
    for scene in scenes:
        key=tuple(scene[k] for k in ('asset_id','revision','evidence_id','start_us','end_us'))
        evidence=interval_index.get(key)
        if evidence is None or any(evidence.get(k)!=scene.get(k) for k in ('evidence_modality','interval_basis')):
            raise ValueError('Chapter interval evidence changed')
        excerpt=evidence.get('excerpt')
        references.append({**{k:scene[k] for k in ('asset_id','revision','evidence_id','start_us','end_us','evidence_modality','interval_basis')},
            'excerpt':excerpt[:200] if isinstance(excerpt,str) else None,
            'provenance':evidence.get('provenance')})
    preferred=next((r for r in references if r['evidence_modality']=='speech' and r['excerpt'] and r['excerpt'].strip()),None)
    if preferred is None:
        preferred=next((r for r in references if r['excerpt'] and r['excerpt'].strip()),None)
    return {'suggested_title':preferred['excerpt'][:100].strip() if preferred else None,
        'title_evidence_id':preferred['evidence_id'] if preferred else None,
        'title_basis':'verbatim observation excerpt; candidate label only',
        'references':references,'requires_review':True,'narrative_verified':False,
        'continuity_verified':False,'render_authorized':False,'publishing_allowed':False}


def group_review_title(chapters):
    """Suggest only recurring observed terms, never assert a narrative."""
    stops={'the','and','with','from','this','that','these','those','there','here','have','were',
           'will','just','some','video','footage','scene','show','shows','showing','looks','like',
           'very','really','your','they','them','then','than','into','could','would','about',
           'what','when','where','while','person','people','camera','visible','appears'}
    terms={}
    for chapter in chapters:
        for ref in chapter['review_evidence']['references']:
            if ref['interval_basis']!='observed_interval' or not ref.get('excerpt'):continue
            for word in set(re.findall(r'[^\W_]+',ref['excerpt'][:100].casefold())):
                if len(word)<4 or word in stops or word.isdecimal():continue
                sources=terms.setdefault(word,{})
                old=sources.get(ref['asset_id'])
                if old is None or (ref['evidence_id'],ref['start_us'],ref['end_us'])<(old['evidence_id'],old['start_us'],old['end_us']):
                    sources[ref['asset_id']]=ref
    ranked=sorted((word for word,refs in terms.items() if len(refs)>=2),
                  key=lambda word:(-len(terms[word]),word))[:4]
    if len(ranked)<2:ranked=[]
    return {'suggested_title':' · '.join(ranked) if ranked else None,
        'title_basis':'Recurring terms in observed intervals from independent sources; candidate label only',
        'term_evidence':{word:[terms[word][asset] for asset in sorted(terms[word])[:2]] for word in ranked},
        'requires_review':True,'narrative_verified':False,'continuity_verified':False,
        'render_authorized':False,'publishing_allowed':False}


def contextual_chapter_proposal(db,key,profile=None,config=None,*,current=True,max_chapters=50):
    """Partition current canonical scene proposals without splitting source passages.

    Each chapter carries the existing proposal contract and may enter the same
    track planner independently. Chapters are review divisions, not verified
    scene transitions, musical boundaries or a continuous rendered production.
    """
    if type(max_chapters) is not int or not 1<=max_chapters<=50:
        raise ValueError('Invalid chapter budget')
    if profile is None:
        if config is not None:raise ValueError('A creator profile is required')
        full=contextual_editorial_proposal(db,key,current=current,scene_limit=600)
        chapter_budget=12*120_000_000
    else:
        if not isinstance(profile,str) or not isinstance(config,dict):raise ValueError('Invalid creator profile')
        full=contextual_destination_proposal(db,key,profile,config,current=current,
            scene_limit=600,duration_budget_us=72_000_000_000)
        chapter_budget=config['preferred_output_seconds'][1]*1_000_000
    stock=full.get('output_kind')=='independent_stock_candidates'
    if stock:chapter_budget=12*120_000_000  # Collections of independent clips, never concatenation.
    chunks=[];pending=[];duration=0;overlong=capacity=0
    for scene in full['scenes']:
        length=scene['end_us']-scene['start_us']
        if length>chapter_budget:
            overlong+=1;continue  # Never splice speech to fit a format preference.
        if pending and (len(pending)>=12 or duration+length>chapter_budget):
            chunks.append(pending);pending=[];duration=0
        if len(chunks)>=max_chapters:
            capacity+=1;continue
        pending.append(scene);duration+=length
    if pending:chunks.append(pending)
    # Reopen and validate the saved evidence before attaching review excerpts.
    row=db.execute("SELECT payload,state FROM contextual_relationships WHERE id=? AND kind='contextual_collection_candidate'",(key,)).fetchone()
    if not row or (current and row[1]!='current'):raise ValueError('Saved group unavailable or superseded')
    group=json.loads(row[0]);policy=relationship_policy(db)
    if identity(group)!=key or not RelationshipLedger.valid(db,group,policy):raise ValueError('Saved group evidence changed')
    interval_index={}
    for source in group['sources']:
        source['duration_seconds']=contextual_duration(current_source(db,source['asset_id'],source['revision'],policy))
        for entry in source['evidence']:
            record=db.execute('SELECT payload FROM retrieval_records WHERE id=?',(entry['record_id'],)).fetchone()
            if not record:raise ValueError('Chapter interval evidence changed')
            entry.update(contextual_evidence(json.loads(record[0]),entry['record_id'],entry['channel']))
        contextual_delivery([source])
        for evidence in source['scene_intervals']:
            interval_index[tuple(evidence[k] for k in ('asset_id','revision','evidence_id','start_us','end_us'))]=evidence
    chapters=[];offset=0;chosen=[]
    for index,scenes in enumerate(chunks,1):
        length=sum(s['end_us']-s['start_us'] for s in scenes)
        plan={k:v for k,v in full.items() if k not in ('plan_id','draft_available')}
        plan.update(title=(full['title'][:80]+' · Chapter '+str(index))[:100],scenes=scenes,
                    duration_us=length,speech_sources=len({s['asset_id'] for s in scenes if s['evidence_modality']=='speech'}))
        if profile is not None:
            plan['duration_preference_met']=None if stock else config['preferred_output_seconds'][0]*1_000_000<=length<=chapter_budget
        plan_id=identity(plan)
        plan.update(plan_id=plan_id,draft_available=not stock and len({s['asset_id'] for s in scenes})>=2)
        chapters.append({'chapter_id':plan_id,'index':index,'timeline_start_us':offset,'plan':plan,
            'review_evidence':chapter_review_evidence(scenes,interval_index)})
        offset+=length;chosen.extend(scenes)
    result={'schema_version':1,'kind':'contextual_editorial_chapters','relationship_id':key,
        'title':full['title'],'profile':profile,'chapters':chapters,'chapter_count':len(chapters),
        'group_review_title':group_review_title(chapters),
        'scene_count':len(chosen),'source_count':full['source_count'],
        'planned_sources':len({s['asset_id'] for s in chosen}),'eligible_sources':full['eligible_sources'],
        'excluded_scope_sources':full.get('excluded_scope_sources',0),
        'unplanned_sources':full['source_count']-len({s['asset_id'] for s in chosen}),
        'excluded_overlong_scenes':overlong,'excluded_capacity_scenes':capacity,
        'duration_us':offset,'rate':1_000_000,'max_scenes_per_chapter':12,
        'max_chapters':max_chapters,'chapter_duration_budget_us':chapter_budget,
        'output_kind':full.get('output_kind','private_composition_review'),
        'sequence_basis':full['sequence_basis'],
        'boundary_basis':'Complete source intervals; scene count and destination duration budget, not narrative or acoustic boundaries',
        'requires_review':True,'narrative_verified':False,'continuity_verified':False,
        'execution_authorized':False,'render_authorized':False,'publishing_allowed':False}
    if profile is not None:
        result.update(profile_digest=full['profile_digest'],profile_version=full['profile_version'],
            preferred_output_seconds=full['preferred_output_seconds'],aspect_preference=full['aspect_preference'])
    return {**result,'chapter_plan_id':identity(result)}


def editorial_track_review(plan, observations, *, supplemental_visual=None):
    """Deterministic, non-executable track proposal from a validated scene plan.

    Speech stays in original source order and at its full recognized duration.
    B-roll is a candidate visual overlay, not asserted semantic/AV alignment.
    A sequential composition cannot execute this contract.
    """
    if plan.get('output_kind')=='independent_stock_candidates':
        raise ValueError('Independent stock intervals do not form a narrative track plan')
    scenes=plan['scenes']
    speech=[s for s in scenes if s['evidence_modality']=='speech']
    visual=[s for s in scenes if s['evidence_modality']=='visual']
    stops={'the','and','with','from','this','that','these','those','there','here','have','has','are','was','were',
           'will','just','some','video','footage','scene','show','shows','showing','looks','like','very','really',
           'you','your','our','they','them','then','than','into','for','not','can','could','would','about','what','when','where'}
    def terms(s):
        text=observations.get(s['evidence_id'],{}).get('value')
        if not isinstance(text,str):return set()
        return {w for w in re.findall(r'[^\W_]+',text[:4000].casefold()) if len(w)>=3 and w not in stops}
    def segment(s,offset):
        return {**s,'timeline_start_us':offset,'duration_us':s['end_us']-s['start_us']}
    expanded=supplemental_visual is not None
    candidate_visual=visual
    if expanded:
        # Additional scenes come from current, destination-scoped chapter plans.
        # Do not alter the primary picture/dialogue sequence or legacy identity.
        by_evidence={s['evidence_id']:s for s in visual}
        for scene in supplemental_visual:
            if scene['evidence_modality']=='visual' and scene['interval_basis']=='observed_interval':
                by_evidence.setdefault(scene['evidence_id'],scene)
        candidate_visual=list(by_evidence.values())
    picture=[];dialogue=[];overlays=[];used=set();offset=0
    for scene in speech or visual:
        base=segment(scene,offset)
        picture.append({**base,'role':'source_picture','picture_content_verified':False})
        if speech:
            dialogue.append({**base,'role':'recognized_speech','gain_policy':'preserve_source',
                'receipt_text':observations.get(scene['evidence_id'],{}).get('value',''),
                'transcription_verified_by_operator':False})
            # Only independent observed intervals with concrete shared terms.
            # Do not manufacture a visual span from point/frame-only evidence.
            choices=[]
            for candidate in candidate_visual:
                if candidate['asset_id']==scene['asset_id'] or candidate['evidence_id'] in used:continue
                if candidate['interval_basis']!='observed_interval':continue
                length=candidate['end_us']-candidate['start_us']
                if length<=0 or (not expanded and length>base['duration_us']):continue
                shared=terms(scene)&terms(candidate)
                if len(shared)<2:continue
                fit=min(length,base['duration_us'])
                choices.append((-len(shared),-fit,candidate['asset_id'],candidate['start_us'],candidate['evidence_id'],candidate,sorted(shared)))
            if choices:
                *_,chosen,shared=min(choices,key=lambda x:x[:5])
                used.add(chosen['evidence_id'])
                if expanded:
                    # Trim only inside a real observed interval, retaining its full bounds.
                    chosen={**chosen,'observed_source_start_us':chosen['start_us'],
                            'observed_source_end_us':chosen['end_us'],
                            'end_us':min(chosen['end_us'],chosen['start_us']+base['duration_us'])}
                overlays.append({**segment(chosen,offset),'role':'candidate_broll','gain_policy':'mute_overlay_audio',
                    'supports_evidence_id':scene['evidence_id'],'shared_terms':shared,
                    'alignment_basis':('lexical overlap; bounded observed interval excerpt; timing and picture require review' if expanded else 'lexical overlap; proposed passage start, timing not verified'),
                    'requires_review':True})
        offset+=base['duration_us']
    tracks={'picture':picture,'dialogue':dialogue,'broll_candidates':overlays}
    contract={'schema_version':1,'kind':'editorial_track_review','relationship_id':plan['relationship_id'],
        'base_plan_id':plan['plan_id'],'profile':plan.get('profile'),'rate':1000000,'duration_us':offset,
        **({'expanded_broll':True} if expanded else {}),
        'tracks':tracks,'unused_visual_evidence_ids':[s['evidence_id'] for s in visual if speech and s['evidence_id'] not in used],
        'sequence_basis':'complete recognized passages in existing capture order' if speech else 'visual-only sequential review',
        'speech_available':bool(speech),'audio_policy':'preserve_dialogue_mute_candidate_overlay' if speech else 'original_audio_unverified',
        'narrative_verified':False,'alignment_verified':False,'requires_review':True,
        'execution_authorized':False,'render_authorized':False,'publishing_allowed':False}
    return {**contract,'track_plan_id':identity(contract),'state':'review_only',
            'blockers':['multitrack_executor_not_commissioned','source_playback_unverified','operator_review_required']+
                       ([] if speech else ['recognized_speech_unavailable'])}

class RelationshipLedger:
    """Durable candidate snapshots. Stored evidence never grants media access."""
    def __init__(self,runtime):
        self.r=runtime;self.lock=threading.Lock();self.next_scan=0.
        with self.r.db() as db:db.executescript(RELATIONSHIP_SCHEMA)

    def _save(self,db,kind,partition,payload,now):
        key=identity(payload)
        db.execute("""INSERT INTO contextual_relationships VALUES(?,?,?,?, 'current',?)
            ON CONFLICT(id) DO UPDATE SET state='current',updated=excluded.updated""",
            (key,kind,partition,canonical(payload),now))
        return key

    def reconcile_capture_year(self,year,automatic=False):
        start,end=year_bounds(year)
        # Read without a write lock; revalidate exact evidence before publication.
        with self.r.db() as db:
            db.execute('BEGIN')
            policy=relationship_policy(db);scope=relationship_scope(policy)
            report=capture_sessions(db,start,end,_all=True,_geo=True)
        partition=scope+':'+str(year);now=time.time();keys=[]
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if relationship_scope(relationship_policy(db))!=scope:raise ValueError('Discovery scope changed')
            for group in report['sessions']:
                # Revision-bound snapshot; current readers independently revalidate.
                payload={'schema_version':1,'kind':'recording_session_candidate','scope':scope,
                         'sources':group['sources'],'start_ms':group['start_ms'],'end_ms':group['end_ms'],
                         'basis':group['basis'],'requires_review':True,'event_verified':False}
                keys.append(self._save(db,payload['kind'],partition,payload,now))
            db.execute("UPDATE contextual_relationships SET state='superseded' WHERE kind='recording_session_candidate' AND partition_key=? AND updated<? AND state='current'",(partition,now))
            geographic=report['geographic']
            for group in geographic['sessions']:
                payload={'schema_version':1,'kind':'spatiotemporal_session_candidate','scope':scope,
                         'sources':group['sources'],'start_ms':group['start_ms'],'end_ms':group['end_ms'],
                         'radius_m':geographic['radius_m'],'gap_minutes':geographic['gap_minutes'],
                         'basis':'capture time and rounded provider locations within anchor radius; accuracy may be unknown; not a verified event',
                         'requires_review':True,'event_verified':False}
                self._save(db,payload['kind'],partition,payload,now)
            db.execute("UPDATE contextual_relationships SET state='superseded' WHERE kind='spatiotemporal_session_candidate' AND partition_key=? AND updated<? AND state='current'",(partition,now))
            if automatic:
                earliest=report['earliest_capture_ms']
                low=datetime.fromtimestamp(earliest/1000,timezone.utc).year if earliest is not None else year
                latest=report['latest_capture_ms']
                high=min(9998,datetime.fromtimestamp(latest/1000,timezone.utc).year) if latest is not None else year
                next_year=high if year<=low else year-1
                db.execute('INSERT OR REPLACE INTO contextual_relationship_cursor VALUES(1,?,?)',(next_year,now))
        return {'year':year,'candidates':len(keys),'dated_in_range':report['dated_in_range'],
                'geo_candidates':len(geographic['sessions']),'located_videos':geographic['located'],'usable_locations':geographic['usable'],
                'scope':scope,'execution_authorized':False}

    def step(self):
        if time.monotonic()<self.next_scan or not self.lock.acquire(False):return False
        try:
            self.next_scan=time.monotonic()+60
            with self.r.db() as db:
                row=db.execute('SELECT next_year FROM contextual_relationship_cursor WHERE id=1').fetchone()
            year=row[0] if row else datetime.now(timezone.utc).year
            self.reconcile_capture_year(year,automatic=True)
            return True
        finally:self.lock.release()

    def save_context(self,db,result,query,*,automatic_parent=None):
        discovery_type=result.get('discovery_type','collection')
        if discovery_type not in CONTEXT_DISCOVERY_TYPES:raise ValueError('Invalid contextual discovery type')
        if type(query) is not str or not query.strip() or len(query)>1000:raise ValueError('Invalid contextual discovery query')
        if len(result['sources'])<2:return None
        policy=relationship_policy(db);scope=relationship_scope(policy)
        sources=[]
        for item in result['sources']:
            evidence=[]
            for entry in item['evidence']:
                fp=contextual_fingerprint(db,item['asset_id'],item['revision'],entry['record_id'],entry['channel'])
                if fp is None:raise ValueError('Relationship evidence changed')
                observation=json.loads(db.execute('SELECT payload FROM retrieval_records WHERE id=?',(entry['record_id'],)).fetchone()[0])
                evidence.append({**contextual_evidence(observation,entry['record_id'],entry['channel']),'fingerprint':fp,'fingerprint_basis':'contextual-v1'})
            if not evidence:raise ValueError('Missing contextual evidence')
            refs=current_source(db,item['asset_id'],item['revision'],policy)
            if not refs:raise ValueError('Relationship source changed')
            sources.append({**{k:item[k] for k in ('asset_id','revision','capture_time_ms','time_basis')},
                'duration_seconds':contextual_duration(refs),'evidence':evidence})
        query_hash=identity(query.strip().casefold())
        if automatic_parent is not None:
            if not isinstance(automatic_parent,str) or not re.fullmatch(r'[a-f0-9]{64}',automatic_parent):raise ValueError('Invalid refinement parent')
            parent=db.execute("SELECT payload FROM contextual_relationships WHERE id=? AND kind='contextual_collection_candidate' AND state='current'",(automatic_parent,)).fetchone()
            if not parent:raise ValueError('Refinement parent changed')
            prior=json.loads(parent[0])
            if prior.get('automatic_refinement') or prior.get('query_digest')!=query_hash or prior.get('discovery_type')!=discovery_type or not self.valid(db,prior,policy):raise ValueError('Invalid refinement parent evidence')
        payload={'schema_version':1,'kind':'contextual_collection_candidate','scope':scope,
                 'discovery_type':discovery_type,'title':query.strip()[:120],'title_basis':'query_label',
                 'query_digest':query_hash,'sources':sources,'basis':result['basis'],
                 'requires_review':True,'event_verified':False,'project_verified':False}
        # Expansion is a distinct reviewed variant; do not supersede the
        # original narrow project or its existing composition drafts.
        if result.get('expansion'):payload['basis']='Expanded query-grounded distinct recordings; poster/summary membership is not timeline evidence'
        if automatic_parent is not None:
            payload.update(automatic_refinement=True,refines_group_id=automatic_parent,
                basis='Automatic candidate refinement from current query-grounded speech and visual evidence; original project and reviewed drafts retained')
        now=time.time();partition=scope+':'+discovery_type+':'+query_hash+(':expanded' if result.get('expansion') else '')
        if automatic_parent is not None:partition=scope+':'+discovery_type+':'+query_hash+':automatic-expanded'
        key=self._save(db,payload['kind'],partition,payload,now)
        db.execute("UPDATE contextual_relationships SET state='superseded' WHERE kind=? AND partition_key=? AND id!=? AND state='current'",(payload['kind'],partition,key))
        return key

    @staticmethod
    def valid(db,payload,policy):
        if payload['scope']!=relationship_scope(policy):return False
        for item in payload['sources']:
            asset,rev=item['asset_id'],item['revision']
            refs=current_source(db,asset,rev,policy)
            if not refs:return False
            times=[t for ref in refs if (t:=capture_timestamp(ref)) is not None]
            stamp=item['capture_time_ms']
            if stamp is not None:
                if not times or any(t[0]//1000!=stamp//1000 for t in times):return False
                typed=[t[0] for t in times if t[1]=='typed_provider_creation_date']
                if typed and (len(set(typed))!=1 or (item['time_basis']=='typed_provider_creation_date' and typed[0]!=stamp)):return False
            if payload['kind'] in ('recording_session_candidate','spatiotemporal_session_candidate'):
                if stamp is None or any(ref.get('duration')!=item['duration_seconds'] for ref in refs):return False
                if payload['kind']=='spatiotemporal_session_candidate':
                    loc=consistent_location([location_value(ref) for ref in refs])
                    if loc is None or identity(loc)!=item['location_fingerprint']:return False
            else:
                if 'duration_seconds' in item and contextual_duration(refs)!=item['duration_seconds']:return False
                for evidence in item['evidence']:
                    basis=evidence.get('fingerprint_basis')
                    if basis not in (None,'contextual-v1'):return False
                    fp=(contextual_fingerprint(db,asset,rev,evidence['record_id'],evidence['channel'])
                        if basis=='contextual-v1' else evidence_fingerprint(db,asset,rev,evidence['record_id']))
                    if fp is None or fp!=evidence['fingerprint']:return False
        return True

    def list(self,kind=None,limit=20, *, discovery_type=None):
        if kind not in (None,'recording_session_candidate','contextual_collection_candidate','spatiotemporal_session_candidate') or not 1<=limit<=50:raise ValueError('Invalid relationship filter')
        if discovery_type is not None and discovery_type not in CONTEXT_DISCOVERY_TYPES:raise ValueError('Invalid contextual discovery type')
        with self.r.db() as db:
            db.execute('BEGIN')
            policy=relationship_policy(db);scope=relationship_scope(policy)
            sql="SELECT id,payload FROM contextual_relationships WHERE state='current' AND partition_key LIKE ?"
            args=[scope+':%']
            if kind:sql+=' AND kind=?';args.append(kind)
            if discovery_type is not None:
                sql+=" AND kind='contextual_collection_candidate' AND coalesce(json_extract(payload,'$.discovery_type'),'collection')=?"
                args.append(discovery_type)
            rows=db.execute(sql+' ORDER BY updated DESC,id LIMIT ?',args+[limit*2]).fetchall()
            result=[]
            for key,raw in rows:
                try:
                    payload=json.loads(raw)
                    if identity(payload)!=key or not self.valid(db,payload,policy):continue
                    if payload['kind']=='spatiotemporal_session_candidate':
                        for item in payload['sources']:item.pop('location_fingerprint',None)
                    if payload['kind']=='contextual_collection_candidate':
                        payload.setdefault('discovery_type','collection');payload.setdefault('project_verified',False)
                        for source in payload['sources']:
                            source.setdefault('duration_seconds',contextual_duration(current_source(db,source['asset_id'],source['revision'],policy)))
                            for entry in source['evidence']:
                                observation=json.loads(db.execute('SELECT payload FROM retrieval_records WHERE id=?',(entry['record_id'],)).fetchone()[0])
                                entry.update(contextual_evidence(observation,entry['record_id'],entry['channel']))
                        payload.update(contextual_delivery(payload['sources']))
                    result.append({'relationship_id':key,**payload,'execution_authorized':False,'render_authorized':False})
                    if len(result)>=limit:break
                except (ValueError,KeyError,TypeError,AttributeError):continue
        return {'relationships':result,'scope':'current validated evidence; bounded page','execution_authorized':False}

# Fixed-radius spatial buckets in Earth-centered coordinates handle the date line
# and poles without a full pairwise scan or extra persistent coordinate store.
GEO_RADIUS_M=500
GEO_GAP_MS=5*60_000
EARTH_RADIUS_M=6371008.8

def location_value(payload):
    value=payload.get('location_observation')
    if not isinstance(value,dict) or value.get('state')!='observed':return None
    lat,lon,accuracy=(value.get(k) for k in ('latitude','longitude','accuracy_m'))
    if type(lat) not in (int,float) or type(lon) not in (int,float) or not -90<=lat<=90 or not -180<=lon<=180:return None
    if accuracy is not None and (type(accuracy) is not int or not 0<=accuracy<=100000):return None
    return (round(lat,4),round(lon,4),accuracy)

def consistent_location(values):
    observed=[v for v in values if v is not None]
    if not observed or len({v[:2] for v in observed})!=1:return None
    accuracy=None if any(v[2] is None for v in observed) else max(v[2] for v in observed)
    return (*observed[0][:2],accuracy)

def earth_point(loc):
    lat,lon=map(math.radians,loc[:2])
    return tuple(EARTH_RADIUS_M*v for v in (math.cos(lat)*math.cos(lon),math.cos(lat)*math.sin(lon),math.sin(lat)))

def geographic_distance(a,b):
    chord=math.dist(a,b)
    return 2*EARTH_RADIUS_M*math.asin(min(1,chord/(2*EARTH_RADIUS_M)))

def geographic_groups(dated):
    from collections import defaultdict,deque
    cells=defaultdict(deque);groups=[];located=0;usable=0
    for item in dated:
        loc=item.get('_location')
        if loc is None:continue
        located+=1
        if loc[2] is not None and loc[2]>GEO_RADIUS_M:continue
        usable+=1
        stamp=item['capture_time_ms'];point=earth_point(loc)
        cell=tuple(math.floor(v/GEO_RADIUS_M) for v in point)
        best=None;best_distance=float('inf')
        for delta in product((-1,0,1),repeat=3):
            key=tuple(v+d for v,d in zip(cell,delta))
            bucket=cells.get(key)
            if not bucket:continue
            # Each bucket is capped; stale candidates are ignored. This is a
            # bounded candidate generator, not exhaustive DBSCAN.
            for idx in reversed(bucket):
                group=groups[idx]
                if len(group['sources'])>=MAX_SESSION_MEMBERS or stamp-group['_coverage_end_ms']>GEO_GAP_MS or stamp-group['start_ms']>12*3600000:continue
                distance=geographic_distance(point,group['_anchor'])
                # Rounded coordinates add up to about 16 m pairwise uncertainty.
                margin=16+(loc[2] or 0)+(group['_accuracy'] or 0)
                if distance+margin<=GEO_RADIUS_M and distance<best_distance:
                    best,best_distance=idx,distance
        source={k:v for k,v in item.items() if k!='_location'}
        source['location_fingerprint']=identity(loc)
        source['location_accuracy_known']=loc[2] is not None
        if best is None:
            groups.append({'start_ms':stamp,'end_ms':stamp,'_coverage_end_ms':stamp+round(item['duration_seconds']*1000),'_anchor':point,'_accuracy':loc[2],'sources':[source]})
            cells[cell].append(len(groups)-1)
            if len(cells[cell])>64:cells[cell].popleft()
        else:
            groups[best]['sources'].append(source);groups[best]['end_ms']=stamp
            groups[best]['_coverage_end_ms']=max(groups[best]['_coverage_end_ms'],stamp+round(item['duration_seconds']*1000))
    result=[]
    for group in groups:
        if len(group['sources'])<2:continue
        result.append({k:v for k,v in group.items() if not k.startswith('_')})
    return {'located':located,'usable':usable,'sessions':result,'radius_m':GEO_RADIUS_M,'gap_minutes':GEO_GAP_MS//60000}
