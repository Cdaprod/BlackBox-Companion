"""Owner-only derived proposals from one current asset; no media, inference or writes."""
import hashlib
import json
import math
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

LIMIT = 128
POLICY = 'semantic-metadata-proposal-v1'
# Deliberately exclude identity, people, location and generic scene labels.
LABELS = frozenset('workshop machinery metalworking hand_tools electronics 3d_printing air_pump vehicles food dining breakfast fabrication electrical_work woodworking cooking construction software artwork music sports'.split())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def text(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value.encode('utf-8')) <= limit and not any(ord(c)<32 and c not in '\n\r\t' or ord(c)==127 for c in value)


def decoded(value):
    try: result = json.loads(value)
    except (ValueError, TypeError): return {}
    return result if isinstance(result, dict) else {}


def point(value):
    return type(value) in (int,float) and math.isfinite(value) and 0<=value<=86400


def frame_hash(value):
    return isinstance(value,str) and len(value)==71 and value.startswith('sha256:') and all(c in '0123456789abcdef' for c in value[7:])


def evidence(node, p, kind):
    return {'record_id':node,'kind':kind,'record_fingerprint':digest(p),
            'start_seconds':p.get('start_seconds'),'end_seconds':p.get('end_seconds')}


def description_rows(db, asset, revision):
    """Collect current-revision descriptions, including completed runs not yet indexed."""
    rows = db.execute("""SELECT r.id,CASE WHEN length(r.payload)<=65536 THEN r.payload END
        FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.asset_id=? AND r.revision=? AND r.provider='apple_photos' AND r.level='L0'
        AND coalesce(c.active,1)=1 AND CASE WHEN json_valid(r.payload) THEN json_extract(r.payload,'$.predicate') END='sampled_video_description'
        ORDER BY r.id LIMIT ?""",(asset,revision,LIMIT+1)).fetchall()
    # A native report may be committed before text-vector indexing succeeds.
    # Keep its original record identity, and never resurrect explicitly inactive evidence.
    if db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('media_nodes','media_analysis')").fetchone()[0]==2:
        missing=db.execute("""SELECT n.id,CASE WHEN length(n.payload)<=65536 THEN n.payload END
            FROM media_nodes n JOIN media_analysis m ON m.key=n.analysis_key AND m.asset_id=n.asset_id
            LEFT JOIN context_nodes c ON c.node_id=n.id
            LEFT JOIN context_nodes rc ON rc.node_id=m.key||':0'
            WHERE n.asset_id=? AND m.revision=? AND m.state='completed' AND n.level='L0'
            AND coalesce(c.active,1)=1 AND coalesce(rc.active,1)=1
            AND NOT EXISTS(SELECT 1 FROM retrieval_records r WHERE r.id IN (n.id,m.key||':0') AND r.asset_id=n.asset_id AND r.revision=m.revision)
            AND CASE WHEN json_valid(n.payload) THEN json_extract(n.payload,'$.predicate') END='sampled_video_description'
            ORDER BY n.id LIMIT ?""",(asset,revision,LIMIT+1)).fetchall()
        rows.extend(missing)
        # Immutable observation log is another recovery source when indexing
        # and the hierarchical node projection were never completed.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='semantic_observations'").fetchone():
            rows.extend(db.execute("""SELECT o.id,CASE WHEN length(o.payload)<=65536 THEN o.payload END
                FROM semantic_observations o JOIN media_analysis m ON m.key=o.analysis_key AND m.asset_id=o.asset_id
                LEFT JOIN context_nodes c ON c.node_id=o.id
                LEFT JOIN context_nodes rc ON rc.node_id=m.key||':0'
                LEFT JOIN context_nodes nc ON nc.node_id=m.key||':L0'
                WHERE o.asset_id=? AND m.revision=? AND m.state='completed'
                AND coalesce(c.active,1)=1 AND coalesce(rc.active,1)=1 AND coalesce(nc.active,1)=1
                AND NOT EXISTS(SELECT 1 FROM retrieval_records r WHERE r.id IN (o.id,m.key||':0',m.key||':L0') AND r.asset_id=o.asset_id AND r.revision=m.revision)
                AND NOT EXISTS(SELECT 1 FROM media_nodes n WHERE n.analysis_key=m.key AND n.asset_id=o.asset_id AND n.level='L0')
                AND CASE WHEN json_valid(o.payload) THEN json_extract(o.payload,'$.predicate') END='sampled_video_description'
                ORDER BY o.id LIMIT ?""",(asset,revision,LIMIT+1)).fetchall())
    return sorted(rows,key=lambda row:row[0])[:LIMIT+1]


