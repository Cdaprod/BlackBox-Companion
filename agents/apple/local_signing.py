"""Provision one local code-signing identity; default is a read-only plan.

Run --install or --resume-trust only with owner approval for user-keychain code-signing trust.
Never alters TCC, Photos permissions, the installed application or pairing.
"""
import argparse
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

NAME='BlackBox Companion Local Signing'

def failure_category(stderr):
    """Classify known failures without exposing command output or key material."""
    message=stderr.decode(errors='replace').casefold()
    for marker,category in (
        ('user interaction is not allowed','keychain_user_interaction_denied'),
        ('interaction with the security server is not allowed','security_server_interaction_denied'),
        ('authorization denied','keychain_authorization_denied'),
        ('authorization was denied','keychain_authorization_denied'),
        ('one or more parameters passed to a function were not valid','invalid_security_parameter'),
        ('mac verification failed','pkcs12_mac_verification_failed'),
        ('the user name or passphrase you entered is not correct','keychain_or_import_passphrase_rejected'),
        ('unknown format in import','unsupported_import_format'),
        ('the specified keychain could not be found','keychain_not_found'),
        ('the specified item already exists','identity_already_present')):
        if marker in message:return category
    return 'unclassified_failure'

def run(args):
    try:result=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
    except subprocess.TimeoutExpired:
        # TimeoutExpired normally includes argv, which can contain the import password.
        raise RuntimeError(Path(args[0]).name+' '+args[1]+' failed: operation_timed_out; review Keychain access locally') from None
    if result.returncode:
        # Commands may be handling key material. Do not echo arguments/output.
        raise RuntimeError(Path(args[0]).name+' '+args[1]+' failed: '+failure_category(result.stderr)+
                           ' (exit '+str(result.returncode)+'); review Keychain access locally')
    return result.stdout.decode()

def fingerprint(cert):
    value=run(['/usr/bin/openssl','x509','-in',str(cert),'-noout','-fingerprint','-sha1'])
    digest=value.strip().split('=')[-1].replace(':','').upper()
    if len(digest)!=40 or any(c not in '0123456789ABCDEF' for c in digest):raise ValueError('Invalid certificate fingerprint')
    return digest

def trust_and_pin(cert,keychain,pin,digest):
    # Self-signed certificates require trustRoot, constrained to per-user codeSign.
    run(['/usr/bin/security','add-trusted-cert','-r','trustRoot','-p','codeSign','-k',str(keychain),str(cert)])
    identities=run(['/usr/bin/security','find-identity','-v','-p','codesigning'])
    if digest not in identities:raise RuntimeError('New identity is not valid for code signing; pin not written')
    with open(pin,'x',opener=lambda path,flags:os.open(path,flags,0o600)) as handle:handle.write(digest+'\n')
    print('Local code-signing identity trusted and pinned: '+digest)

def resume_trust(support,expected):
    """Recover only an explicitly fingerprinted imported identity; never create a key."""
    expected=expected.upper()
    if len(expected)!=40 or any(c not in '0123456789ABCDEF' for c in expected):raise ValueError('Expected a 40-digit certificate fingerprint')
    support=Path(support);pin=support/'agent-signing-identity'
    if pin.exists():raise RuntimeError('Signing identity is already pinned; refusing replacement')
    lock=support/'.signing-provision-lock';lock.mkdir(mode=0o700)
    try:
        keychain=Path.home()/'Library/Keychains/login.keychain-db'
        public=run(['/usr/bin/security','find-certificate','-a','-c',NAME,'-p',str(keychain)])
        if public.count('-----BEGIN CERTIFICATE-----')!=1:raise RuntimeError('Expected exactly one imported signing certificate; trust unchanged')
        with tempfile.TemporaryDirectory(prefix='.signing-recovery-',dir=support) as tmp:
            cert=Path(tmp)/'public-cert.pem';cert.write_text(public)
            if fingerprint(cert)!=expected:raise RuntimeError('Imported certificate fingerprint changed; trust unchanged')
            subject=run(['/usr/bin/openssl','x509','-in',str(cert),'-noout','-subject','-issuer'])
            if subject.splitlines()!=['subject= /CN='+NAME,'issuer= /CN='+NAME]:raise RuntimeError('Unexpected certificate identity; trust unchanged')
            trust_and_pin(cert,keychain,pin,expected)
    finally:lock.rmdir()

def install(support):
    support=Path(support);support.mkdir(parents=True,exist_ok=True)
    pin=support/'agent-signing-identity'
    if pin.exists():raise RuntimeError('Signing identity is already pinned; refusing replacement')
    lock=support/'.signing-provision-lock';lock.mkdir(mode=0o700)
    try:
        keychain=Path.home()/'Library/Keychains/login.keychain-db'
        with tempfile.TemporaryDirectory(prefix='.signing-',dir=support) as tmp:
            root=Path(tmp);config=root/'cert.cnf';key=root/'key.pem';cert=root/'cert.pem';bundle=root/'identity.p12';passfile=root/'bundle-passphrase'
            config.write_text('[req]\nprompt=no\ndistinguished_name=subject\nx509_extensions=extensions\n[subject]\nCN='+NAME+'\n[extensions]\nbasicConstraints=critical,CA:false\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=critical,codeSigning\nsubjectKeyIdentifier=hash\n')
            run(['/usr/bin/openssl','req','-new','-x509','-newkey','rsa:3072','-nodes','-sha256','-days','3650','-config',str(config),'-keyout',str(key),'-out',str(cert)])
            key.chmod(0o600)
            digest=fingerprint(cert)
            # Empty PKCS12 passwords are incompatible with current macOS import.
            # Keep this transport-only password out of OpenSSL argv and all logs.
            passphrase=secrets.token_urlsafe(32)
            with open(passfile,'x',opener=lambda path,flags:os.open(path,flags,0o600)) as handle:handle.write(passphrase+'\n')
            run(['/usr/bin/openssl','pkcs12','-export','-inkey',str(key),'-in',str(cert),'-out',str(bundle),'-name',NAME,'-passout','file:'+str(passfile)])
            bundle.chmod(0o600)
            # Temporary password-protected bundle; key is imported non-extractable.
            # Only codesign is allowlisted; never use security import -A.
            run(['/usr/bin/security','import',str(bundle),'-k',str(keychain),'-f','pkcs12','-P',passphrase,'-x','-T','/usr/bin/codesign'])
            print('Imported signing certificate; resume interrupted trust with --resume-trust '+digest)
            trust_and_pin(cert,keychain,pin,digest)
    finally:lock.rmdir()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    operation=parser.add_mutually_exclusive_group()
    operation.add_argument('--install',action='store_true')
    operation.add_argument('--resume-trust',metavar='FINGERPRINT',help='Finish approved trust for an exact already imported certificate; creates no identity')
    args=parser.parse_args()
    if not args.install and not args.resume_trust:
        print('Plan: create one non-extractable login-keychain signing key; trust its certificate only for codeSign; pin it for existing builds. Photos authorization is not modified.')
        return
    old=os.umask(0o077)
    try:
        support=Path.home()/'Library/Application Support/BlackBoxCompanion'
        if args.resume_trust:resume_trust(support,args.resume_trust)
        else:install(support)
    finally:os.umask(old)

if __name__=='__main__':main()
