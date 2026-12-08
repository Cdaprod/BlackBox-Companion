#!/bin/bash
# One-time local checkout and encoder recovery; keep the original checkout,
# running Docker deployment, media databases and prior release intact.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
old="$(cd "$here/../.." && pwd)"
dest="$HOME/Projects/BlackBox-Companion"
prior="$HOME/Projects/handoff/.runtime/blackbox-companion"
runtime="$dest/.runtime"
base="/opt/homebrew/opt/python@3.13/bin/python3.13"
uv="$(command -v uv)"
label="dev.cdaprod.companion.perception"
domain="gui/$(id -u)"
plist="$HOME/Library/LaunchAgents/$label.plist"
logs="$HOME/Library/Application Support/BlackBoxCompanion/perception-logs"
[[ -x "$base" && -x "$uv" && -f "$plist" ]] || { echo "Missing prerequisites"; exit 2; }
[[ ! -e "$prior/.migration-lock" ]] || { echo "Previous migration is still active; no changes made."; exit 3; }
/bin/launchctl print "$domain" >/dev/null
# Reuse the verified 50-package lock, not the old dataless Python environment.
previous="$prior/releases/encoder.bVJ02Sft"
[[ -f "$previous/requirements.lock" && -f "$previous/service.json" ]] || { echo "Previous release missing; no changes made."; exit 2; }
if [[ -e "$dest" ]]; then
  echo "Destination already exists; refusing to overwrite your checkout."
  exit 2
fi
mkdir -p "$HOME/Projects"
stage="$(mktemp -d "$HOME/Projects/.companion-checkout.XXXXXXXX")"
head="$(git -C "$old" rev-parse HEAD)"
origin="$(git -C "$old" remote get-url origin)"
echo "Creating independent local Companion checkout."
# Copy Git history through the normal Git transport, not by moving the old repository.
git clone --no-local --branch main "$old" "$stage/checkout"
git -C "$stage/checkout" remote set-url origin "$origin"
[[ "$(git -C "$stage/checkout" rev-parse HEAD)" == "$head" ]] || { echo "Source HEAD changed; refusing."; exit 4; }
git -C "$old" diff --binary HEAD -- > "$stage/working.patch"
if [[ -s "$stage/working.patch" ]]; then
  git -C "$stage/checkout" apply --check "$stage/working.patch"
  git -C "$stage/checkout" apply "$stage/working.patch"
fi
# Only transfer the known untracked development files. Do not copy ignored
# credentials, media, build products or dataless environments.
"$base" - "$old" "$stage/checkout" <<'PY'
import subprocess,sys,shutil
from pathlib import Path
old,new=map(Path,sys.argv[1:])
allowed={
 "agents/apple/RequestAgentQuit.swift",
 "agents/perception/Install Perception Service.command",
 "agents/perception/Migrate Perception Runtime.command",
 "agents/perception/Relocate Companion.command",
}
files=subprocess.check_output(["git","-C",str(old),"ls-files","--others","--exclude-standard","-z"]).decode().split("\0")
unknown=[f for f in files if f and Path(f).name!=".DS_Store" and f not in allowed]
if unknown: raise SystemExit("Unexpected untracked development files; original checkout preserved: "+repr(unknown))
for name in files:
 if name in allowed:
  src=old/name; dst=new/name
  if src.is_symlink() or not src.is_file(): raise SystemExit("Unexpected file type: "+name)
  dst.parent.mkdir(parents=True,exist_ok=True)
  shutil.copy2(src,dst)