def reconcile_descriptions(rows, asset, revision):
    """Lossless consolidation: normalize duplicates, accept exact sentence extensions.
    Never treat repeated runs on the same frames as independent factual votes.
    Distinct claims remain review candidates; no transcript or cross-revision evidence.
    """
    import re
    import unicodedata
    groups={}
    invalid=False
    def normal(value):
        return ' '.join(unicodedata.normalize('NFC',value).split())
    def sentences(value):
        return tuple(re.split(r'(?<=[.!?])\s+',normal(value)))
    for node,raw in rows[:LIMIT]:
        p=decoded(raw);ids=p.get('evidence_ids')
        if (p.get('asset_id')!=asset or p.get('content_revision')!=revision or p.get('representation_revision')!=revision
            or p.get('predicate')!='sampled_video_description' or p.get('epistemic_state')!='inferred' or p.get('coverage')!='sampled_frames'
            or not text(p.get('value'),4096) or not text(p.get('producer'),200)
            or not isinstance(ids,list) or not 1<=len(ids)<=32 or not all(frame_hash(x) for x in ids)
            or not point(p.get('start_seconds')) or not point(p.get('end_seconds')) or p['end_seconds']<p['start_seconds']):
            invalid=True;continue
        key=normal(p['value'])
        g=groups.setdefault(key,{'value':p['value'],'refs':[],'sample_sets':set(),'frames':set(),'intervals':[],'sentences':sentences(p['value'])})
        sample=tuple(sorted(set(ids)))
        g['frames'].update(ids)
        g['intervals'].append((p['start_seconds'],p['end_seconds']))
        if sample not in g['sample_sets']:
            g['sample_sets'].add(sample)
            g['refs'].append(evidence(node,p,'sampled_description'))
    candidates=sorted(groups.values(),key=lambda g:(-len(g['sample_sets']),-len(g['sentences']),-len(g['value']),g['value']))
    caption={'state':'abstained','value':None,'evidence':[],'reason':'insufficient_caption_evidence'}
    warnings=[]
    if len(rows)>LIMIT:warnings.append('description_budget_exceeded')
    if invalid:warnings.append('invalid_description_evidence')
    if warnings:caption['reason']='description_coverage_incomplete'
    elif candidates:
        # Accept a literal existing description only if it covers every shorter
        # candidate as an exact sequence of complete sentences.
        def includes(a,b):
            return any(a[i:i+len(b)]==b for i in range(len(a)-len(b)+1))
        winners=[g for g in candidates if all(includes(g['sentences'],h['sentences']) for h in candidates)]
        if winners:
            best=winners[0]
            refs=list(best['refs'])
            for g in candidates:
                if g is not best:refs.extend(g['refs'])
            caption={'state':'proposed','value':best['value'],'evidence':refs[:4],
                     'reason':'verbatim_sampled_description' if len(candidates)==1 else 'reconciled_sampled_description'}
        else:
            # Nonoverlapping sampled windows may describe different moments,
            # not contradictions. Keep their timing explicit; do not claim
            # continuous coverage or count overlapping frame hashes twice.
            ordered=sorted(candidates,key=lambda g:min(x[0] for x in g['intervals']))
            bounds=[(min(x[0] for x in g['intervals']),max(x[1] for x in g['intervals'])) for g in ordered]
            distinct=all(bounds[i][1]<bounds[i+1][0] for i in range(len(bounds)-1))
            independent=all(not a['frames'].intersection(b['frames']) for i,a in enumerate(ordered) for b in ordered[i+1:])
            combined=' '.join(f'Sampled {start:g}–{end:g} s: {g["value"]}' for g,(start,end) in zip(ordered,bounds))
            if distinct and independent and len(ordered)<=4 and text(combined,4096):
                refs=[g['refs'][0] for g in ordered]
                caption={'state':'proposed','value':combined,'evidence':refs,'reason':'reconciled_sampled_intervals'}
            else:
                caption['reason']='competing_sampled_descriptions';warnings.append('caption_conflict_review_required')
    return caption,[{'value':g['value'],'evidence':g['refs'][:4]} for g in candidates[:4]],warnings


