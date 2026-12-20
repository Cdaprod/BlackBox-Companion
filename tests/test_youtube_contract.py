"""Pure contract checks for the uncommissioned private YouTube adapter."""
import pytest
from bridge.youtube_transfer import YouTubeDestination, channel_identity, session_url

CHANNEL='UC'+'a'*22


def test_channel_and_session_identity():
    assert channel_identity([{'id':CHANNEL}])==CHANNEL
    for items in ([],[{'id':CHANNEL},{'id':'UC'+'b'*22}],[{'id':'invalid'}]):
        with pytest.raises(PermissionError):channel_identity(items)
    assert session_url('https://www.googleapis.com/upload/youtube/v3/videos?upload_id=fixture')
    for url in ('http://www.googleapis.com/upload/youtube/v3/videos?upload_id=x',
                'https://other.invalid/upload/youtube/v3/videos?upload_id=x',
                'https://www.googleapis.com:443/upload/youtube/v3/videos?upload_id=x'):
        with pytest.raises(ValueError):session_url(url)


def test_exact_review_and_private_receipt_required():
    binding={'job_id':'c'*32,'revision':'a'*64,'plan_id':'b'*64,'sha256':'d'*64,'bytes':100}
    review={k:binding[k] for k in ('job_id','revision','plan_id')}
    review.update(profile='cdaprod_youtube_long_form',artifact={'sha256':binding['sha256'],'bytes':100},
        source_lineage=[{'asset_id':'fixture','revision':'r1','sha256':'e'*64}],
        rights_review={'state':'owner_attested','scope':'commercial','attestation_id':'f'*64},
        checks={'aspect_preference_met':True})
    adapter=YouTubeDestination(None,None,None,CHANNEL,review['profile'],
        {'title':'Fixture','description':'Local contract test'},review,lambda _:False)
    adapter.validate_binding(binding)
    with pytest.raises(PermissionError):adapter.validate_binding({**binding,'sha256':'0'*64})
    receipt={'provider':'youtube','channel_id':CHANNEL,'visibility':'private',
        'local_sha256':binding['sha256'],'verification':{'bytes':100},'processing':'succeeded',
        'video_id':'v'*11,'provider_hash_verified':False}
    adapter.validate_receipt(binding,receipt)
    for changes in ({'visibility':'unlisted'},{'channel_id':'UC'+'b'*22},
                    {'local_sha256':'0'*64},{'provider_hash_verified':True}):
        with pytest.raises(ValueError):adapter.validate_receipt(binding,{**receipt,**changes})
