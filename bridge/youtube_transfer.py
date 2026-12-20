"""Uncommissioned YouTube protocol adapter for the existing delivery lifecycle.

Requires an explicitly supplied durable, protected secret vault (put/get/delete),
OAuth client configuration and policy callback. No default vault or live routes
are installed. Provider receipts bind the locally verified SHA-256 to a video
ID; YouTube does not return a cryptographic file hash.
"""
import base64
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UPLOAD_SCOPE = 'https://www.googleapis.com/auth/youtube.upload'
READ_SCOPE = 'https://www.googleapis.com/auth/youtube.readonly'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
REVOKE_URL = 'https://oauth2.googleapis.com/revoke'
API = 'https://www.googleapis.com/youtube/v3/'
INIT = 'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status&notifySubscribers=false'
CHUNK = 256 * 1024
CHANNEL = re.compile(r'UC[A-Za-z0-9_-]{22}')
VIDEO = re.compile(r'[A-Za-z0-9_-]{11}')


def channel_identity(items):
    ids = [item.get('id') for item in items if isinstance(item, dict)]
    if len(ids) != 1 or not isinstance(ids[0], str) or not CHANNEL.fullmatch(ids[0]):
        raise PermissionError('Exactly one verified YouTube channel is required')
    return ids[0]


def session_url(value):
    p = urllib.parse.urlsplit(value)
    if (p.scheme != 'https' or p.netloc not in ('www.googleapis.com', 'youtube.googleapis.com')
            or p.path != '/upload/youtube/v3/videos' or not p.query or p.fragment):
        raise ValueError('Unexpected YouTube upload endpoint')
    return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GoogleHTTP:
    """No redirects, bounded response, fixed Google endpoints, no secret logging."""
    def __init__(self):
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, method, url, headers=None, body=None, *, bearer=None):
        p = urllib.parse.urlsplit(url)
        if not (url in (TOKEN_URL, REVOKE_URL) or
                (p.scheme == 'https' and p.netloc == 'www.googleapis.com' and
                 p.path in ('/youtube/v3/channels', '/youtube/v3/videos'))):
            session_url(url)
        req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
        if bearer is not None:
            # Keep credentials out of reusable header dictionaries and prevent
            # urllib from forwarding them if redirect handling changes.
            req.add_unredirected_header('Authorization', 'Bearer ' + bearer)
        try:
            response = self.opener.open(req, timeout=30)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            data = response.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError('Provider response exceeds bound')
            return response.status, dict(response.headers.items()), data


