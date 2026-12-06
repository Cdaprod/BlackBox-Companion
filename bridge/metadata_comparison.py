"""Read-only comparison of current semantic proposals and scoped native evidence."""
import json
import math
import unicodedata
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

try:
    from .metadata_proposals import propose, digest
    from .metadata_observations import valid_value
except ImportError:
    from metadata_proposals import propose, digest
    from metadata_observations import valid_value


def keyword_key(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def compare(proposal, observation, now):
    """No authority or persistence; preserve original spelling/order/duplicates."""
    valid = observation is not None and math.isfinite(observation['observed_at']) and 0 <= now-observation['observed_at'] < 300
    o = observation if valid else None
    fields = o['fields'] if o else {}
    def field(name):
        item = fields.get(name, {'state':'not_collected','value':None})
        state, value = item['state'], item['value']
        if state == 'observed' and valid_value(name,value): return item
        if state in ('empty','unsupported','denied','unavailable','not_collected') and value is None: return item
        return {'state':'unavailable','value':None}
    native_caption, native_keywords = field('caption'), field('keywords')
    caption = proposal['caption']
    caption_action = ('preserve_existing' if native_caption['state']=='observed' else
                      'review_addition' if native_caption['state']=='empty' and caption['state']=='proposed' and valid_value('caption',caption['value']) else
                      'abstained' if caption['state']=='abstained' and native_caption['state']=='empty' else 'blocked')
    baseline = native_keywords['value'] if native_keywords['state']=='observed' else [] if native_keywords['state']=='empty' else None
    additions, duplicates = [], []
    if baseline is not None:
        seen = {keyword_key(v) for v in baseline}
        for candidate in proposal['keywords']['items']:
            value = candidate['value']
            if not valid_value('keywords',[value]): continue
            key = keyword_key(value)
            if not key or key in seen: duplicates.append(candidate); continue
            seen.add(key); additions.append(candidate)
    comparison = {'schema_version':1,'policy':'metadata-comparison-v1','asset_id':proposal['asset_id'],
                  'source_revision':proposal['source_revision'],'proposal_id':proposal['proposal_id'],
                  'evidence_snapshot_id':proposal['evidence_snapshot_id'],
                  'native_observation_id':o['observation_id'] if o else None,
                  'native_metadata_fingerprint':o['metadata_fingerprint'] if o else None,
                  'native_observed_at':o['observed_at'] if o else None,
                  'native_expires_at':o['observed_at']+300 if o else None,
                  'caption':{'native':native_caption,'proposal':caption,'action':caption_action},
                  'keywords':{'native':native_keywords,'proposals':proposal['keywords'],'additions':additions,
                              'duplicates':duplicates,'remaining_capacity':64-len(baseline) if baseline is not None else 0},
                  'caption_candidates':proposal['caption_candidates'],'operator_context':proposal['operator_context'],
                  'warnings':proposal['warnings'],'review_required':True,'authority':'companion_local_comparison',
                  'writeback_allowed':False,'render_authorized':False,'publishing_allowed':False,
                  'media_accessed':False,'inference_invoked':False,'media_written':False,'live_provider_verified':False}
    return {'comparison_id':digest(comparison),**comparison,'checked_at':now}


def latest_evidence(db, service, asset, revision, now):
    # No status reconciliation write; terminal/expired/current-reference checks
    # are evaluated inside the same read snapshot as the semantic proposal.
    row = db.execute("""SELECT * FROM native_metadata_observations WHERE asset_id=? AND revision=?
        ORDER BY created DESC,rowid DESC LIMIT 1""",(asset,revision)).fetchone()
    if not row or row['state']!='completed' or row['observed'] is None or not 0<=now-row['observed']<300:
        return None
    if now<row['created'] or not service._reference(db,asset,revision,row['agent'],row['local_id']):
        return None
    try:
        o=json.loads(row['result'])
        if (o['observed_at']!=row['observed'] or o['schema_version']!=1
            or o['basis']!='assigned_agent_reported_photokit_read'
            or set(o['fields'])!=set(json.loads(row['scope']))
            or o['metadata_fingerprint']!=digest({'schema_version':1,'fields':o['fields']})
            or o['observation_id']!=digest({'request_id':row['id'],'fingerprint':o['metadata_fingerprint']})):
            return None
        return o
    except (ValueError,TypeError,KeyError,AttributeError):
        return None


def install(app,native,require_auth,project,vocabulary_version):
    @app.get('/api/media/assets/{asset_id}/metadata-comparison')
    def metadata_comparison(req:Request,asset_id:str,revision:str):
        require_auth(req)
        if not 1<=len(revision)<=200: raise HTTPException(422,'Invalid source revision')
        try:
            with native.r.db() as db:
                db.execute('BEGIN')
                proposal=propose(db,asset_id,revision,vocabulary_version,project)
                now=native.metadata_observations.clock()
                result=compare(proposal,latest_evidence(db,native.metadata_observations,asset_id,revision,now),now)
            return JSONResponse(result,headers={'Cache-Control':'private, no-store'})
        except LookupError: raise HTTPException(404,'Photos asset unavailable',headers={'Cache-Control':'private, no-store'})
        except ValueError: raise HTTPException(409,'Comparison unavailable; refresh current asset',headers={'Cache-Control':'private, no-store'})
