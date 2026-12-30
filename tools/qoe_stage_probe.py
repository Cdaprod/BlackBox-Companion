"""Build and run the local-only PhotoKit reference probe without installing it."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--input',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    parent=a.input.parent.resolve()
    if (a.output.parent.resolve()!=parent or parent.stat().st_mode & 0o077
            or a.output.exists() or not a.input.is_file() or a.input.is_symlink()):
        raise SystemExit('Use a private directory and a new output file')
    candidates=json.loads(a.input.read_text())
    if not isinstance(candidates,list) or len(candidates)>12 or a.input.stat().st_size>=65536:
        raise SystemExit('Invalid candidate list')
    root=Path(__file__).resolve().parents[1]
    identity_file=Path.home()/'Library/Application Support/BlackBoxCompanion/agent-signing-identity'
    if not identity_file.is_file():
        raise SystemExit('Pinned agent signing identity required')
    identity=identity_file.read_text().strip().upper()
    if not re.fullmatch('[0-9A-F]{40}',identity):
        raise SystemExit('Invalid pinned signing identity')
    identities=subprocess.check_output(['/usr/bin/security','find-identity','-v','-p','codesigning'],text=True)
    if not any(len(parts)>1 and parts[1]==identity for parts in map(str.split,identities.splitlines())):
        raise SystemExit('Pinned signing identity unavailable')
    with tempfile.TemporaryDirectory(prefix='bb-qoe-probe-build-') as tmp:
        stage=Path(tmp);scratch=stage/'build'
        subprocess.run(['swift','build','--package-path',str(root/'agents/apple'),
            '--scratch-path',str(scratch),'-Xswiftc','-DCOMPANION_QOE_REFERENCE_PROBE'],
            check=True,stdout=subprocess.DEVNULL)
        app=stage/'CompanionPhotosProbe.app';exe=app/'Contents/MacOS/CompanionPhotosProbe'
        exe.parent.mkdir(parents=True)
        shutil.copy2(scratch/'debug/CompanionPhotosProbe',exe)
        plist=dict(CFBundleExecutable='CompanionPhotosProbe',
            CFBundleIdentifier='dev.cdaprod.companion.photosprobe',CFBundleName='Companion Photos Probe',
            CFBundlePackageType='APPL',CFBundleVersion='10',CompanionQoEProbe=True,
            NSPhotoLibraryUsageDescription='Companion catalogs authorized photo and video references.',
            NSPrincipalClass='NSApplication',LSMinimumSystemVersion='15.0')
        (app/'Contents/Info.plist').write_bytes(plistlib.dumps(plist))
        subprocess.run(['/usr/bin/codesign','--force','--sign',identity,str(app)],check=True,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(app)],check=True)
        subprocess.run(['open','-n','-W','-g','-a',str(app),'--args',str(a.input.resolve()),
            str(a.output.resolve())],check=True,timeout=240)
    if not a.output.is_file():
        raise SystemExit('Probe did not produce output; check existing Photos authorization')
    print(json.dumps({'observations':len(json.loads(a.output.read_text()))}))


if __name__=='__main__':main()
