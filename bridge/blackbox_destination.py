"""Versioned BlackBox evidence and deterministic provisional preflight.

Unknown contributor requirements remain explicit. No signing, uploading, clearance
or publication is performed by this module.
"""
from copy import deepcopy
from pathlib import Path
import json

POLICY={
 'id':'blackbox','schema_version':1,'version':'public-faq-baseline-v1','verification':'partial',
 'sources':[{'id': 'public_faq', 'url': 'https://www.blackbox.global/faq', 'observed_at': '2026-12-04T17:47:49.388468+00:00', 'sha256': 'a8284d5837992e3d0950052611aff0072420a926c7739f1240ae13349ec19ce4', 'verification': 'verified_public', 'scope': 'public_document', 'source_bytes': 87859}, {'id': 'public_terms', 'url': 'https://www.blackbox.global/terms-of-service', 'observed_at': '2026-12-04T17:47:49.675553+00:00', 'sha256': '53b29e6744a18e0fd9aa874fefd720d462452ed2f01c6e262273bc04741621f7', 'verification': 'retrieved_not_interpreted', 'scope': 'public_document', 'source_bytes': 137871}],
 'rules':[
  {'id':'progressive','state':'verified_public','source_id':'public_faq','input':'progressive','required_value':True,'representation_required':'original'},
  {'id':'published_resolution_list','state':'verified_public','source_id':'public_faq','input':'resolution',
   'listed_values':[[4096,2160],[4096,2304],[3840,2160],[1920,1080],[1280,720]],'exhaustive':False,'representation_required':'original'}],
 'unresolved':['success_guide','member_faq','contributor_terms','codecs','containers','frame_rates','duration','file_size','audio',
               'continuous_shot','overlays','similarity_rules','metadata_limits','keyword_limits','categories','csv_template',
               'editorial_requirements','release_templates','signature_methods','minor_guardian_witness_requirements',
               'supporting_documents','named_batches','collaborator_allocations','account_limits','rejection_reasons'],
 'categories':{'state':'requires_verification','values':[]},
 'publishing_enabled':False,
}

# Observed in the current guide publication reached through the authenticated
# workspace link; only structured facts/requirements are retained here.
GUIDE='https://blackboxglobal.notion.site/BLACKBOX-SUCCESS-GUIDE-0e2261b9974a4cc68c8ed3fc2dd7ad68'
POLICY['version']='guide-observations-v2'
POLICY['sources'].append({'id':'success_guide','url':GUIDE,'verification':'verified_published_sections',
    'observed_at':'2026-12-04T17:55:39.026713+00:00','sections':['1.4','1.5','2','5','6','7'],
    'verification_method':'Read rendered published guide reached from authenticated workspace link; not a complete document archive'})
