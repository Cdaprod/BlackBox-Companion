#!/bin/bash
# Run once in the real macOS user session. Keep the existing catalog and model.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
handoff="$HOME/Projects/handoff"
runtime="$handoff/.runtime/blackbox-companion"
oldvenv="$repo/.blackbox/perception-venv"
oldconfig="$repo/.blackbox/perception-service.json"
base="/opt/homebrew/Cellar/python@3.13/3.13.1/Frameworks/Python.framework/Versions/3.13/bin/python3.13"
uv="$(command -v uv || true)"
label="dev.cdaprod.companion.perception"
domain="gui/$(/usr/bin/id -u)"
plist="$HOME/Library/LaunchAgents/$label.plist"
logs="$HOME/Library/Application Support/BlackBoxCompanion/perception-logs"
[[ -x "$base" && -n "$uv" && -r "$oldconfig" && -f "$plist" ]] || { echo "Missing existing runtime prerequisites; nothing switched." >&2; exit 2; }
[[ -d "$handoff/.git" && "$(git -C "$handoff" rev-parse --show-toplevel)" == "$handoff" ]] || { echo "Handoff checkout not found." >&2; exit 2; }
/bin/launchctl print "$domain" >/dev/null
if [[ -n "$(git -C "$handoff" ls-files -- .runtime/blackbox-companion)" ]]; then
  echo "Runtime destination contains tracked paths; refusing." >&2; exit 2
fi
# Local Git ignore: no changes to Handoff's tracked source or .gitignore.
if ! git -C "$handoff" check-ignore -q .runtime/blackbox-companion/probe; then
  printf '\n/.runtime/blackbox-companion/\n' >> "$handoff/.git/info/exclude"
