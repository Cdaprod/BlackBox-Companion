"""Revision-bound delivery of an existing leased artifact over explicit FTPS.

No credentials are persisted, no video is copied, no grant is inferred from a
render, and no destination is commissioned by constructing this service. Public
platform APIs without configured OAuth adapters remain explicitly unsupported.
"""
import hashlib
import json
import re
import secrets
import ssl
import threading
import time
from ftplib import FTP_TLS, error_perm, error_temp

BLOCK = 64 * 1024
MAX_BYTES = 256 * 1024 * 1024


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _identity(value, length=64):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{'+str(length)+'}', value):
        raise ValueError('Exact revision-bound identity required')
    return value


class DeliveryCancelled(Exception):
    pass


class ExplicitFTPSDestination:
    """The existing explicit-TLS transport with bounded data-channel operations.

    A known-length seekable leased artifact is required. FTP REST resume is not
    assumed; interrupted uploads are deleted and regenerated/retried from zero.
    """
    def __init__(self, *, host, port, directory, credential_provider,
                 destination='configured_ftps_staging', policy_authorized=None, ftp_factory=FTP_TLS):
        if destination != 'configured_ftps_staging':
            raise ValueError('Only configured FTPS staging is implemented; BlackBox, YouTube and Facebook are not commissioned')
        self.host, self.port, self.directory = host, port, directory
        if not callable(credential_provider):
            raise ValueError("Runtime credential provider required")
        self._credentials = credential_provider
        self.destination = destination
        self.policy_authorized = policy_authorized or (lambda binding: False)
        self.ftp_factory = ftp_factory
        self._network_lock = threading.Lock()
        self._connections = []

    def _credential_pair(self):
        pair = self._credentials()
        if not isinstance(pair, tuple) or len(pair) != 2 or any(type(item) is not str or not item or chr(13) in item or chr(10) in item for item in pair):
            raise PermissionError("Destination credentials unavailable")
        return pair

    def target_fingerprint(self):
        account = self._credential_pair()[0]
        return _digest(dict(host=self.host,port=self.port,directory=self.directory,
                            account=hashlib.sha256(account.encode()).hexdigest()))

    def capabilities(self):
        try:
            configured = bool(self.host and self._credential_pair())
        except (PermissionError, OSError, KeyError):
            configured = False
        return {'destination': self.destination,
                'configured': configured,
                'transport': 'explicit_ftps', 'requires_known_length': True,
                'requires_seekable_artifact': True, 'resumable_upload': False,
                'verification': 'size_and_sha256_readback_before_and_after_rename',
                'publication_authorized': False, 'platform_publication_supported': False,
                'blackbox_commissioned': False, 'unsupported_destinations': ['blackbox', 'youtube', 'facebook']}

    def cancel(self):
        with self._network_lock:
            for connection in self._connections:
                try: connection.close()
                except OSError: pass

    def _track(self, connection):
        with self._network_lock: self._connections.append(connection)
        return connection

    def _untrack(self, connection):
        with self._network_lock:
            if connection in self._connections: self._connections.remove(connection)

    def transfer(self, source, binding, check, progress):
        if not self.capabilities()['configured']:
            raise PermissionError('Destination credentials are not configured')
        if not self.policy_authorized(binding):
            raise PermissionError('Destination output and rights policy is not commissioned')
        check()
        key = _digest(binding)
        staging, final = '.companion-'+key+'.part', 'companion-'+key[:32]+'.mp4'
        ftp = self._track(self.ftp_factory(context=ssl.create_default_context(), timeout=10))
        renamed = False
        try:
            ftp.connect(self.host, self.port); check()
            ftp.login(*self._credential_pair()); check(); ftp.prot_p()
            for segment in self.directory.strip('/').split('/'):
                if segment:
                    if segment in ('.', '..') or '\r' in segment or '\n' in segment:
                        raise ValueError('Invalid configured destination directory')
                    ftp.cwd(segment)
            ftp.voidcmd('TYPE I')
            check()
            # A deterministic final name is private to this delivery identity.
            # Existing bytes are verified instead of overwritten on retry.
            try: existing = ftp.size(final)
            except error_perm as error:
                if not str(error).startswith('550'): raise
                existing = None
            def verify(name):
                check()
                if ftp.size(name) != binding['bytes']:
                    raise ValueError('Remote artifact size differs')
                digest, total = hashlib.sha256(), 0
                channel = self._track(ftp.transfercmd('RETR '+name))
                try:
                    channel.settimeout(10)
                    while True:
                        check(); chunk = channel.recv(BLOCK)
                        if not chunk: break
                        total += len(chunk)
                        if total > binding['bytes']: raise ValueError('Remote readback exceeded artifact bounds')
                        digest.update(chunk)
                finally:
                    channel.close(); self._untrack(channel)
                ftp.voidresp(); check()
                if total != binding['bytes'] or digest.hexdigest() != binding['sha256']:
                    raise ValueError('Remote artifact checksum differs')
                return {'bytes': total, 'sha256': digest.hexdigest()}
            if existing is not None:
                observed = verify(final)
                return {'remote_name': final, 'verification': observed, 'already_present': True}
            source.seek(0)
            channel = self._track(ftp.transfercmd('STOR '+staging))
            try:
                channel.settimeout(10); sent = 0
                while True:
                    check(); chunk = source.read(BLOCK)
                    if not chunk: break
                    sent += len(chunk)
                    if sent > binding['bytes']: raise ValueError('Artifact grew during transfer')
                    channel.sendall(chunk); check(); progress(sent)
                if sent != binding['bytes']: raise ValueError('Artifact shortened during transfer')
            finally:
                channel.close(); self._untrack(channel)
            ftp.voidresp(); verify(staging); check()
            ftp.rename(staging, final); renamed = True
            observed = verify(final); check()
            return {'remote_name': final, 'verification': observed, 'already_present': False}
        finally:
            # Delete only this exact adapter-owned staging name. Never delete a
            # finalized file: cancellation can race a completed remote rename.
            if not renamed:
                try: ftp.delete(staging)
                except Exception: pass
            try: ftp.quit()
            except Exception: ftp.close()
            self._untrack(ftp)


