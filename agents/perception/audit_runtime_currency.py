"""Read-only stable runtime currency audit; never installs, pulls or restarts.

Run before commissioning a candidate. Any stale or unverified dependency is
reported, not silently upgraded. The existing model checkpoint and numerical
qualification remain separate requirements from runtime currency.
"""
import importlib.metadata as metadata
import json
import re
import urllib.request
from datetime import datetime,timezone
from benchmark_mvge import SITE,bridge

PACKAGES=('mlx','mlx-vlm','transformers')
def fetch(url):
    request=urllib.request.Request(url,headers={'User-Agent':'BlackBox-Companion-runtime-audit','Accept':'application/json'})
    with urllib.request.urlopen(request,timeout=12) as response:return json.load(response)
def stable_version(v):
    if not isinstance(v,str) or not re.fullmatch(r'v?\d+\.\d+\.\d+',v):raise ValueError('Unsupported stable release format')
    return tuple(map(int,v.removeprefix('v').split('.')))
def latest_pypi(package):
    releases=fetch('https://pypi.org/pypi/'+package+'/json')['releases']
    versions=[v for v,files in releases.items() if re.fullmatch(r'\d+\.\d+\.\d+',v)
              and any(not f.get('yanked',False) for f in files)]
    return max(versions,key=stable_version)
def latest_ollama():
    release=fetch('https://api.github.com/repos/ollama/ollama/releases/latest')
    if release.get('draft') or release.get('prerelease'):raise ValueError('Stable release unavailable')
    version=release['tag_name'].removeprefix('v');stable_version(version)
    return version
def compare(installed,latest):
    a,b=stable_version(installed),stable_version(latest)
    return 'current' if a==b else 'upgrade_candidate' if a<b else 'ahead_unqualified'
def main():
    installed={d.metadata['Name'].lower().replace('_','-'):d.version for d in metadata.distributions(path=[str(SITE)])}
    checks=[]
    for name in PACKAGES:
        local=installed.get(name)
        try:
            latest=latest_pypi(name);checks.append({'runtime':name,'installed':local,'latest_stable':latest,'status':compare(local,latest)})
        except Exception as error:checks.append({'runtime':name,'installed':local,'status':'unverified','error_type':type(error).__name__})
    try:latest=latest_ollama()
    except Exception:latest=None
    for target in ('host','container'):
        local=None
        try:
            if target=='host':local=fetch('http://127.0.0.1:11434/api/version')['version']
            else:local=bridge("""import os,json,urllib.request
print(json.dumps(json.load(urllib.request.urlopen(os.environ['OLLAMA_URL'].rstrip('/')+'/api/version',timeout=5))))""")['version']
            checks.append({'runtime':'ollama-'+target,'installed':local,'latest_stable':latest,'status':compare(local,latest)})
        except Exception as error:checks.append({'runtime':'ollama-'+target,'installed':local,'latest_stable':latest,'status':'unverified','error_type':type(error).__name__})
    print(json.dumps({'checked_at':datetime.now(timezone.utc).isoformat(),'policy':'latest-stable-qualified','checks':checks},indent=2),flush=True)
    return 0 if all(c['status']=='current' for c in checks) else 2
if __name__=='__main__':raise SystemExit(main())
