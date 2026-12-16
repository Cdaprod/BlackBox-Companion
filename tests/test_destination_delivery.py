"""Controlled in-memory FTPS peer; never connects to an external destination."""
from contextlib import contextmanager
import hashlib
import io
import sqlite3
from types import SimpleNamespace
from ftplib import error_perm
import pytest
from bridge.destination_delivery import DestinationDeliveries, ExplicitFTPSDestination, BLOCK, _digest


class Peer:
    def __init__(self):
        self.files={};self.commands=[];self.read_sizes=[];self.write_sizes=[]
        self.stor_hook=None;self.retr_hook=None;self.corrupt=False
    def factory(self, **kwargs):
        assert kwargs['context'].check_hostname and kwargs['timeout']==10
        peer=self
        class FTP:
            def connect(self,*args):peer.commands.append('connect')
            def login(self,*args):peer.commands.append('login')
            def prot_p(self):peer.commands.append('protected_data')
            def cwd(self,name):peer.commands.append('cwd')
            def voidcmd(self,name):peer.commands.append(name)
            def voidresp(self):pass
            def size(self,name):
                if name not in peer.files:raise error_perm('550 Missing')
                return len(peer.files[name])
            def transfercmd(self, command):
                operation,name=command.split(' ',1);peer.commands.append(operation)
                class Channel:
                    def __init__(self):self.position=0;self.closed=False
                    def settimeout(self,value):assert value==10
                    def sendall(self,chunk):
                        if self.closed:raise OSError('Closed')
                        peer.write_sizes.append(len(chunk));peer.files[name]+=chunk
                        if peer.stor_hook:peer.stor_hook()
                    def recv(self,size):
                        peer.read_sizes.append(size)
                        if peer.retr_hook:peer.retr_hook()
                        if self.closed:raise OSError('Closed')
                        chunk=peer.files[name][self.position:self.position+size];self.position+=len(chunk)
                        return bytes((chunk[0]^1,))+chunk[1:] if peer.corrupt and chunk else chunk
                    def close(self):self.closed=True
                if operation=='STOR':peer.files[name]=b''
                return Channel()
            def rename(self,old,new):peer.commands.append('rename');peer.files[new]=peer.files.pop(old)
            def delete(self,name):peer.commands.append('delete '+name);peer.files.pop(name,None)
            def quit(self):pass
            def close(self):pass
        return FTP()


@pytest.fixture
def delivery(tmp_path):
    database=tmp_path/'catalog.sqlite3'
    @contextmanager
    def db():
        with sqlite3.connect(database) as connection:yield connection
    runtime=SimpleNamespace(db=db)
    path=tmp_path/'controlled.mp4';payload=b'controlled fixture\0'*18000;path.write_bytes(payload)
    revision,plan,job_id='a'*64,'b'*64,'c'*32
    job=dict(job_id=job_id,revision=revision,plan_id=plan,state='completed',artifact=dict(bytes=len(payload),sha256=hashlib.sha256(payload).hexdigest()))
    leases=[]
    @contextmanager
    def lease(key,role):
        assert key==job_id and role=='video';leases.append('acquired')
        try:yield path
        finally:leases.append('released')
    def render_plan(value):
        assert value==revision
        return {'plan_id':plan}
    executor=SimpleNamespace(production=SimpleNamespace(render_plan=render_plan),status=lambda key:dict(job),artifact_lease=lease)
    peer=Peer();clock={'now':1000}
    adapter=ExplicitFTPSDestination(host='controlled.invalid',port=21,directory='test',credential_provider=lambda:('fixture',__import__('secrets').token_hex(16)),destination='configured_ftps_staging',policy_authorized=lambda binding:True,ftp_factory=peer.factory)
    service=DestinationDeliveries(runtime,executor,adapter,clock=lambda:clock['now'])
    yield SimpleNamespace(service=service,adapter=adapter,peer=peer,runtime=runtime,executor=executor,clock=clock,path=path,payload=payload,revision=revision,job_id=job_id,job=job,leases=leases)


def grant(fixture):
    return fixture.service.issue_grant(fixture.revision,fixture.job_id,owner_authorized=True,confirmed=True)['token']


def test_explicit_grant_binding_and_uncommissioned_destinations(delivery):
    f=delivery
    with pytest.raises(PermissionError):f.service.issue_grant(f.revision,f.job_id,confirmed=True)
    f.adapter.policy_authorized=lambda binding:False
    with pytest.raises(PermissionError):grant(f)
    assert not f.peer.commands
    assert f.adapter.capabilities()['requires_seekable_artifact']
    assert not f.adapter.capabilities()['resumable_upload']
    assert not f.adapter.capabilities()['publication_authorized']