def sampled_context(db,asset,revision,agent=None,local_identifier=None):
    """One read-only visual display projection; native callers remain own-agent scoped."""
    rows=description_rows(db,asset,revision)
    if agent is not None:
        rows=[(node,raw) for node,raw in rows if db.execute(
            """SELECT 1 FROM native_jobs j JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
               JOIN native_assets n ON n.agent_id=j.agent_id AND n.asset_id=? AND n.local_id=?
               WHERE j.key=? AND j.agent_id=? AND json_extract(j.payload,'$.local_identifier')=n.local_id
               AND json_extract(n.payload,'$.revision')=?""",
            (asset,local_identifier,decoded(raw).get('analysis_key'),agent,revision)).fetchone()]
    caption,candidates,warnings=reconcile_descriptions(rows,asset,revision)
    keywords=[];seen=set();keys=set()
    # Only reports backing valid current sampled descriptions contribute keywords.
    for node,raw in rows[:LIMIT]:
        valid,_,_=reconcile_descriptions([(node,raw)],asset,revision)
        if valid['state']!='proposed':continue
        key=decoded(raw).get('analysis_key')
        if not isinstance(key,str) or key in keys:continue
        keys.add(key)
        report=db.execute("SELECT result FROM media_analysis WHERE key=? AND asset_id=? AND revision=? AND state='completed'",(key,asset,revision)).fetchone()
        if not report:continue
        saved=decoded(report[0])
        terms=saved.get('keywords',[])
        if not isinstance(terms,list):terms=[]
        derived=saved.get('keyword_hydration',{})
        if isinstance(derived,dict) and derived.get('policy')==HYDRATION_POLICY and derived.get('observation_fingerprint')==digest(decoded(raw)):
            extra=derived.get('keywords',[])
            if isinstance(extra,list):terms=terms+extra
        for term in terms[:40]:
            if not text(term,400):continue
            value=' '.join(term.split())
            if len(value)>100 or value.casefold() in seen:continue
            seen.add(value.casefold());keywords.append(value)
    description=caption['value']
    if caption['reason']=='competing_sampled_descriptions':
        # A richer alternate is useful for browsing, not a resolved factual claim.
        # Keep the conservative proposal/approval contract and all alternatives.
        description=max(candidates,key=lambda c:(len(c['value'].split()),len(c['value']),c['value']))['value'] if candidates else None
    return {'description':description,'keywords':keywords[:20],
            'description_state':caption['reason'],'description_candidates':candidates,
            'description_warnings':warnings}

def display_context(db,asset,revision,agent=None,local_identifier=None):
    """Keep current and historical evidence separate. Never restore stale facts
    to search, publication proposals, hydration completeness or native metadata."""
    current=sampled_context(db,asset,revision,agent,local_identifier)
    if current['description']:
        return current
    # A Photos modification date can change without proof of pixel equivalence.
    # Recover only completed evidence of the exact same authorized source identity.
    sql="""SELECT m.key,m.revision,m.result,m.updated FROM media_analysis m
        JOIN native_jobs j ON j.key=m.key JOIN media_agents g ON g.id=j.agent_id AND g.revoked=0
        JOIN native_assets n ON n.agent_id=j.agent_id AND n.asset_id=m.asset_id
        JOIN media_assets a ON a.id=n.asset_id AND a.revision=json_extract(n.payload,'$.revision')
        WHERE m.asset_id=? AND a.revision=? AND m.revision!=a.revision AND m.state='completed'
        AND n.local_id=json_extract(j.payload,'$.local_identifier')
        AND coalesce(json_extract(j.payload,'$.purpose'),'understanding')='understanding'
        AND length(m.result)<=262144"""
    args=[asset,revision]
    if agent is not None:sql+=' AND j.agent_id=? AND n.local_id=?';args.extend([agent,local_identifier])
    historical=[]
    for key,old,raw,updated in db.execute(sql+' ORDER BY m.updated DESC,m.key LIMIT 16',args):
        saved=decoded(raw)
        rows=[(key+':history:'+str(i),json.dumps(o)) for i,o in enumerate(saved.get('observations',[])[:32])
              if isinstance(o,dict) and o.get('analysis_key')==key and o.get('predicate')=='sampled_video_description']
        caption,candidates,warnings=reconcile_descriptions(rows,asset,old)
        if not caption['value'] and not candidates:continue
        value=caption['value'] or max(candidates,key=lambda x:len(x['value']))['value']
        terms=saved.get('keywords',[]);keywords=[];seen=set()
        if isinstance(terms,list):
            for term in terms[:40]:
                if not text(term,400):continue
                term=' '.join(term.split())
                if len(term)<=100 and term.casefold() not in seen:keywords.append(term);seen.add(term.casefold())
        historical.append({'revision':old,'description':value,'keywords':keywords[:20],
                           'analysis_key':key,'observed_at':updated,'review_required':True})
    if historical:
        best=max(historical,key=lambda x:(len(x['description'].split()),len(x['keywords']),x['observed_at']))
        current['historical_context']=best
    return current