def document(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Invalid provider response')
    return value


def header(headers, key):
    return next((v for k, v in headers.items() if k.lower() == key.lower()), None)


def form(values):
    return urllib.parse.urlencode(values).encode()


class YouTubeAccount:
    """OAuth state and credentials use an injected protected vault, never client storage.

    The host must supply durable state persistence and an exact registered redirect.
    A connection is not an upload grant. Expiry fails closed; reconnect is explicit.
    """
    def __init__(self, vault, http, client_id, redirect_uri, clock=time.time):
        self.vault, self.http = vault, http
        self.client_id, self.redirect_uri, self.clock = client_id, redirect_uri, clock
        self.lock = threading.Lock()

    def begin(self):
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        self.vault.put('oauth-state:' + hashlib.sha256(state.encode()).hexdigest(),
                       {'verifier': verifier, 'expires_at': self.clock() + 300})
        return 'https://accounts.google.com/o/oauth2/v2/auth?' + urllib.parse.urlencode({
            'client_id': self.client_id, 'redirect_uri': self.redirect_uri, 'response_type': 'code',
            'scope': READ_SCOPE + ' ' + UPLOAD_SCOPE, 'state': state,
            'code_challenge': challenge, 'code_challenge_method': 'S256'})

    def complete(self, state, code):
        if not isinstance(state, str) or not 20 <= len(state) <= 256 or not code:
            raise PermissionError('Invalid OAuth response')
        key = 'oauth-state:' + hashlib.sha256(state.encode()).hexdigest()
        with self.lock:
            pending = self.vault.get(key)
            self.vault.delete(key)
        if not pending or pending['expires_at'] <= self.clock():
            raise PermissionError('Expired or consumed OAuth state')
        status, _, raw = self.http.request('POST', TOKEN_URL,
            {'Content-Type': 'application/x-www-form-urlencoded'},
            form({'client_id': self.client_id, 'redirect_uri': self.redirect_uri, 'code': code,
                  'code_verifier': pending['verifier'], 'grant_type': 'authorization_code'}))
        if status != 200:
            raise PermissionError('OAuth exchange failed')
        token = document(raw)
        scopes = set(token.get('scope', '').split())
        if not {READ_SCOPE, UPLOAD_SCOPE} <= scopes or not token.get('access_token'):
            raise PermissionError('Required YouTube scopes not granted')
        status, _, raw = self.http.request('GET', API + 'channels?part=id&mine=true',
            bearer=token['access_token'])
        if status != 200:
            raise PermissionError('Channel verification failed')
        channel = channel_identity(document(raw).get('items', []))
        token['expires_at'] = self.clock() + max(0, int(token.get('expires_in', 0)))
        self.vault.put('youtube-account:' + channel, token)
        return {'channel_id': channel, 'state': 'connected', 'upload_authorized': False}

    def bearer(self, channel):
        if not CHANNEL.fullmatch(channel):
            raise PermissionError('Invalid channel')
        token = self.vault.get('youtube-account:' + channel)
        if not token or token.get('expires_at', 0) <= self.clock() or not token.get('access_token'):
            raise PermissionError('YouTube connection expired or disconnected')
        return token['access_token']

    def disconnect(self, channel):
        if not CHANNEL.fullmatch(channel):
            raise ValueError('Invalid channel')
        key = 'youtube-account:' + channel
        token = self.vault.get(key)
        self.vault.delete(key)  # local revocation takes effect even if provider is unavailable
        if token:
            try:
                status, _, _ = self.http.request('POST', REVOKE_URL,
                    {'Content-Type': 'application/x-www-form-urlencoded'},
                    form({'token': token.get('refresh_token') or token['access_token']}))
                return {'disconnected': True, 'provider_revoked': status == 200}
            except (OSError, ValueError):
                return {'disconnected': True, 'provider_revoked': False}
        return {'disconnected': True, 'provider_revoked': False}


class YouTubeDestination:
    """Adapter for DestinationDeliveries. Private only; no public transition."""
    destination = 'youtube_private'

    def __init__(self, account, vault, http, channel, profile, metadata, review,
                 policy_authorized):
        if not CHANNEL.fullmatch(channel) or not callable(policy_authorized):
            raise ValueError('Exact channel and policy required')
        if profile not in ('cdaprod_youtube_long_form', 'cdaprod_youtube_shorts'):
            raise ValueError('Unsupported YouTube profile')
        if set(metadata) != {'title','description'} or not all(isinstance(v,str) for v in metadata.values()):
            raise ValueError('Exact upload metadata required')
        if not 1 <= len(metadata['title']) <= 100 or len(metadata['description']) > 5000:
            raise ValueError('Invalid upload metadata')
        self.account,self.vault,self.http,self.channel = account,vault,http,channel
        self.profile,self.metadata,self.review = profile,dict(metadata),dict(review)
        self.policy_authorized = policy_authorized

    def capabilities(self):
        try:
            self.account.bearer(self.channel)
            configured = True
        except PermissionError:
            configured = False
        return {'configured':configured,'destination':self.destination,
                'resumable_upload':True,'publication_authorized':False,'visibility':'private'}

    def binding_fields(self):
        return {'channel_id':self.channel,'profile':self.profile,'metadata':self.metadata,
                'visibility':'private','review':self.review}

    def target_fingerprint(self):
        try:from .destination_delivery import _digest
        except ImportError:from destination_delivery import _digest
        return _digest(self.binding_fields())

    def validate_binding(self, binding):
        r = self.review
        artifact = r.get('artifact', {})
        rights = r.get('rights_review', {})
        if (r.get('job_id') != binding['job_id'] or r.get('revision') != binding['revision']
                or r.get('plan_id') != binding['plan_id'] or r.get('profile') != self.profile
                or artifact.get('sha256') != binding['sha256'] or artifact.get('bytes') != binding['bytes']
                or not r.get('source_lineage') or rights.get('state') != 'owner_attested'
                or rights.get('scope') != 'commercial' or not rights.get('attestation_id')
                or r.get('checks', {}).get('aspect_preference_met') is not True
                or r.get('checks', {}).get('sampled_track_fidelity_met', True) is not True):
            raise PermissionError('Exact validated output and current commercial review required')

    def validate_receipt(self, binding, receipt):
        if (not isinstance(receipt, dict) or receipt.get('provider') != 'youtube'
                or receipt.get('channel_id') != self.channel or receipt.get('visibility') != 'private'
                or receipt.get('local_sha256') != binding['sha256']
                or receipt.get('verification', {}).get('bytes') != binding['bytes']
                or receipt.get('processing') not in ('processing','succeeded')
                or not VIDEO.fullmatch(receipt.get('video_id', ''))
                or receipt.get('provider_hash_verified') is not False):
            raise ValueError('YouTube receipt differs from authorized binding')

    def cancel(self):
        # Requests have a bounded timeout. Authorization is checked between requests.
        pass

    def _request(self, method, url, headers=None, body=None):
        return self.http.request(method, url, headers, body, bearer=self.account.bearer(self.channel))

    def transfer_checkpointed(self, source, binding, check, progress, checkpoint, saved):
        """Persist intent before initiation; never repeat an ambiguous insert."""
        state = dict(saved or {})
        check()
        status, _, raw = self._request('GET', API + 'channels?part=id&mine=true')
        if status != 200 or channel_identity(document(raw).get('items', [])) != self.channel:
            raise PermissionError('Connected channel no longer matches the selected destination')
        check()
        if not state:
            state = {'phase':'initiating'}
            checkpoint(state)
            body = json.dumps({'snippet':{**self.metadata,'categoryId':'22'},
                               'status':{'privacyStatus':'private'}}).encode()
            status, headers, _ = self._request('POST', INIT, {
                'Content-Type':'application/json','X-Upload-Content-Type':'video/mp4',
                'X-Upload-Content-Length':str(binding['bytes'])}, body)
            location = header(headers, 'location')
            if status not in (200, 201) or not location:
                raise ValueError('Upload initiation uncertain; operator reconciliation required')
            location = session_url(location)
            key = 'youtube-session:' + secrets.token_hex(24)
            self.vault.put(key, location)
            state = {'phase':'session','session_ref':key}
            checkpoint(state)
        if state['phase'] == 'initiating':
            raise ValueError('Upload initiation uncertain; operator reconciliation required')
        video = state.get('video_id')
        if not video:
            location = self.vault.get(state.get('session_ref', ''))
            if not location:
                raise ValueError('Upload session unavailable; operator reconciliation required')
            location = session_url(location)
            check()
            status, headers, raw = self._request('PUT', location, {
                'Content-Length':'0','Content-Range':f"bytes */{binding['bytes']}"}, b'')
            while status == 308:
                received = header(headers,'range')
                if received is None:
                    offset = 0
                else:
                    match = re.fullmatch(r'bytes=0-(\d+)', received)
                    if not match: raise ValueError('Invalid provider offset')
                    offset = int(match.group(1)) + 1
                if offset > binding['bytes']: raise ValueError('Provider offset exceeds artifact')
                progress(offset)
                if offset == binding['bytes']:
                    raise ValueError('Completion uncertain; reconcile session before retry')
                check()
                source.seek(offset)
                chunk = source.read(min(CHUNK, binding['bytes'] - offset))
                if not chunk: raise ValueError('Artifact shortened')
                end = offset + len(chunk) - 1
                status, headers, raw = self._request('PUT', location, {
                    'Content-Length':str(len(chunk)),
                    'Content-Range':f"bytes {offset}-{end}/{binding['bytes']}"}, chunk)
                if status == 308 and end + 1 <= offset: raise ValueError('No upload progress')
                # A server must acknowledge progress; avoid an unbounded retry loop.
                if status == 308:
                    ack = header(headers,'range')
                    if ack != f'bytes=0-{end}':
                        raise ValueError('Unexpected upload acknowledgement')
            if status not in (200, 201):
                raise ValueError('Upload result uncertain; reconcile session before retry')
            video = document(raw).get('id')
            if not isinstance(video, str) or not VIDEO.fullmatch(video):
                raise ValueError('Invalid uploaded video identity')
            previous_ref = state.get('session_ref')
            state = {'phase':'uploaded','video_id':video}
            checkpoint(state)
            if previous_ref:
                self.vault.delete(previous_ref)
        if not isinstance(video, str) or not VIDEO.fullmatch(video):
            raise ValueError('Invalid video identity')
        check()
        status, _, raw = self._request('GET', API + 'videos?' + urllib.parse.urlencode({
            'part':'snippet,status,processingDetails,fileDetails','id':video}))
        if status != 200:
            raise ValueError('Provider verification unavailable')
        items = document(raw).get('items', [])
        if len(items) != 1 or items[0].get('id') != video:
            raise ValueError('Provider video identity unavailable')
        item = items[0]
        if (item.get('snippet',{}).get('channelId') != self.channel or
            item.get('status',{}).get('privacyStatus') != 'private'):
            raise ValueError('Provider channel or visibility differs')
        if (item.get('snippet',{}).get('title') != self.metadata['title'] or
                item.get('snippet',{}).get('description') != self.metadata['description']):
            raise ValueError('Provider metadata differs')
        size = item.get('fileDetails',{}).get('fileSize')
        if size is None or str(size) != str(binding['bytes']):
            raise ValueError('Provider file size not verified')
        processing = item.get('processingDetails',{}).get('processingStatus')
        if processing not in ('processing','succeeded','failed','terminated'):
            raise ValueError('Provider processing state unavailable')
        upload_status=item.get('status',{}).get('uploadStatus')
        if processing in ('failed','terminated') or upload_status not in ('uploaded','processed'):
            raise ValueError('Provider rejected video')
        if processing=='succeeded' and upload_status!='processed':
            raise ValueError('Provider processing result is not yet confirmed')
        return {'verification':{'bytes':binding['bytes']},'provider':'youtube',
                'video_id':video,'channel_id':self.channel,'visibility':'private',
                'processing':processing,'local_sha256':binding['sha256'],
                'provider_hash_verified':False}