def test_verified_idempotent_durable_delivery_without_media_spool(delivery):
    f=delivery;token=grant(f)
    first=f.service.deliver(f.revision,f.job_id,token)
    assert first['state']=='completed' and first['remote_verification'] is True
    assert f.peer.files[first['remote']['remote_name']]==f.payload
    assert f.peer.commands.index('protected_data')<f.peer.commands.index('STOR')
    assert f.peer.commands.count('RETR')==2
    assert max(f.peer.write_sizes)<=BLOCK and max(f.peer.read_sizes)==BLOCK
    assert f.leases==['acquired','released']
    commands=list(f.peer.commands)
    restarted=DestinationDeliveries(f.runtime,f.executor,f.adapter,clock=lambda:f.clock['now'])
    assert restarted.deliver(f.revision,f.job_id,token)==first
    assert f.peer.commands==commands
    assert f.path.read_bytes()==f.payload
    with f.runtime.db() as db:
        raw=' '.join(row[0] for row in db.execute('SELECT payload FROM destination_grants'))
        assert token not in raw and 'fixture' not in raw.replace('configured_ftps_staging','')


def test_expired_revoked_mismatched_and_changed_artifact_never_upload(delivery):
    f=delivery;token=grant(f);f.clock['now']+=301
    with pytest.raises(PermissionError):f.service.deliver(f.revision,f.job_id,token)
    token=grant(f);f.service.revoke(token)
    with pytest.raises(PermissionError):f.service.deliver(f.revision,f.job_id,token)
    token=grant(f);f.job['plan_id']='d'*64
    with pytest.raises(ValueError):f.service.deliver(f.revision,f.job_id,token)
    f.job['plan_id']='b'*64;f.path.write_bytes(b'changed')
    receipt=f.service.deliver(f.revision,f.job_id,token)
    assert receipt['state']=='failed' and not receipt['remote_verification']
    assert not f.peer.commands and f.leases[-1]=='released'


def test_partial_upload_cancel_cleans_only_owned_staging_and_releases_lease(delivery):
    f=delivery;token=grant(f);key=_digest(f.service.binding(f.revision,f.job_id))
    f.peer.files['unrelated.mp4']=b'preserve'
    f.peer.stor_hook=lambda:f.service.cancel(key)
    result=f.service.deliver(f.revision,f.job_id,token)
    assert result['state']=='cancelled' and result['remote_verification'] is False
    assert f.peer.files=={'unrelated.mp4':b'preserve'}
    assert f.leases==['acquired','released']
    assert all(command.startswith('delete .companion-') for command in f.peer.commands if command.startswith('delete'))
    f.peer.stor_hook=None
    assert f.service.deliver(f.revision,f.job_id,grant(f))['state']=='completed'


def test_revoke_during_readback_cannot_complete(delivery):
    f=delivery;token=grant(f)
    f.peer.retr_hook=lambda:f.service.revoke(token)
    result=f.service.deliver(f.revision,f.job_id,token)
    assert result['state'] in ('failed','cancelled') and not result['remote_verification']
    assert not f.peer.files and f.leases[-1]=='released'


def test_remote_corruption_is_not_delivery_success(delivery):
    f=delivery;f.peer.corrupt=True
    result=f.service.deliver(f.revision,f.job_id,grant(f))
    assert result['state']=='failed' and result['retry']=='review_required'
    assert not result['remote_verification'] and not f.peer.files
    assert 'rename' not in f.peer.commands


def test_restart_marks_incomplete_remote_delivery_unknown(delivery):
    f=delivery;binding=f.service.binding(f.revision,f.job_id);key=_digest(binding)
    with f.runtime.db() as db:f.service._save(db,key,dict(state='transferring',binding=binding,remote_verification=False))
    restarted=DestinationDeliveries(f.runtime,f.executor,f.adapter,clock=lambda:f.clock['now'])
    receipt=restarted.status(key)
    assert receipt['state']=='interrupted' and receipt['remote_cleanup_required'] is True
    assert receipt['remote_verification'] is False and not f.peer.commands


def test_source_plan_change_during_transfer_cancels_before_finalization(delivery):
    f=delivery;token=grant(f)
    f.peer.stor_hook=lambda:setattr(f.executor.production,'render_plan',lambda revision:{'plan_id':'e'*64})
    result=f.service.deliver(f.revision,f.job_id,token)
    assert result['state']=='cancelled' and not result['remote_verification']
    assert not f.peer.files and 'rename' not in f.peer.commands
    assert f.leases[-1]=='released'


