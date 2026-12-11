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
        if args[1]=='pkcs12':Path(args[args.index('-out')+1]).write_text('synthetic test bundle')
        if args[1]=='x509':return 'SHA1 Fingerprint='+':'.join(['AA']*20)
        if args[1]=='find-identity':return digest
        return ''
    monkeypatch.setattr(signing,'run',run)
    support=tmp_path/'support';signing.install(support)
    pin=support/'agent-signing-identity'
    assert pin.read_text().strip()==digest and pin.stat().st_mode&0o777==0o600
    trust=next(c for c in commands if c[1]=='add-trusted-cert')
    assert '-d' not in trust and trust[trust.index('-p')+1]=='codeSign'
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