HYDRATION_POLICY='semantic-hydration-v1'

def understanding_gaps(context):
    """Conservative richness heuristic, not a semantic accuracy score."""
    import re
    description=context.get('description') or ''
    words=len(re.findall(r'\b\w+\b',description))
    count=len(context.get('keywords',[]))
    state=context.get('description_state')
    gaps=[]
    if state=='competing_sampled_descriptions':gaps.append('description_conflict')
    elif not description:gaps.append('description_missing')
    elif words<35:gaps.append('description_short')
    if count<8:gaps.append('keywords_missing' if not count else 'keywords_sparse')
    return {'gaps':gaps,'description_words':words,'keyword_count':count,'policy':HYDRATION_POLICY,
            'review_required':bool(gaps),'accuracy_verified':False}

def hydration_status(db,asset,revision,context=None):
    """Inspect available evidence, never manufacture unavailable or privileged facts."""
    context=context if context is not None else sampled_context(db,asset,revision)
    result=understanding_gaps(context)
    def has(sql,args=(asset,revision)):
        return bool(db.execute(sql,args).fetchone())
    fields={
        'source_metadata':'available' if has('SELECT 1 FROM media_assets WHERE id=? AND revision=?') else 'missing',
        'visual_vectors':'available' if has("SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.asset_id=? AND r.revision=? AND r.level='L3' AND r.id LIKE '%:visual:%' AND r.vector IS NOT NULL AND coalesce(c.active,1)=1") else 'missing',
        'text_vectors':'available' if has("SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.asset_id=? AND r.revision=? AND r.level='L0' AND r.vector IS NOT NULL AND json_extract(r.payload,'$.predicate')='sampled_video_description' AND coalesce(c.active,1)=1") else 'missing',
        'vector_sync':'pending' if has('SELECT 1 FROM retrieval_records WHERE asset_id=? AND revision=? AND vector IS NOT NULL AND synced=0') else 'no_pending_vectors',
        'visual_concepts':'available' if has("SELECT 1 FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id WHERE r.asset_id=? AND r.revision=? AND r.id LIKE 'concepts:%' AND coalesce(c.active,1)=1 AND json_array_length(r.payload,'$.candidates')>0") else 'missing_or_abstained',
        'description':'available' if not any(g.startswith('description_') for g in result['gaps']) else 'needs_review_or_enrichment',
        'keywords':'available' if result['keyword_count']>=8 else 'missing_or_sparse',
        'interval_descriptions':'sampled' if has("SELECT 1 FROM retrieval_records WHERE asset_id=? AND revision=? AND level='L1' AND vector IS NOT NULL AND json_extract(payload,'$.predicate')='sampled_interval_description'") else 'missing',
        'sampled_change_descriptions':'sampled' if has("SELECT 1 FROM retrieval_records WHERE asset_id=? AND revision=? AND level='L2' AND vector IS NOT NULL AND json_extract(payload,'$.predicate')='sampled_visual_change'") else 'missing_or_unobserved',
        'frame_descriptions':'sampled' if has("SELECT 1 FROM semantic_observations WHERE asset_id=? AND json_extract(payload,'$.content_revision')=? AND json_extract(payload,'$.predicate')='visible_frame_description'") else 'missing',
        'technical_quality':'sampled' if has('SELECT 1 FROM quality_reports WHERE asset_id=? AND revision=?') else 'missing',
        'native_caption':'separate_observation_required',
        'native_keywords':'separate_observation_required',
        'operator_context':'available' if has('SELECT 1 FROM context_current WHERE asset_id=? AND revision=?') else 'operator_input_missing',
        'audio_transcript':'separate_authorization_required',
        'continuous_temporal_coverage':'not_verified',
        'rights_and_release':'operator_review_required'
    }
    if has("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcripts'",()):
        if has("SELECT 1 FROM transcripts WHERE asset_id=? AND revision=? AND state='completed'"):fields['audio_transcript']='available'
    result['fields']=fields
    result['field_gaps']=[key for key,state in fields.items() if state not in ('available','sampled','no_pending_vectors')]
    return result