POLICY['rules'] += [
 {'id':'no_audio_stream','state':'verified_guide','source_id':'success_guide','section':'2','input':'audio_stream_count','required_value':0,'representation_required':'original'},
 {'id':'continuous_shot','state':'verified_guide','source_id':'success_guide','section':'1.4','input':'continuous_shot','required_value':True,'representation_required':'original'},
 {'id':'no_black_bars','state':'verified_guide','source_id':'success_guide','section':'1.5','input':'black_bars_present','required_value':False,'representation_required':'original'},
 {'id':'filename_length','state':'verified_guide','source_id':'success_guide','section':'2','input':'filename','max_characters':50},
]
POLICY['guide_facts']={
 'codec_containers':[{'codecs':['h264','hevc'],'containers':['mp4','mov']},{'codec':'prores','profile':'422 standard','container':'mov'}],
 'excluded_prores_profiles':['444','4444','422 LT','422 HQ'],
 'frame_rate_labels':['23.98p','24p','25p','29.97p','30p','50p','59.94p','60p'],
 'horizontal_resolutions':[[4096,2160],[4096,2304],[3840,2160],[1920,1080]],
 'vertical_resolutions':[[2160,4096],[2304,4096],[2160,3840],[1080,1920]],
 'duration_guidance_seconds':[1,59], 'preferred_duration_guidance_seconds':15,
 'file_size_guide_values':{'4k':'3.9 GB','hd':'3 GB','byte_basis':'unverified'},
 'metadata_language':'English','maximum_keywords':49,
 'batch_inheritance_fields':['description','keywords','category','model_releases','property_releases'],
 'csv_templates':['footage_with_batch_column','curator_without_batch_column'],
 'csv_header_preservation_required':True,'filename_exact_match_required':True,
 'release_template_date_stated':'2025-10-02','release_upload_format':'jpg',
 'signature_guidance':{'manual':'blue ink','general_digital_signatures':'not accepted','mobile_app_exception_example':'EasyRelease','template_verification':'pending'},
 'witness_distinct_from':['photographer','model_or_parent','property_signer'],
 'editorial_required_capture_context':['caption','city','state','country','capture_date'],
 'editorial_automatic_fallback':False,
}
POLICY['conflicts']=[
 {'field':'resolution_720p','reason':'Public FAQ includes 1280x720; current guide resolution table omits it but elsewhere refers to native 720p. Review required.'},
 {'field':'cropped_version_count','reason':'Guide sections give differing maximum counts; do not automate a fixed allowance.'},
 {'field':'bitrate','reason':'Guide includes context-dependent nominal/export examples; inspect source bitrate before enforcing a minimum.'},
]


POLICY['rules'][1].update(source_id='success_guide',state='verified_guide',listed_values=POLICY['guide_facts']['horizontal_resolutions']+POLICY['guide_facts']['vertical_resolutions'])

POLICY['unresolved']=[name for name in POLICY['unresolved'] if name not in ('audio','continuous_shot')]


def get_policy():
    policy=deepcopy(POLICY)
    policy['historical_templates']=[get_template()]
    return policy


def get_template():
    return json.loads((Path(__file__).parent/'policies/blackbox-template-2024-05-10.json').read_text())


def get_categories(version='current'):
    if version=='current':return deepcopy(POLICY['categories'])
    if version!='blackbox-template-2024-05-10':raise ValueError('Unknown taxonomy version')
    template=get_template()
    return {'version':version,'state':template['verification'],'values':template['categories'],
            'current_portal_compatibility':template['current_portal_compatibility']}


def validate_technical(facts,representation='unknown'):
    results=[]
    for rule in POLICY['rules']:
        value=facts.get(rule['input'])
        state='unknown';reason='Original-quality verified input is required'
        if representation=='original' and value is not None:
            if 'required_value' in rule:
                if type(value) is type(rule['required_value']):
                    state='passed' if value==rule['required_value'] else 'failed';reason='Compared supplied fact with sourced destination requirement'
                else:reason='Fact type does not match the sourced rule'
            elif rule['id']=='published_resolution_list':
                listed=POLICY['guide_facts']['horizontal_resolutions']+POLICY['guide_facts']['vertical_resolutions']
                state='passed' if value in listed else 'review_required'
                reason='Resolution is listed in the current guide' if state=='passed' else 'Resolution needs review; account for guide/FAQ inconsistencies before enforcing rejection'
        results.append({'rule_id':rule['id'],'state':state,'reason':reason,'source_id':rule['source_id']})
    filename=facts.get('filename')
    if isinstance(filename,str):
        for result in results:
            if result['rule_id']=='filename_length':result.update(state='passed' if len(filename)<=50 else 'failed',reason='Compared filename including extension with sourced maximum')
    results.extend({'rule_id':name,'state':'unknown','reason':'Current authoritative contributor requirement has not been verified'} for name in POLICY['unresolved'])
    return {'destination':'blackbox','policy_version':POLICY['version'],'results':results,
            'submission_ready':False,'state':'failed' if any(x['state']=='failed' for x in results) else 'unknown',
            'scope':'provisional technical preflight; rights and operator publication approval are separate'}