print("Uncommitted source changes preserved.")
PY
printf '\n/.runtime/\n.DS_Store\n' >> "$stage/checkout/.git/info/exclude"
git -C "$stage/checkout" check-ignore -q .runtime/probe
mv "$stage/checkout" "$dest"
# The final venv is built at its permanent absolute location.
mkdir -p "$runtime/releases" "$logs"
chmod 700 "$runtime" "$logs"
lock="$runtime/.migration-lock"
mkdir "$lock"
release="$(mktemp -d "$runtime/releases/encoder.XXXXXXXX")"
backup="$release/prior-launchagent.plist"
switched=0
cleanup(){
 status=$?
 trap - EXIT
 if [[ "$status" -ne 0 && "$switched" -eq 1 ]]; then
  echo "Encoder commissioning failed. Restoring prior service configuration."
  /bin/launchctl bootout "$domain/$label" 2>/dev/null || true
  cp "$backup" "$plist"
  /bin/launchctl bootstrap "$domain" "$plist" || true
 fi
 rmdir "$lock" || true
 exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cp "$previous/requirements.lock" "$release/requirements.lock"
cp "$previous/service.json" "$release/service.json"
chmod 600 "$release/service.json"
mkdir "$release/src"
cp "$dest/agents/perception/service.py" "$dest/agents/perception/embedding_provider.py" "$release/src/"
"$uv" venv --python "$base" "$release/venv"
"$uv" pip install --offline --no-deps --python "$release/venv/bin/python" -r "$release/requirements.lock"
"$uv" pip check --python "$release/venv/bin/python"
"$release/venv/bin/python" - "$release/requirements.lock" <<'PY'
import importlib.metadata as m,re,sys
expected=dict(x.strip().split("==",1) for x in open(sys.argv[1]) if x.strip())
actual={re.sub(r"[-_.]+","-",d.metadata["Name"]).lower():d.version for d in m.distributions()}
assert len(expected)==50 and all(actual.get(k)==v for k,v in expected.items())
import torch,transformers,sentence_transformers
assert torch.backends.mps.is_available()
print("All 50 exact package versions and MPS verified.")
PY
"$base" - "$plist" "$backup" "$release" "$label" "$logs" "$HOME" "$old" "$prior" <<'PY'
import sys,plistlib
from pathlib import Path
p,b,r,label,logs,home,old,prior=sys.argv[1:]
p,b,r=map(Path,(p,b,r))
raw=p.read_bytes(); d=plistlib.loads(raw)
program=Path(d["ProgramArguments"][0])
assert d["Label"]==label and (program.is_relative_to(Path(old)/".blackbox") or program.is_relative_to(Path(prior))),"Unexpected existing service; refusing."
b.write_bytes(raw)
d["ProgramArguments"]=[str(r/"venv/bin/python"),str(r/"src/service.py"),"--config",str(r/"service.json"),"--device","mps"]
d["WorkingDirectory"]=str(r)
d["EnvironmentVariables"]={**d.get("EnvironmentVariables",{}),"HOME":home,"HF_HOME":str(Path(home)/".cache/huggingface"),"HF_HUB_OFFLINE":"1","TRANSFORMERS_OFFLINE":"1","PYTHONUNBUFFERED":"1"}
d["StandardOutPath"]=str(Path(logs)/"projects-stdout.log")
d["StandardErrorPath"]=str(Path(logs)/"projects-stderr.log")
(r/"launchagent.plist").write_bytes(plistlib.dumps(d))
PY
/usr/bin/plutil -lint "$release/launchagent.plist"
switched=1
if /bin/launchctl print "$domain/$label" >/dev/null 2>&1; then
 /bin/launchctl bootout "$domain/$label"
fi
cp "$release/launchagent.plist" "$plist"
/bin/launchctl bootstrap "$domain" "$plist"
echo "Verifying authenticated model initialization and exact embedding space."
"$base" - "$release/service.json" <<'PY'
import json,sys,time,urllib.request,math
from pathlib import Path
cfg=json.loads(Path(sys.argv[1]).read_text())
headers={"Authorization":"Bearer "+cfg["token"],"Content-Type":"application/json"}
url="http://127.0.0.1:11436"
deadline=time.monotonic()+900
next_report=time.monotonic()
while True:
 try:
  with urllib.request.urlopen(urllib.request.Request(url+"/space",headers=headers),timeout=5) as res: space=json.load(res)
  break
 except OSError:
  if time.monotonic()>=deadline: raise SystemExit("Authenticated startup verification expired; check projects-stderr.log.")
  if time.monotonic()>=next_report:
   print("Encoder not yet listening; checking service initialization.",flush=True)
   next_report=time.monotonic()+30
  time.sleep(3)
expected={"model":"google/embeddinggemma-2","revision":"f9972ac22e696a105c482202646979e33e4b5a1e","dimensions":256,"runtime":"transformers:5.26.0:torch:2.15.0:mps:float32","normalization":"l2","modality":"shared_text_visual","prompt_version":"search-query-v1-media-unprefixed"}
assert space==expected,"Embedding-space signature mismatch"
req=urllib.request.Request(url+"/query",data=json.dumps({"query":"a recorded visual scene"}).encode(),headers=headers)
with urllib.request.urlopen(req,timeout=120) as res: result=json.load(res)
v=result["vectors"][0]
assert result["space"]==space and len(v)==256 and all(math.isfinite(x) for x in v) and abs(sum(x*x for x in v)-1)<0.001
print("Authenticated encoder and normalized 256-dimensional query verified.")
PY
switched=0
echo "Companion source and encoder installed under $dest."
echo "Old checkout, prior runtime and deployed Docker data retained."
# Existing bridge authenticates with its own existing configuration; no secret output.
docker="/Applications/Docker.app/Contents/Resources/bin/docker"
if [[ -x "$docker" ]]; then
 if "$docker" exec blackbox-companion-blackbox-bridge-1 python -c 'import os,json,urllib.request; req=urllib.request.Request(os.environ["PERCEPTION_URL"].rstrip("/")+"/space",headers={"Authorization":"Bearer "+os.environ["PERCEPTION_TOKEN"]}); r=urllib.request.urlopen(req,timeout=15); s=json.load(r); assert s["dimensions"]==256; print("Docker bridge to encoder: authenticated HTTP",r.status)'; then
  echo "Encoder transport restored. Semantic enrichment policy is already enabled."
 else
  echo "Local encoder verified; Docker bridge connectivity still needs diagnosis."
 fi
fi
echo "The existing deployment and Handoff registration still reference the original checkout; no automatic registration or Docker remount performed."
