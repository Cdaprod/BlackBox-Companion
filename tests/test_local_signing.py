"""Local signing provisioning must stay scoped and never replace a pinned identity."""
import importlib.util
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location('local_signing',Path(__file__).resolve().parents[1]/'agents/apple/local_signing.py')
signing=importlib.util.module_from_spec(spec);spec.loader.exec_module(signing)


def test_provision_scopes_trust_and_key_access_and_pins_once(tmp_path,monkeypatch):
    commands=[];digest='A'*40
    def run(args):
        commands.append(args)
        if args[1]=='req':
            Path(args[args.index('-keyout')+1]).write_text('synthetic test key')
            Path(args[args.index('-out')+1]).write_text('synthetic test certificate')
        if args[1]=='pkcs12':
            transport=args[args.index('-passout')+1]
            assert transport.startswith('file:')
            passfile=Path(transport[5:])
            assert passfile.stat().st_mode&0o777==0o600
            assert len(passfile.read_text().strip())>=32
            Path(args[args.index('-out')+1]).write_text('synthetic test bundle')
        if args[1]=='import':
            exported=next(c for c in commands if c[1]=='pkcs12')
            assert args[args.index('-P')+1]==Path(exported[exported.index('-passout')+1][5:]).read_text().strip()
        if args[1]=='x509':return 'SHA1 Fingerprint='+':'.join(['AA']*20)
        if args[1]=='find-identity':return digest
        return ''
    monkeypatch.setattr(signing,'run',run)
    support=tmp_path/'support';signing.install(support)
    pin=support/'agent-signing-identity'
    assert pin.read_text().strip()==digest and pin.stat().st_mode&0o777==0o600
    trust=next(c for c in commands if c[1]=='add-trusted-cert')
    assert '-d' not in trust and trust[trust.index('-p')+1]=='codeSign'
    assert trust[trust.index('-r')+1]=='trustRoot'
    imported=next(c for c in commands if c[1]=='import')
    assert '-x' in imported and '-A' not in imported
    assert imported[imported.index('-T')+1]=='/usr/bin/codesign'
    assert not list(support.glob('.signing-*'))
    before=len(commands)
    with pytest.raises(RuntimeError,match='already pinned'):signing.install(support)
    assert len(commands)==before


def test_invalid_identity_never_writes_pin(tmp_path,monkeypatch):
    def run(args):
        if args[1]=='req':
            Path(args[args.index('-keyout')+1]).write_text('fixture')
            Path(args[args.index('-out')+1]).write_text('fixture')
        if args[1]=='pkcs12':Path(args[args.index('-out')+1]).write_text('fixture')
        if args[1]=='x509':return 'SHA1 Fingerprint='+':'.join(['AA']*20)
        return ''
    monkeypatch.setattr(signing,'run',run)
    with pytest.raises(RuntimeError,match='not valid'):signing.install(tmp_path)
    assert not (tmp_path/'agent-signing-identity').exists()
    assert not list(tmp_path.glob('.signing-*'))


def test_bad_fingerprint_fails_before_import(tmp_path,monkeypatch):
    monkeypatch.setattr(signing,'run',lambda _: 'unsupported')
    with pytest.raises(ValueError,match='fingerprint'):signing.fingerprint(tmp_path/'unused')


def test_resume_trust_uses_exact_existing_certificate_without_import(tmp_path,monkeypatch):
    commands=[];digest='A'*40
    def run(args):
        commands.append(args)
        if args[1]=='find-certificate':return '-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----\n'
        if args[1]=='x509':
            if '-fingerprint' in args:return 'SHA1 Fingerprint='+':'.join(['AA']*20)
            return 'subject= /CN='+signing.NAME+'\nissuer= /CN='+signing.NAME+'\n'
        if args[1]=='find-identity':return digest
        return ''
    monkeypatch.setattr(signing,'run',run)
    signing.resume_trust(tmp_path,digest.lower())
    pin=tmp_path/'agent-signing-identity'
    assert pin.read_text().strip()==digest and pin.stat().st_mode&0o777==0o600
    assert not any(c[1] in ('import','req','pkcs12') for c in commands)
    trust=next(c for c in commands if c[1]=='add-trusted-cert')
    assert trust[trust.index('-r')+1]=='trustRoot' and trust[trust.index('-p')+1]=='codeSign' and '-d' not in trust
    assert not list(tmp_path.glob('.signing-*'))
    before=len(commands)
    with pytest.raises(RuntimeError,match='already pinned'):signing.resume_trust(tmp_path,digest)
    assert len(commands)==before


@pytest.mark.parametrize('failure',['fingerprint','multiple_certificates','subject'])
def test_resume_trust_fails_closed_before_trust(tmp_path,monkeypatch,failure):
    commands=[]
    def run(args):
        commands.append(args)
        if args[1]=='find-certificate':return ('-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----\n')*(2 if failure=='multiple_certificates' else 1)
        if args[1]=='x509':
            if '-fingerprint' in args:return 'SHA1 Fingerprint='+':'.join([('BB' if failure=='fingerprint' else 'AA')]*20)
            return 'subject= /CN=Unexpected\nissuer= /CN=Unexpected\n'
        pytest.fail('Certificate mismatch must not reach trust, import or identity creation')
    monkeypatch.setattr(signing,'run',run)
    with pytest.raises(RuntimeError):signing.resume_trust(tmp_path,'A'*40)
    assert not (tmp_path/'agent-signing-identity').exists()
    assert not list(tmp_path.glob('.signing-*'))


def test_timeout_does_not_expose_import_password_or_raw_error(monkeypatch):
    secret='synthetic-sensitive-test-value'
    def timeout(args,**kwargs):raise signing.subprocess.TimeoutExpired(args,30,stderr=b'synthetic raw error')
    monkeypatch.setattr(signing.subprocess,'run',timeout)
    with pytest.raises(RuntimeError,match='operation_timed_out') as error:
        signing.run(['/usr/bin/security','import','fixture.p12','-P',secret])
    assert secret not in str(error.value) and 'synthetic raw error' not in str(error.value)
