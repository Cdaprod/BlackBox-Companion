#!/bin/zsh
set -eu
cd -- "${0:A:h}"
exec python3 - "$PWD" "$@" <<'PY'
import os, socket, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlsplit

root=Path(sys.argv[1])
app=Path.home()/'Library/Application Support/BlackBoxCompanion/CompanionPhotosProbe.app'
origin='https://cda-macbook.local:8443'
env=root/'bridge/.env'
if env.exists():
    for line in env.read_text().splitlines():
        key,sep,value=line.partition('=')
        if sep and key.strip()=='COMPANION_ORIGIN':origin=value.strip().strip('\"\'')
url=urlsplit(origin)
if (url.scheme!='https' or not url.hostname or url.username or url.password
        or url.query or url.fragment or url.path not in ('','/')):
    raise SystemExit('Invalid Companion website origin; see docs/USING-COMPANION.md.')
if not app.is_dir():raise SystemExit('Installed Mac agent missing; see docs/USING-COMPANION.md.')
if '--check' in sys.argv[2:]:
    print('Installed Mac agent found. Website: '+origin)
    raise SystemExit(0)

def run(args,**kwargs):
    kwargs.setdefault('timeout',10)
    return subprocess.run(args,**kwargs)
quiet={'stdout':subprocess.DEVNULL,'stderr':subprocess.DEVNULL}
def docker_ready():
    try:return run(['docker','info'],**quiet).returncode==0
    except (OSError,subprocess.TimeoutExpired):return False
if not docker_ready():
    run(['/usr/bin/open','-a','Docker'],check=True)
    deadline=time.monotonic()+60
    while not docker_ready():
        if time.monotonic()>=deadline:raise SystemExit('Docker is not ready. Open Docker, then run this launcher again.')
        time.sleep(1)
# Start existing Companion containers, preserving their exact installed images,
# configuration and volumes. Never run model-init jobs or recreate services.
services={'blackbox-bridge','qdrant','query-ollama','ollama','caddy','chatgpt-tunnel'}
result=run(['docker','ps','-a','--filter','label=com.docker.compose.project=blackbox-companion',
    '--format','{{.Names}}\t{{.Label "com.docker.compose.service"}}\t{{.State}}'],capture_output=True,text=True,check=True)
stopped=[]
for line in result.stdout.splitlines():
    name,service,state=line.split('\t')
    if service in services and state!='running':stopped.append(name)
if stopped:run(['docker','start',*stopped],check=True,timeout=60)
domain='gui/'+str(os.getuid())
plist=Path.home()/'Library/LaunchAgents/dev.cdaprod.companion.perception.plist'
if run(['launchctl','print',domain+'/dev.cdaprod.companion.perception'],**quiet).returncode and plist.exists():
    run(['launchctl','bootstrap',domain,str(plist)],check=True)
deadline=time.monotonic()+60
while True:
    try:
        with socket.create_connection(('127.0.0.1',8795),timeout=2):break
    except OSError:
        if time.monotonic()>=deadline:raise SystemExit('Companion engine is not ready. See docs/USING-COMPANION.md.')
        time.sleep(1)
run(['/usr/bin/open',str(app)],check=True)
run(['/usr/bin/open',origin],check=True)
print('Companion opened. Keep the Mac agent running for automatic Photos work.')
PY
