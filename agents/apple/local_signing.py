"""Provision one local code-signing identity; default is a read-only plan.

Run --install only with owner approval for user-keychain code-signing trust.
Never alters TCC, Photos permissions, the installed application or pairing.
"""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

NAME='BlackBox Companion Local Signing'

def run(args):
    result=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
    if result.returncode:
        # Commands may be handling key material. Do not echo arguments/output.
        raise RuntimeError(Path(args[0]).name+' '+args[1]+' failed; review Keychain access locally')
    return result.stdout.decode()

def fingerprint(cert):
    value=run(['/usr/bin/openssl','x509','-in',str(cert),'-noout','-fingerprint','-sha1'])
    digest=value.strip().split('=')[-1].replace(':','').upper()
    if len(digest)!=40 or any(c not in '0123456789ABCDEF' for c in digest):raise ValueError('Invalid certificate fingerprint')
    return digest

def install(support):
    support=Path(support);support.mkdir(parents=True,exist_ok=True)
    pin=support/'agent-signing-identity'
    if pin.exists():raise RuntimeError('Signing identity is already pinned; refusing replacement')
    lock=support/'.signing-provision-lock';lock.mkdir(mode=0o700)
    try:
        keychain=Path.home()/'Library/Keychains/login.keychain-db'
        with tempfile.TemporaryDirectory(prefix='.signing-',dir=support) as tmp:
            root=Path(tmp);config=root/'cert.cnf';key=root/'key.pem';cert=root/'cert.pem';bundle=root/'identity.p12'
            config.write_text('[req]\nprompt=no\ndistinguished_name=subject\nx509_extensions=extensions\n[subject]\nCN='+NAME+'\n[extensions]\nbasicConstraints=critical,CA:false\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=critical,codeSigning\nsubjectKeyIdentifier=hash\n')
            run(['/usr/bin/openssl','req','-new','-x509','-newkey','rsa:3072','-nodes','-sha256','-days','3650','-config',str(config),'-keyout',str(key),'-out',str(cert)])
            key.chmod(0o600)
            digest=fingerprint(cert)
            run(['/usr/bin/openssl','pkcs12','-export','-inkey',str(key),'-in',str(cert),'-out',str(bundle),'-name',NAME,'-passout','pass:'])
            bundle.chmod(0o600)
            # Empty temporary bundle passphrase; key is imported non-extractable.
            # Only codesign is allowlisted; never use security import -A.
            run(['/usr/bin/security','import',str(bundle),'-k',str(keychain),'-f','pkcs12','-P','','-x','-T','/usr/bin/codesign'])
            run(['/usr/bin/security','add-trusted-cert','-r','trustAsRoot','-p','codeSign','-k',str(keychain),str(cert)])
            identities=run(['/usr/bin/security','find-identity','-v','-p','codesigning'])
            if digest not in identities:raise RuntimeError('New identity is not valid for code signing; pin not written')
            # Exclusive creation; never overwrite another session's pin.
            with pin.open('x') as f:f.write(digest+'\n')
            pin.chmod(0o600)
            print('Local code-signing identity installed and pinned: '+digest)
    finally:lock.rmdir()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install',action='store_true')
    args=parser.parse_args()
    if not args.install:
        print('Plan: create one non-extractable login-keychain signing key; trust its certificate only for codeSign; pin it for existing builds. Photos authorization is not modified.')
        return
    old=os.umask(0o077)
    try:install(Path.home()/'Library/Application Support/BlackBoxCompanion')
    finally:os.umask(old)

if __name__=='__main__':main()
