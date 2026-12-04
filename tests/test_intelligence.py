"""Evidence identity, epistemic boundaries and unresolved-policy regression checks."""
import pytest
from pydantic import ValidationError
from bridge.inventory import Inventory
from bridge.media_intelligence import analysis_identity, Observation, ObservationStore
from bridge.blackbox_destination import get_policy,get_categories,validate_technical,get_template


def identity(**overrides):
    args=dict(asset_id='asset',content_revision='rev',representation='fast',representation_revision='preview1',model_digest='digest',analysis_version='v1',sampling={'frames':3,'edge':768})
    args.update(overrides)
    return analysis_identity(**args)


def observation(**overrides):
    args=dict(asset_id='asset',content_revision='rev',analysis_key=identity(),representation='fast',representation_revision='preview1',level='L2',start_seconds=0,end_seconds=5,predicate='activity',value='A visible person opens a door',epistemic_state='inferred',evidence_ids=['sha256:evidence'],coverage='sampled_frames',producer='local-test-model')
    args.update(overrides)
    return Observation(**args)


def test_analysis_reuse_requires_same_representation_and_config():
    assert identity(sampling={'edge':768,'frames':3})==identity()
    assert len({identity(),identity(representation_revision='preview2'),identity(content_revision='rev2'),identity(model_digest='new'),identity(analysis_version='v2'),identity(sampling={'frames':4})})==6
    with pytest.raises(ValueError):identity(sampling={'value':float('nan')})


def test_observation_cannot_promote_model_guess_to_operator_confirmation(tmp_path):
    store=ObservationStore(Inventory(tmp_path/'observations.sqlite3'))
    first=store.append(observation())
    assert store.append(observation())['id']==first['id']
    assert len(store.list('asset',start=1,end=3))==1
    assert store.list('asset',analysis_key='unrelated')==[]
    with pytest.raises(ValidationError):observation(start_seconds=10,end_seconds=2)
    with pytest.raises(ValidationError):observation(confidence=.9)
    with pytest.raises(ValueError):store.append(observation(epistemic_state='operator_confirmed',coverage='operator_attestation'))
    assert store.append(observation(epistemic_state='operator_confirmed',coverage='operator_attestation'),operator_attestation=True)['epistemic_state']=='operator_confirmed'


def test_preview_facts_cannot_pass_original_quality_policy():
    facts={'progressive':True,'resolution':[3840,2160]}
    assert all(r['state']=='unknown' for r in validate_technical(facts,'fast')['results'])
    original=validate_technical(facts,'original')
    assert original['results'][0]['state']=='passed' and not original['submission_ready']
    assert validate_technical({'progressive':False},'original')['state']=='failed'
    assert validate_technical({'resolution':[2160,3840]},'original')['results'][1]['state']=='passed'
    assert validate_technical({'resolution':[1280,720]},'original')['results'][1]['state']=='review_required'


def test_historical_template_never_claims_current_category_ids():
    assert get_categories()['state']=='requires_verification'
    historical=get_categories('blackbox-template-2024-05-10')
    assert len(historical['values'])==20 and all(c['portal_id'] is None for c in historical['values'])
    template=get_template()
    assert len(template['headers'])==15 and template['headers'][-1]=='File Name'
    assert template['source']['sha256']=='7c7fc0af121c024de028c6043ec029f984ca27ee182bb74899e3091aa47fce01'
    assert template['current_portal_compatibility']=='requires_verification' and not get_policy()['publishing_enabled']


def test_silent_audio_and_filename_length_require_actual_remediation():
    results=validate_technical({'audio_stream_count':1,'filename':'a'*51+'.mov'},'original')['results']
    states={r['rule_id']:r['state'] for r in results}
    assert states['no_audio_stream']=='failed' and states['filename_length']=='failed'
    silent={r['rule_id']:r['state'] for r in validate_technical({'audio_stream_count':0,'filename':'valid.mov'},'original')['results']}
    assert silent['no_audio_stream']=='passed' and silent['filename_length']=='passed'
    assert not validate_technical({'audio_stream_count':0,'filename':'valid.mov'},'original')['submission_ready']