def propose(db, asset, revision, vocabulary_version, project):
    native = project(db,asset,revision)
    if native['state']!='registered_observation': raise ValueError('No current authorized Photos reference')
    # Never deserialize vector bytes or historical/inactive context. Fetch one extra to detect truncation.
    descriptions = description_rows(db,asset,revision)
    concepts = db.execute("""SELECT r.id,CASE WHEN length(r.payload)<=65536 THEN r.payload END,
        v.id,CASE WHEN length(v.payload)<=65536 THEN v.payload END
        FROM retrieval_records r JOIN retrieval_records v ON r.id='concepts:'||v.id
        AND v.asset_id=r.asset_id AND v.revision=r.revision AND v.provider=r.provider
        WHERE r.asset_id=? AND r.revision=? AND r.provider='apple_photos' AND v.vector IS NOT NULL
        AND CASE WHEN json_valid(r.payload) THEN json_extract(r.payload,'$.vocabulary_version') END=?
        ORDER BY r.id LIMIT ?""",(asset,revision,vocabulary_version,LIMIT+1)).fetchall()
    contexts = db.execute("""SELECT c.kind,c.node_id,CASE WHEN length(a.payload)<=65536 THEN a.payload END
        FROM context_current c JOIN context_nodes n ON n.node_id=c.node_id AND n.active=1
        JOIN asset_contexts a ON a.id=substr(c.node_id,1,64) AND a.asset_id=c.asset_id AND a.revision=c.revision
        WHERE c.asset_id=? AND c.revision=? AND c.kind IN ('activity','context') ORDER BY c.kind LIMIT 3""",(asset,revision)).fetchall()
    attested, support = {}, {}
    caption,candidates,warnings = reconcile_descriptions(descriptions,asset,revision)
    for kind,node,raw in contexts:
        p=decoded(raw)
        try:
            index=int(node.split(':',1)[1]);fact=p['facts'][index];obs=p['observations'][index]
            if (index<0 or p['asset_id']!=asset or p['revision']!=revision or fact['kind']!=kind or not text(fact['value'],4096)
                or obs['asset_id']!=asset or obs['content_revision']!=revision or obs['predicate']!='operator_context.'+kind
                or obs['epistemic_state']!='operator_confirmed' or obs['coverage']!='operator_attestation'
                or not point(obs.get('start_seconds')) or not point(obs.get('end_seconds')) or obs['end_seconds']<obs['start_seconds']
                or obs['producer']!='operator_attestation_v1' or obs['value']!=kind+': '+fact['value']
                or obs['evidence_ids']!=['attestation:'+node[:64]]): raise ValueError()
            attested.setdefault(fact['value'],[]).append(evidence(node,obs,'operator_'+kind))
        except (ValueError,TypeError,KeyError,IndexError,AttributeError): warnings.append('invalid_operator_context')
    if len(concepts)>LIMIT: warnings.append('concept_budget_exceeded')
    else:
        for node, raw, source, source_raw in concepts:
            p=decoded(raw);v=decoded(source_raw);ids=v.get('evidence_ids');stamp=v.get('start_seconds')
            if (p.get('asset_id')!=asset or p.get('revision')!=revision or p.get('node_id')!=source or p.get('evidence_ids')!=[source]
                or p.get('epistemic_state')!='inferred' or p.get('coverage')!='visual_embedding_classification'
                or p.get('classification_state')!='candidates_available' or v.get('coverage')!='sampled_frames'
                or v.get('epistemic_state')!='observed' or not isinstance(v.get('producer'),dict) or v['producer'].get('modality')!='shared_text_visual'
                or p.get('space')!=v['producer'] or not point(stamp) or stamp!=v.get('end_seconds')
                or stamp!=p.get('start_seconds') or stamp!=p.get('end_seconds') or not isinstance(ids,list) or len(ids)!=1 or not frame_hash(ids[0])
                or not isinstance(p.get('candidates'),list) or len(p['candidates'])>5): continue
            for c in p['candidates']:
                label=c.get('label') if isinstance(c,dict) else None
                if isinstance(label,str) and label in LABELS:
                    support.setdefault(label,[]).append((round(stamp,6),ids[0],evidence(node,p,'visual_concept'),evidence(source,v,'visual_sample')))
    if caption['state']=='proposed':
        if any(v!=caption['value'] for v in attested):warnings.append('operator_context_not_reconciled_with_description')
    elif caption['reason']=='insufficient_caption_evidence':
        if len(attested)==1 and 'invalid_operator_context' not in warnings:
            value,refs=next(iter(attested.items()));caption={'state':'proposed','value':value,'evidence':refs,'reason':'verbatim_operator_context'}
        elif len(attested)>1:
            caption['reason']='competing_operator_context';warnings.append('caption_conflict_review_required')
    keywords=[]
    for label,items in sorted(support.items()):
        pair=next(((a,b) for i,a in enumerate(items) for b in items[i+1:] if a[0]!=b[0] and a[1]!=b[1]),None)
        if pair:
            keywords.append({'value':label.replace('_',' '),'basis':'repeated_inferred_visual_concept','evidence':[e for item in pair for e in item[2:]]})
    # An exact allowlisted activity may be a keyword without inferring extra terms.
    for value,refs in sorted(attested.items()):
        label=value.strip().lower().replace(' ','_')
        activity=[r for r in refs if r['kind']=='operator_activity']
        if label in LABELS and activity:
            existing=next((k for k in keywords if k['value']==label.replace('_',' ')),None)
            if existing:
                existing['evidence']+=activity;existing['basis']='operator_activity_and_repeated_visual_concept'
            else: keywords.append({'value':label.replace('_',' '),'basis':'operator_confirmed_activity','evidence':activity})
    keywords.sort(key=lambda k:(not k['basis'].startswith('operator_'),k['value']))
    context=[{'value':value,'evidence':refs} for value,refs in sorted(attested.items())]
    content={'schema_version':1,'policy':POLICY,'asset_id':asset,'source_revision':revision,'vocabulary_version':vocabulary_version,
             'caption':caption,'caption_candidates':candidates,'keywords':{'state':'proposed' if keywords else 'abstained','items':keywords[:12], 'reason':'attributed_existing_evidence' if keywords else 'insufficient_keyword_evidence'},
             'operator_context':context,'warnings':sorted(set(warnings)), 'review_required':True,
             'authority':'companion_semantic_proposal','native_comparison':'not_performed',
             'media_accessed':False,'inference_invoked':False,'writeback_allowed':False,'render_authorized':False,'media_written':False,'publishing_allowed':False}
    # All eligible inputs, even unused/conflicting ones, contribute to identity without exposing their raw payloads.
    content['evidence_snapshot_id']=digest({'descriptions':[list(r) for r in descriptions],'concepts':[list(r) for r in concepts],'contexts':[list(r) for r in contexts]})
    return {'proposal_id':digest(content),**content}


def install(app,runtime,require_auth,project,vocabulary_version):
    @app.get('/api/media/assets/{asset_id}/metadata-proposal')
    def metadata_proposal(req:Request,asset_id:str,revision:str):
        require_auth(req)
        if not 1<=len(revision)<=200: raise HTTPException(422,'Invalid source revision')
        try:
            with runtime.db() as db:
                db.execute('BEGIN')
                result=propose(db,asset_id,revision,vocabulary_version,project)
            return JSONResponse(result,headers={'Cache-Control':'private, no-store'})
        except LookupError: raise HTTPException(404,'Photos asset unavailable',headers={'Cache-Control':'private, no-store'})
        except ValueError: raise HTTPException(409,'Metadata proposal unavailable; refresh current asset',headers={'Cache-Control':'private, no-store'})