fi
git -C "$handoff" check-ignore -q .runtime/blackbox-companion/probe
mkdir -p "$runtime/releases" "$logs"
chmod 700 "$runtime" "$logs"
lock="$runtime/.migration-lock"
mkdir "$lock" || { echo "Migration already active or lock needs review." >&2; exit 3; }
release="$(mktemp -d "$runtime/releases/encoder.XXXXXXXX")"
backup="$release/prior-launchagent.plist"
switched=0
cleanup(){
  status=$?
  trap - EXIT
  if [[ "$status" -ne 0 && "$switched" -eq 1 ]]; then
    echo "New service failed verification. Restoring previous LaunchAgent."
    /bin/launchctl bootout "$domain/$label" 2>/dev/null || true
    /bin/cp "$backup" "$plist"
    /bin/launchctl bootstrap "$domain" "$plist" || true
  fi
  /bin/rmdir "$lock" || true
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Read existing installed metadata, not the thousands of offloaded package files.
"$base" - "$oldvenv" "$release/requirements.lock" <<'PY'
from importlib.metadata import distributions
from pathlib import Path
import re,sys
old,out=sys.argv[1:]
pins={}
for d in distributions(path=[str(Path(old)/"lib/python3.13/site-packages")]):
    name=d.metadata.get("Name"); version=d.version
    if not name or not version or not re.fullmatch(r"[A-Za-z0-9_.-]+",name) or not re.fullmatch(r"[A-Za-z0-9_.+!\-]+",version):
        raise SystemExit("Unreadable or unsupported package metadata")
    key=re.sub(r"[-_.]+","-",name).lower()
    if key in pins and pins[key]!=version: raise SystemExit("Conflicting installed versions")
    pins[key]=version
assert len(pins)>=40 and pins.get("torch")=="2.15.0" and pins.get("transformers")=="5.26.0"
Path(out).write_text("".join(f"{k}=={v}\n" for k,v in sorted(pins.items())))
print("Captured",len(pins),"exact installed package versions.")
PY
mkdir "$release/src"
cp "$here/service.py" "$here/embedding_provider.py" "$release/src/"
cp "$oldconfig" "$release/service.json"
chmod 600 "$release/service.json"
"$uv" venv --python "$base" "$release/venv"
if ! "$uv" pip install --offline --no-deps --python "$release/venv/bin/python" -r "$release/requirements.lock"; then
  echo "Some exact package versions are absent from cache; fetching pinned packages only."
  "$uv" pip install --no-deps --python "$release/venv/bin/python" -r "$release/requirements.lock"
fi
"$uv" pip check --python "$release/venv/bin/python"
"$release/venv/bin/python" - "$release/requirements.lock" <<'PY'
import importlib.metadata as m, re,sys
expected=dict(x.strip().split("==",1) for x in open(sys.argv[1]) if x.strip())
actual={re.sub(r"[-_.]+","-",d.metadata["Name"]).lower():d.version for d in m.distributions()}
assert all(actual.get(k)==v for k,v in expected.items()),"Package version mismatch"
import torch,transformers,sentence_transformers
assert torch.backends.mps.is_available(),"MPS unavailable; refusing to change embedding runtime"
print("Exact dependency versions and MPS verified.")
PY
# Only replace our existing service, never another LaunchAgent.
"$base" - "$plist" "$backup" "$release" "$label" "$logs" "$HOME" "$oldvenv" <<'PY'
import sys,plistlib,os
from pathlib import Path
p,b,r,label,logs,home,old=sys.argv[1:]
p,b,r=map(Path,(p,b,r))
raw=p.read_bytes(); d=plistlib.loads(raw)
assert d["Label"]==label and d["ProgramArguments"][0]==str(Path(old)/"bin/python"),"Unexpected existing service; refusing replacement"
b.write_bytes(raw)
d["ProgramArguments"]=[str(r/"venv/bin/python"),str(r/"src/service.py"),"--config",str(r/"service.json"),"--device","mps"]
d["WorkingDirectory"]=str(r)
d["EnvironmentVariables"]={**d.get("EnvironmentVariables",{}),"HOME":home,"HF_HOME":str(Path(home)/".cache/huggingface"),"HF_HUB_OFFLINE":"1","TRANSFORMERS_OFFLINE":"1"}
d["StandardOutPath"]=str(Path(logs)/"migrated-stdout.log")
d["StandardErrorPath"]=str(Path(logs)/"migrated-stderr.log")
(r/"launchagent.plist").write_bytes(plistlib.dumps(d))
PY
/usr/bin/plutil -lint "$release/launchagent.plist"
switched=1
if /bin/launchctl print "$domain/$label" >/dev/null 2>&1; then
  /bin/launchctl bootout "$domain/$label"
fi
cp "$release/launchagent.plist" "$plist"
/bin/launchctl bootstrap "$domain" "$plist"
# Verify authenticated encoder space before accepting the migration.
"$base" - "$release/service.json" <<'PY'
import json,sys,time,urllib.request
from pathlib import Path
config=json.loads(Path(sys.argv[1]).read_text())
req=urllib.request.Request("http://127.0.0.1:11436/space",headers={"Authorization":"Bearer "+config["token"]})
for attempt in range(90):
    try:
        with urllib.request.urlopen(req,timeout=2) as res: space=json.load(res)
        break
    except OSError: time.sleep(2)
else: raise SystemExit("Encoder failed authenticated startup; inspect migrated stderr log.")
expected={"model":"google/embeddinggemma-2","revision":"f9972ac22e696a105c482202646979e33e4b5a1e","dimensions":256,"runtime":"transformers:5.26.0:torch:2.15.0:mps:float32","normalization":"l2","modality":"shared_text_visual","prompt_version":"search-query-v1-media-unprefixed"}
assert space==expected,"Embedding space differs from expected; refusing migration"
print("Authenticated encoder and original embedding space verified:",json.dumps(space))
PY
switched=0
echo "Perception runtime migrated to $release"
echo "Existing source, model cache and indexing databases preserved."
