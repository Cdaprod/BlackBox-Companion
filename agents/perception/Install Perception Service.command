#!/bin/bash
# User-session install of the existing local perception encoder. No model download,
# no database changes, no credential display, no Photos permission changes.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
python="$root/.blackbox/perception-venv/bin/python"
config="$root/.blackbox/perception-service.json"
service="$here/service.py"
label="dev.cdaprod.companion.perception"
domain="gui/$(/usr/bin/id -u)"
agentdir="$HOME/Library/LaunchAgents"
support="$HOME/Library/Application Support/BlackBoxCompanion"
plist="$agentdir/$label.plist"
if [[ ! -x "$python" || ! -r "$config" || ! -r "$service" ]]; then
  echo "Existing encoder environment, configuration or source is unavailable; no changes made." >&2
  exit 2
fi
if ! /bin/launchctl print "$domain" >/dev/null 2>&1; then
  echo "No macOS GUI login domain. Run this in your logged-in Mac session." >&2
  exit 3
fi
mkdir -p "$agentdir" "$support/perception-logs"
chmod 700 "$support/perception-logs"
# A private, non-secret plist; credentials remain inside the existing config file.
"$python" - "$plist" "$label" "$python" "$service" "$config" "$root" "$support/perception-logs" <<'PY'
import os, plistlib, sys, tempfile
from pathlib import Path
dest,label,python,service,config,root,logs=sys.argv[1:]
p=Path(dest)
data=plistlib.dumps({
  "Label":label,
  "ProgramArguments":[python,service,"--config",config],
  "WorkingDirectory":root,
  "RunAtLoad":True,
  "KeepAlive":True,
  "ThrottleInterval":30,
  "ProcessType":"Background",
  "EnvironmentVariables":{"HOME":os.path.expanduser("~"),"PATH":"/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin","PYTHONUNBUFFERED":"1"},
  "StandardOutPath":str(Path(logs)/"stdout.log"),
  "StandardErrorPath":str(Path(logs)/"stderr.log"),
},sort_keys=True)
if p.exists():
    if p.read_bytes()!=data:
        raise SystemExit("Existing LaunchAgent differs; refusing to overwrite it.")
else:
    fd,tmp=tempfile.mkstemp(prefix=".companion-perception-",dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f: f.write(data)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
PY
/usr/bin/plutil -lint "$plist"
if /bin/launchctl print "$domain/$label" >/dev/null 2>&1; then
    echo "Encoder LaunchAgent already registered; preserving its running process."
else
    /bin/launchctl bootstrap "$domain" "$plist"
    echo "Encoder registered with launchd."
fi
"$python" - <<'PY'
import socket,time
for i in range(15):
    try:
        with socket.create_connection(("127.0.0.1",11436),timeout=1):
            print("Local perception listener reachable on port 11436.")
            break
    except OSError:
        time.sleep(1)
else:
    print("Listener not yet reachable. Inspect the service stderr log and launchd state.")
    raise SystemExit(4)
PY
echo "Perception service registered for automatic startup and restart."
echo "Bridge connectivity and semantic inference still require verification."
