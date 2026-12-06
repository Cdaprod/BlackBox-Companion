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


def propose(db, asset, revision, vocabulary_version, project):
    native = project(db,asset,revision)
    if native['state']!='registered_observation': raise ValueError('No current authorized Photos reference')
    # Never deserialize vector bytes or historical/inactive context. Fetch one extra to detect truncation.
    descriptions = db.execute("""SELECT r.id,CASE WHEN length(r.payload)<=65536 THEN r.payload END
        FROM retrieval_records r LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.asset_id=? AND r.revision=? AND r.provider='apple_photos' AND r.level='L0'
        AND coalesce(c.active,1)=1 AND CASE WHEN json_valid(r.payload) THEN json_extract(r.payload,'$.predicate') END='sampled_video_description'
        ORDER BY r.id LIMIT ?""",(asset,revision,LIMIT+1)).fetchall()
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
    desc, attested, support = {}, {}, {}
    warnings = []
    if len(descriptions)>LIMIT: warnings.append('description_budget_exceeded')
    else:
        for node, raw in descriptions:
            p=decoded(raw); ids=p.get('evidence_ids')
            if (p.get('asset_id')!=asset or p.get('content_revision')!=revision or p.get('representation_revision')!=revision
                or p.get('epistemic_state')!='inferred' or p.get('coverage')!='sampled_frames'
                or not text(p.get('value'),4096) or not text(p.get('producer'),200)
                or not isinstance(ids,list) or not 1<=len(ids)<=32 or not all(frame_hash(x) for x in ids)
                or not point(p.get('start_seconds')) or not point(p.get('end_seconds')) or p['end_seconds']<p['start_seconds']):
                warnings.append('invalid_description_evidence');continue
            desc.setdefault(p['value'],[]).append(evidence(node,p,'sampled_description'))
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
    caption={'state':'abstained','value':None,'evidence':[],'reason':'insufficient_caption_evidence'}
    if 'description_budget_exceeded' in warnings or 'invalid_description_evidence' in warnings:
        caption['reason']='description_coverage_incomplete'
    elif len(desc)>1:
        caption['reason']='competing_sampled_descriptions';warnings.append('caption_conflict_review_required')
    elif len(desc)==1:
        value,refs=next(iter(desc.items()));caption={'state':'proposed','value':value,'evidence':refs[:4],'reason':'verbatim_sampled_description'}
        if any(v!=value for v in attested): warnings.append('operator_context_not_reconciled_with_description')
    elif len(attested)==1 and 'invalid_operator_context' not in warnings:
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
             'caption':caption,'caption_candidates':[{'value':v,'evidence':refs[:4]} for v,refs in sorted(desc.items())[:4]],'keywords':{'state':'proposed' if keywords else 'abstained','items':keywords[:12], 'reason':'attributed_existing_evidence' if keywords else 'insufficient_keyword_evidence'},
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
