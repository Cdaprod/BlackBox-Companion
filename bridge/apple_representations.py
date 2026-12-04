"""Experimental representation resolver; never logs URLs or downloads to disk.

PyiCloud session/authentication is injected by a future provider lifecycle, not created
here. Merely importing this module does not access an Apple account.
"""
import os
from urllib.parse import urlsplit


def choose_representation(representations, operation):
    """Choose only verified capabilities. Original is mandatory for publication."""
    preferences = {
        'browse': ['thumbnail', 'fast', 'medium', 'original'],
        'preview': ['fast', 'medium', 'original'],
        'analyze': ['medium', 'fast', 'original'],
        'publish': ['original'],
    }
    required = {'browse':'metadata', 'preview':'play', 'analyze':'sample_frames', 'publish':'stream_original'}
    if operation not in preferences: raise ValueError('Unsupported operation')
    by_kind={r['kind']:r for r in representations}
    for kind in preferences[operation]:
        representation=by_kind.get(kind)
        if representation and representation.get('status')=='verified' and required[operation] in representation.get('capabilities',[]):
            return representation
    raise ValueError('No verified representation supports this operation')


class ExperimentalICloudResolver:
    def __init__(self, session):
        if os.getenv('EXPERIMENTAL_ICLOUD_WEB') != 'true':
            raise ValueError('Experimental iCloud web provider is disabled')
        self.session=session

    def resolve_preview(self, photo_asset, quality='fast'):
        if quality not in ('fast','medium'): raise ValueError('Preview must use an explicit reduced representation')
        # Missing reduced versions never fall back to the original.
        version=photo_asset.versions.get('thumb' if quality=='fast' else 'medium')
        if not version or not version.get('url'): raise ValueError('Reduced video representation unavailable')
        url=version['url'];parsed=urlsplit(url)
        host=(parsed.hostname or '').lower()
        if parsed.scheme!='https' or parsed.username or parsed.password or not (host.endswith('.icloud.com') or host.endswith('.icloud-content.com')):
            raise ValueError('Unrecognized Apple media endpoint')
        # Ask for a single byte and close without consuming an ignored Range response.
        with self.session.get(url,headers={'Range':'bytes=0-0','Accept-Encoding':'identity'},stream=True,allow_redirects=False,timeout=20) as response:
            content_range=response.headers.get('Content-Range','')
            if response.status_code!=206 or not content_range.startswith('bytes 0-0/'):
                raise ValueError('Reduced representation does not verify Range access')
            sample=next(response.iter_content(chunk_size=1),b'')
            if len(sample)!=1: raise ValueError('Range response was empty')
            total=int(content_range.split('/')[-1])
        return {'provider':'icloud_web_experimental','asset_id':photo_asset.id,'kind':quality,
                'status':'range_verified','url':url,'width':version.get('width'),'height':version.get('height'),
                'size_bytes':total,'range_probe_bytes':1,
                'playback_verified':False,'ffmpeg_verified':False,'expires_at':None,
                'credential_scope':'provider-private; never persist or return this URL over MCP'}