def test_uncommissioned_platform_cannot_be_named_generic_ftps():
    with pytest.raises(ValueError):
        ExplicitFTPSDestination(host='controlled.invalid',port=21,directory='',credential_provider=lambda:('fixture',__import__('secrets').token_hex(16)),destination='blackbox',policy_authorized=lambda binding:True)


def test_cross_instance_atomic_claim_and_shared_cancellation(delivery):
    f=delivery;token=grant(f);key=_digest(f.service.binding(f.revision,f.job_id));other=[]
    def during_transfer():
        if other:return
        second=DestinationDeliveries(f.runtime,f.executor,f.adapter,clock=lambda:f.clock['now']);other.append(second)
        assert second.status(key)['state']=='transferring'
        with pytest.raises(ValueError,match='bounded execution lease'):
            second.deliver(f.revision,f.job_id,token)
        assert second.status(key)['state']=='transferring'
        second.cancel(key)
    f.peer.stor_hook=during_transfer
    result=f.service.deliver(f.revision,f.job_id,token)
    assert result['state']=='cancelled' and not result['remote_verification']
    assert not f.peer.files and f.peer.commands.count('STOR')==1


def test_cross_instance_revocation_is_observed_during_readback(delivery):
    f=delivery;token=grant(f)
    def revoke_elsewhere():
        other=DestinationDeliveries(f.runtime,f.executor,f.adapter,clock=lambda:f.clock['now'])
        other.revoke(token)
    f.peer.retr_hook=revoke_elsewhere
    result=f.service.deliver(f.revision,f.job_id,token)
    assert result['state']=='cancelled' and not result['remote_verification']
    assert not f.peer.files


def test_expired_claim_recovery_does_not_reset_live_claim(delivery):
    f=delivery;binding=f.service.binding(f.revision,f.job_id);key=_digest(binding)
    with f.runtime.db() as db:f.service._save(db,key,dict(state='transferring',binding=binding,claim_id='prior',lease_expires_at=1100))
    second=DestinationDeliveries(f.runtime,f.executor,f.adapter,clock=lambda:f.clock['now'])
    assert second.status(key)['state']=='transferring'
    f.clock['now']=1101
    third=DestinationDeliveries(f.runtime,f.executor,f.adapter,clock=lambda:f.clock['now'])
    assert third.status(key)['state']=='interrupted'


def test_target_configuration_change_invalidates_prior_grant(delivery):
    f=delivery;token=grant(f);f.adapter.host='changed.invalid'
    with pytest.raises(PermissionError):f.service.deliver(f.revision,f.job_id,token)
    assert not f.peer.commands


def test_cancelled_attempt_requires_a_new_owner_grant(delivery):
    f=delivery;token=grant(f);key=_digest(f.service.binding(f.revision,f.job_id))
    f.peer.stor_hook=lambda:f.service.cancel(key)
    assert f.service.deliver(f.revision,f.job_id,token)['state']=='cancelled'
    f.peer.stor_hook=None
    with pytest.raises(PermissionError):f.service.deliver(f.revision,f.job_id,token)
    assert f.peer.commands.count('STOR')==1


def test_destination_policy_revocation_stops_upload(delivery):
    f=delivery;token=grant(f)
    f.peer.stor_hook=lambda:setattr(f.adapter,'policy_authorized',lambda binding:False)
    result=f.service.deliver(f.revision,f.job_id,token)
    assert result['state']=='cancelled' and not result['remote_verification']
    assert not f.peer.files and 'rename' not in f.peer.commands


@pytest.mark.parametrize('defect', ['missing', 'wrong-size', 'wrong-digest', 'boolean-size'])
def test_adapter_readback_receipt_must_match_exact_binding(delivery, defect):
    f=delivery
    verification={'bytes':f.job['artifact']['bytes'],'sha256':f.job['artifact']['sha256']}
    if defect=='missing': verification=None
    elif defect=='wrong-size': verification['bytes']-=1
    elif defect=='wrong-digest': verification['sha256']='0'*64
    else: verification['bytes']=True
    # A successful adapter return is not itself proof of verified delivery.
    f.adapter.transfer=lambda source,binding,check,progress: {
        'remote_name':'fixture.mp4','verification':verification,'already_present':False}
    result=f.service.deliver(f.revision,f.job_id,grant(f))
    assert result['state']=='failed'
    assert result['remote_verification'] is False
    assert result['retry']=='review_required'
    assert f.leases==['acquired','released']