class DestinationDeliveries:
    """Canonical runtime DB + existing render artifact leases, no media spool."""
    def __init__(self, runtime, executor, adapter, *, clock=time.time):
        self.r, self.executor, self.adapter, self.clock = runtime, executor, adapter, clock
        self._mutex = threading.Lock()
        self._active_grant = self._active_delivery = None
        with runtime.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS destination_grants(
                token_hash TEXT PRIMARY KEY,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS destination_deliveries(
                id TEXT PRIMARY KEY,state TEXT NOT NULL,payload TEXT NOT NULL);''')
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute("SELECT id,payload FROM destination_deliveries WHERE state='transferring'").fetchall()
            for key, raw in rows:
                value=json.loads(raw)
                if value.get('lease_expires_at',0)>self.clock():continue
                value.update(state='interrupted', retry='new_explicit_grant_required', remote_verification=False,
                    remote_cleanup_required=True, error='Process interrupted; reconcile adapter-owned remote staging before retry')
                self._save(db, key, value)

    def _save(self, db, key, value):
        value['updated_at'] = self.clock()
        db.execute('INSERT OR REPLACE INTO destination_deliveries VALUES(?,?,?)',
                   (key, value['state'], json.dumps(value, sort_keys=True)))

    def _save_claim(self, db, key, value):
        if not db.in_transaction:db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT payload FROM destination_deliveries WHERE id=?',(key,)).fetchone()
        current=json.loads(row[0]) if row else {}
        if current.get('claim_id')!=value.get('claim_id'):
            raise DeliveryCancelled('Delivery claim was superseded')
        # A progress update must never erase cancellation from another instance.
        value['cancel_requested']=bool(value.get('cancel_requested') or current.get('cancel_requested'))
        self._save(db,key,value)

    def binding(self, revision, job_id):
        _identity(revision); _identity(job_id, 32)
        # Revalidate saved source revisions through the existing production plan.
        plan = self.executor.production.render_plan(revision)
        job = self.executor.status(job_id)
        artifact = job.get('artifact', {})
        if job.get('revision') != revision or job.get('state') != 'completed' or job.get('kind') == 'fragmented_stream' or job.get('plan_id') != plan['plan_id']:
            raise ValueError('Current completed staged artifact for this exact plan required')
        if type(artifact.get('bytes')) is not int or not 0 < artifact['bytes'] <= MAX_BYTES:
            raise ValueError('Artifact exceeds bounded delivery capacity')
        binding=dict(schema_version=1, revision=revision, plan_id=plan['plan_id'], job_id=job_id,
                    destination=self.adapter.destination, target_fingerprint=self.adapter.target_fingerprint(), sha256=_identity(artifact.get('sha256')), bytes=artifact['bytes'])
        if hasattr(self.adapter,'binding_fields'):
            binding.update(self.adapter.binding_fields())
            self.adapter.validate_binding(binding)
        return binding

    def issue_grant(self, revision, job_id, *, owner_authorized=False, confirmed=False, ttl=300):
        if owner_authorized is not True or confirmed is not True:
            raise PermissionError('Separate destination-specific owner publication approval required')
        if type(ttl) is not int or not 1 <= ttl <= 900: raise ValueError('Grant expiry must be 1–900 seconds')
        binding = self.binding(revision, job_id)
        if not self.adapter.capabilities()['configured'] or not self.adapter.policy_authorized(binding):
            raise PermissionError('Destination credentials or publication policy is not commissioned')
        token = secrets.token_hex(32)
        value=dict(binding=binding, expires_at=self.clock()+ttl, state='issued', provenance='explicit_owner_destination_approval')
        with self.r.db() as db:
            db.execute('INSERT INTO destination_grants VALUES(?,?)', (hashlib.sha256(token.encode()).hexdigest(), json.dumps(value)))
        return dict(token=token, binding=binding, expires_at=value['expires_at'])

    def revoke(self, token):
        key=hashlib.sha256(token.encode()).hexdigest()
        with self.r.db() as db:
            row=db.execute('SELECT payload FROM destination_grants WHERE token_hash=?',(key,)).fetchone()
            if not row: raise ValueError('Destination grant not found')
            value=json.loads(row[0]);value['state']='revoked'
            db.execute('UPDATE destination_grants SET payload=? WHERE token_hash=?',(json.dumps(value),key))
        if self._active_grant == key:self.adapter.cancel()
        return {'revoked':True}

    def status(self, key):
        _identity(key)
        with self.r.db() as db:
            row=db.execute('SELECT payload FROM destination_deliveries WHERE id=?',(key,)).fetchone()
        if not row: raise ValueError('Delivery receipt not found')
        return json.loads(row[0])

    def cancel(self, key):
        _identity(key)
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT payload FROM destination_deliveries WHERE id=?',(key,)).fetchone()
            if not row:raise ValueError('Delivery receipt not found')
            value=json.loads(row[0])
            if value['state']=='transferring':
                value['cancel_requested']=True;self._save(db,key,value)
        if self._active_delivery == key:self.adapter.cancel()
        return self.status(key)

    def deliver(self, revision, job_id, token):
        binding=self.binding(revision,job_id);key=_digest(binding)
        grant_hash=hashlib.sha256(token.encode()).hexdigest()
        def check():
            if not self.adapter.capabilities()['configured'] or not self.adapter.policy_authorized(binding):
                raise PermissionError('Destination configuration or policy authorization revoked')
            try:current=self.binding(revision,job_id)
            except (ValueError,KeyError) as error:
                raise PermissionError('Saved source or artifact revision is no longer valid') from error
            if current!=binding:
                raise PermissionError('Saved source or artifact revision changed during delivery')
            with self.r.db() as db:
                row=db.execute('SELECT payload FROM destination_grants WHERE token_hash=?',(grant_hash,)).fetchone()
                if not row: raise PermissionError('Separate publication grant required')
                grant=json.loads(row[0])
                if grant.get('binding')!=binding or grant.get('state') not in ('issued','executing') or grant.get('expires_at',0)<=self.clock():
                    raise PermissionError('Destination grant revoked, expired or mismatched')
                row=db.execute('SELECT payload FROM destination_deliveries WHERE id=?',(key,)).fetchone()
                if row:
                    receipt=json.loads(row[0])
                    if receipt.get('state')=='transferring' and receipt.get('cancel_requested'):raise DeliveryCancelled()
                    if claimed and receipt.get('claim_id')!=value['claim_id']:raise DeliveryCancelled('Delivery claim changed')
                return grant
        claimed=False
        grant=check()
        if not self._mutex.acquire(blocking=False): raise ValueError('Another delivery is active')
        value=dict(delivery_id=key,binding=binding,state='transferring',bytes_sent=0,remote_verification=False,
                   publication_provenance='separate_explicit_owner_grant',cancel_requested=False,
                   claim_id=secrets.token_hex(16),lease_expires_at=grant['expires_at'])
        try:
            self._active_grant,self._active_delivery=grant_hash,key
            with self.r.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row=db.execute('SELECT payload FROM destination_deliveries WHERE id=?',(key,)).fetchone()
                old=json.loads(row[0]) if row else {}
                if old.get('state') in ('completed','private'):return old
                if old.get('state')=='transferring' and old.get('lease_expires_at',0)>self.clock():
                    raise ValueError('Another delivery holds the bounded execution lease')
                if 'provider_checkpoint' in old:
                    value['provider_checkpoint']=old['provider_checkpoint']
                self._save(db,key,value);claimed=True
            with self.executor.artifact_lease(job_id,'video') as path:
                with path.open('rb') as source:
                    digest,total=hashlib.sha256(),0
                    while True:
                        check();chunk=source.read(BLOCK)
                        if not chunk:break
                        total+=len(chunk)
                        if total>binding['bytes']:raise ValueError('Local artifact exceeds receipt')
                        digest.update(chunk)
                    if total!=binding['bytes'] or digest.hexdigest()!=binding['sha256']:
                        raise ValueError('Local artifact checksum differs from render receipt')
                    def progress(sent):
                        check();value['bytes_sent']=sent
                        with self.r.db() as db:self._save_claim(db,key,value)
                    if hasattr(self.adapter,'transfer_checkpointed'):
                        def checkpoint(state):
                            value['provider_checkpoint']=dict(state)
                            with self.r.db() as db:self._save_claim(db,key,value)
                        result=self.adapter.transfer_checkpointed(source,binding,check,progress,
                            checkpoint,value.get('provider_checkpoint'))
                    else:
                        result=self.adapter.transfer(source,binding,check,progress)
                    check()
                    # Do not promote an adapter return into verified delivery unless
                    # the readback receipt independently matches the exact artifact.
                    verification=result.get('verification') if isinstance(result,dict) else None
                    if hasattr(self.adapter,'validate_receipt'):
                        self.adapter.validate_receipt(binding,result)
                    elif (not isinstance(verification,dict) or type(verification.get('bytes')) is not int
                            or verification['bytes']!=binding['bytes'] or verification.get('sha256')!=binding['sha256']):
                        raise ValueError('Destination readback receipt differs from artifact binding')
                state=('processing' if result.get('processing')=='processing' else 'private') if hasattr(self.adapter,'validate_receipt') else 'completed'
                value.update(state=state,remote_verification=True,remote=result,bytes_sent=binding['bytes'],retry='none')
                with self.r.db() as db:self._save_claim(db,key,value)
            return value
        except Exception as error:
            if not claimed:raise
            try:check()
            except (PermissionError,DeliveryCancelled) as cancellation:error=cancellation
            # Do not expose exception text: FTP responses may contain sensitive details.
            value.update(state='cancelled' if isinstance(error,(DeliveryCancelled,PermissionError)) else 'failed',
                         remote_verification=False,error=type(error).__name__,
                         retry='new_explicit_grant_required' if isinstance(error,(DeliveryCancelled,PermissionError)) else
                         'retryable' if isinstance(error,(OSError,TimeoutError,error_temp)) else 'review_required',
                         remote_cleanup_required=True)
            try:
                with self.r.db() as db:
                    self._save_claim(db,key,value)
                    row=db.execute('SELECT payload FROM destination_grants WHERE token_hash=?',(grant_hash,)).fetchone()
                    if row:
                        grant_value=json.loads(row[0])
                        if grant_value.get('state') in ('issued','executing'):
                            grant_value['state']='spent'
                            db.execute('UPDATE destination_grants SET payload=? WHERE token_hash=?',(json.dumps(grant_value),grant_hash))
            except DeliveryCancelled:
                value.update(state='cancelled',error='Delivery claim superseded')
            return value
        finally:
            self._active_grant=self._active_delivery=None
            self._mutex.release()
