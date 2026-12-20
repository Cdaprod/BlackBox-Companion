"""Offline HTTP peer tests. All requests terminate on a loopback fixture."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
import hashlib
import io
import json
import socket
import sqlite3
import secrets
import threading
import urllib.parse
import urllib.request
import pytest

from bridge.destination_delivery import DestinationDeliveries
from bridge.youtube_transfer import (GoogleHTTP, YouTubeAccount, YouTubeDestination, CHUNK,
    READ_SCOPE, UPLOAD_SCOPE, API, INIT, session_url, channel_identity)

CHANNEL = 'UC' + 'a'*22
VIDEO = 'v'*11
LOCATION = 'https://www.googleapis.com/upload/youtube/v3/videos?upload_id=fixture'


class Vault:
    # Test only. A commissioned host must supply a durable protected vault.
    def __init__(self): self.data={}
    def put(self,k,v): self.data[k]=v
    def get(self,k): return self.data.get(k)
    def delete(self,k): self.data.pop(k,None)


@pytest.fixture
def peer(tmp_path):
    state=SimpleNamespace(data=bytearray(), credential=secrets.token_urlsafe(32), inserts=0, drop_final=False, drop_init=False,
        channel=CHANNEL, visibility='private', processing='succeeded', requests=[], on_chunk=None,
        scopes=READ_SCOPE+' '+UPLOAD_SCOPE)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def reply(self,status,body=None,headers=None):
            raw=json.dumps(body).encode() if body is not None else b''
            self.send_response(status)
            for k,v in (headers or {}).items(): self.send_header(k,v)
            self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def drop(self):
            self.connection.shutdown(socket.SHUT_RDWR);self.connection.close()
        def run_request(self):
            path=urllib.parse.urlsplit(self.path).path
            body=self.rfile.read(int(self.headers.get('Content-Length','0')))
            state.requests.append((self.command,path))
            if path=='/token':
                return self.reply(400,{'error':'invalid_grant'})
            if path=='/revoke':return self.reply(200)
            assert self.headers.get('Authorization')=='Bearer '+state.credential
            if path.endswith('/channels'):return self.reply(200,{'items':[{'id':state.channel}]})
            if self.command=='POST' and path.startswith('/upload/'):
                state.inserts+=1;state.metadata=json.loads(body)
                assert state.metadata['status']['privacyStatus']=='private'
                assert 'notifySubscribers=false' in self.path
                if state.drop_init:return self.drop()
                return self.reply(200,headers={'Location':LOCATION})
            if self.command=='PUT':
                cr=self.headers['Content-Range']
                if cr.startswith('bytes */'):
                    if getattr(state,'complete',False):return self.reply(200,{'id':VIDEO})
                    headers={'Range':'bytes=0-'+str(len(state.data)-1)} if state.data else {}
                    return self.reply(308,headers=headers)
                span,total=cr.removeprefix('bytes ').split('/')
                start,end=map(int,span.split('-'))
                assert start==len(state.data) and end-start+1==len(body)
                state.data.extend(body)
                if state.on_chunk:state.on_chunk()
                if len(state.data)==int(total):
                    state.complete=True
                    if state.drop_final:
                        state.drop_final=False
                        return self.drop()
                    return self.reply(200,{'id':VIDEO})
                return self.reply(308,headers={'Range':'bytes=0-'+str(len(state.data)-1)})
            if path.endswith('/videos'):
                return self.reply(200,{'items':[{'id':VIDEO,
                    'snippet':dict(channelId=state.channel,**state.metadata['snippet']),
                    'status':{'privacyStatus':state.visibility,'uploadStatus':'processed'},
                    'fileDetails':{'fileSize':str(len(state.data))},
                    'processingDetails':{'processingStatus':state.processing}}]})
            return self.reply(404)
        do_POST=do_GET=do_PUT=run_request
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    http=GoogleHTTP()
    real=urllib.request.build_opener()
    class Loopback:
        def open(self,request,timeout):
            p=urllib.parse.urlsplit(request.full_url)
            url='http://127.0.0.1:'+str(server.server_port)+p.path+('?' + p.query if p.query else '')
            req=urllib.request.Request(url,data=request.data,headers=dict(request.header_items()),method=request.method)
            return real.open(req,timeout=timeout)
    http.opener=Loopback()
    vault=Vault();clock={'now':1000}
    account=YouTubeAccount(vault,http,'fixture-client','http://localhost/callback',clock=lambda:clock['now'])
    url=account.begin()
    params=urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert params['code_challenge_method']==['S256'] and 'code_verifier' not in params
    oauth_state=params['state'][0]
    # Exercise OAuth state consumption on a rejected exchange. Upload tests use
    # an in-memory account boundary, never a fabricated provider token response.
    with pytest.raises(PermissionError):account.complete(oauth_state,'fixture-code')
    with pytest.raises(PermissionError):account.complete(oauth_state,'fixture-code')
    class FixtureAccount:
        connected=True
        def bearer(self,channel):
            if channel!=CHANNEL or not self.connected or clock['now']>=1600:
                raise PermissionError('Connection unavailable')
            return state.credential
        def disconnect(self,channel):
            if channel!=CHANNEL:raise ValueError('Invalid channel')
            self.connected=False
            return {'disconnected':True}
    upload_account=FixtureAccount()
    path=tmp_path/'video.mp4';payload=b'x'*(CHUNK+123);path.write_bytes(payload)
    @contextmanager
    def db():
        conn=sqlite3.connect(tmp_path/'runtime.db')
        try:
            with conn:yield conn
        finally:conn.close()
    @contextmanager
    def lease(key,role):yield path
    revision,plan,job='a'*64,'b'*64,'c'*32
    artifact={'sha256':hashlib.sha256(payload).hexdigest(),'bytes':len(payload)}
    executor=SimpleNamespace(production=SimpleNamespace(render_plan=lambda r:{'plan_id':plan}),
        status=lambda k:dict(revision=revision,plan_id=plan,state='completed',artifact=artifact),
        artifact_lease=lease)
    review=dict(job_id=job,revision=revision,plan_id=plan,profile='cdaprod_youtube_long_form',
        artifact=artifact,source_lineage=[{'asset_id':'source','revision':'revision','sha256':'d'*64}],
        rights_review={'state':'owner_attested','scope':'commercial','attestation_id':'e'*64},
        checks={'aspect_preference_met':True,'sampled_track_fidelity_met':True})
    policy={'allowed':True}
    adapter=YouTubeDestination(upload_account,vault,http,CHANNEL,review['profile'],
        {'title':'Fixture','description':'Controlled local test'},review,lambda b:policy['allowed'])
    runtime=SimpleNamespace(db=db)
    service=DestinationDeliveries(runtime,executor,adapter,clock=lambda:clock['now'])
    def grant():return service.issue_grant(revision,job,owner_authorized=True,confirmed=True)['token']
    def deliver(token):return service.deliver(revision,job,token)
    yield SimpleNamespace(**locals())
    server.shutdown();server.server_close();thread.join()


def test_private_upload_processing_and_restart(peer):
    p=peer;p.state.processing='processing'
    token=p.grant()
    result=p.deliver(token)
    assert result['state']=='processing' and result['remote']['provider_hash_verified'] is False
    assert bytes(p.state.data)==p.payload and p.state.inserts==1
    p.state.processing='succeeded'
    restarted=DestinationDeliveries(p.runtime,p.executor,p.adapter,clock=lambda:p.clock['now'])
    result=restarted.deliver(p.revision,p.job,token)
    assert result['state']=='private' and result['remote']['video_id']==VIDEO
    assert restarted.deliver(p.revision,p.job,token)==result and p.state.inserts==1
    assert p.path.read_bytes()==p.payload


def test_lost_final_response_reconciles_without_second_insert(peer):
    p=peer;p.state.drop_final=True
    result=p.deliver(p.grant())
    assert result['state']=='failed' and result['provider_checkpoint']['phase']=='session'
    result=p.deliver(p.grant())
    assert result['state']=='private' and p.state.inserts==1
    assert bytes(p.state.data)==p.payload


def test_lost_initiation_never_reinserts(peer):
    p=peer;p.state.drop_init=True
    first=p.deliver(p.grant())
    assert first['provider_checkpoint']['phase']=='initiating'
    second=p.deliver(p.grant())
    assert second['state']=='failed' and p.state.inserts==1


def test_revocation_and_wrong_visibility_fail_closed(peer):
    p=peer
    p.state.on_chunk=lambda:p.policy.update(allowed=False)
    result=p.deliver(p.grant())
    assert result['state']=='cancelled' and len(p.state.data)==CHUNK
    p.policy['allowed']=True;p.state.on_chunk=None;p.state.visibility='unlisted'
    result=p.deliver(p.grant())
    assert result['state']=='failed' and not result['remote_verification']
    assert p.state.inserts==1


def test_account_expiry_disconnect_and_binding(peer):
    p=peer
    with pytest.raises(PermissionError):p.service.issue_grant(p.revision,p.job,confirmed=True)
    p.clock['now']+=601
    with pytest.raises(PermissionError):p.grant()
    assert p.upload_account.disconnect(CHANNEL)['disconnected']
    with pytest.raises(PermissionError):p.upload_account.bearer(CHANNEL)
    with pytest.raises(PermissionError):p.account.bearer(CHANNEL)
    assert p.state.inserts==0


def test_oauth_scope_and_endpoint_validation(peer):
    p=peer;p.state.scopes=READ_SCOPE
    params=urllib.parse.parse_qs(urllib.parse.urlsplit(p.account.begin()).query)
    with pytest.raises(PermissionError):p.account.complete(params['state'][0],'fixture-code')
    with pytest.raises(PermissionError):channel_identity([{'id':CHANNEL},{'id':CHANNEL}])
    for url in ['https://evil.invalid/upload/youtube/v3/videos?x=1',
                'http://www.googleapis.com/upload/youtube/v3/videos?x=1',
                'https://www.googleapis.com:443/upload/youtube/v3/videos?x=1']:
        with pytest.raises(ValueError):session_url(url)


def test_channel_is_rechecked_before_any_upload(peer):
    p=peer;p.state.channel='UC'+'b'*22
    result=p.deliver(p.grant())
    assert result['state']=='cancelled' and p.state.inserts==0
