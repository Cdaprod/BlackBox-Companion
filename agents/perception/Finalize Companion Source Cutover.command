#!/bin/bash
# Operator-run final source-path cutover. Never print or publish local credentials.
set -euo pipefail
umask 077
root="$(cd "$(dirname "$0")/../.." && pwd)"
old="$HOME/Documents/Codex/2026-12-02/in-the-repo-cdaprod-blackbox-companion"
expected="$HOME/Projects/BlackBox-Companion"
[[ "$root" == "$expected" && -d "$old/.git" ]] || { echo "Unexpected checkout; refusing."; exit 2; }
docker="/Applications/Docker.app/Contents/Resources/bin/docker"
support="$HOME/Library/Application Support/BlackBoxCompanion"
receipt="$support/update-helper-path"
helper="$root/agents/apple/Commission PhotoKit Agent.command"
[[ -f "$receipt" && -f "$helper" ]] || { echo "Existing updater registration missing."; exit 2; }
[[ ! -e "$support/.agent-upgrade-lock" ]] || { echo "Native update is active; refusing."; exit 3; }
current="$(cat "$receipt")"
[[ "$current" == "$old/agents/apple/Commission PhotoKit Agent.command" || "$current" == "$helper" ]] || { echo "Unexpected updater receipt."; exit 2; }
cmp -s "$old/agents/apple/Commission PhotoKit Agent.command" "$helper" || { echo "Updater source differs; review before switching."; exit 2; }
for f in bridge/.env bridge/.env.qdrant .env.local; do
 git -C "$root" check-ignore -q "$f" || { echo "Configuration is not ignored: $f"; exit 2; }
 [[ ! -L "$root/$f" && ! -L "$old/$f" ]] || { echo "Unexpected symlink: $f"; exit 2; }
 if [[ -f "$old/$f" ]]; then
   if [[ -e "$root/$f" ]]; then
     cmp -s "$old/$f" "$root/$f" || { echo "Existing configuration differs: $f"; exit 2; }
   else
     /usr/bin/install -m 600 "$old/$f" "$root/$f"
   fi
   chmod 600 "$root/$f"
 fi
done
[[ -f "$root/bridge/.env" ]] || { echo "Bridge environment absent."; exit 2; }
mkdir -p "$root/.runtime"
git -C "$root" check-ignore -q .runtime/probe
stage="$(mktemp -d "$root/.runtime/source-cutover.XXXXXXXX")"
# Only Caddy is recreated; bridge, encoder, Qdrant and Ollama stay running.
newcompose=("$docker" compose -p blackbox-companion --project-directory "$root/bridge" --env-file "$root/bridge/.env" -f "$root/bridge/compose.yaml")
oldcompose=("$docker" compose -p blackbox-companion --project-directory "$old/bridge" --env-file "$old/bridge/.env" -f "$old/bridge/compose.yaml")
name=blackbox-companion-caddy-1
# Compare resolved Compose configurations in memory, never logging secrets.
python3 - "$docker" "$old" "$root" <<'PY'
import json,sys,subprocess
docker,old,new=sys.argv[1:]
def read_config(root):
    argv=[docker,'compose','-p','blackbox-companion','--project-directory',root+'/bridge',
          '--env-file',root+'/bridge/.env','-f',root+'/bridge/compose.yaml','config','--format','json']
    result=subprocess.run(argv,capture_output=True,check=False)
    if result.returncode: raise SystemExit('Compose config validation failed; no service changed.')
    return json.loads(result.stdout)['services']['caddy']
a,b=read_config(old),read_config(new)
def normalize(v):
    if isinstance(v,str): return v.replace(new,old)
    if isinstance(v,list): return [normalize(x) for x in v]
    if isinstance(v,dict): return {k:normalize(x) for k,x in v.items()}
    return v
assert a==normalize(b),"Resolved Caddy configuration changed beyond source paths"
current=json.loads(subprocess.check_output([docker,'inspect','blackbox-companion-caddy-1']))[0]
assert current['Config']['Labels']['com.docker.compose.project']=='blackbox-companion'
mounts={m['Destination']:m for m in current['Mounts']}
for dst,volume in [('/data','blackbox-companion_caddy-data'),('/config','blackbox-companion_caddy-config')]:
    assert mounts[dst]['Type']=='volume' and mounts[dst]['Name']==volume
assert mounts['/etc/caddy/Caddyfile']['Source'] in [old+'/bridge/Caddyfile',new+'/bridge/Caddyfile']
assert mounts['/srv/dashboard/blackbox-portable-dashboard.html']['Source'] in [old+'/blackbox-portable-dashboard.html',new+'/blackbox-portable-dashboard.html']
# Compare live environment values for keys that Compose explicitly configures.
live=dict(e.split('=',1) for e in current['Config']['Env'] if '=' in e)
assert all(live.get(k)==str(v) for k,v in b.get('environment',{}).items() if v is not None), 'Live Caddy environment differs; refusing cutover'
print("Resolved Caddy configuration and existing TLS/config volumes verified.")
PY
"$docker" exec "$name" sha256sum /data/caddy/pki/authorities/local/root.crt > "$stage/ca.before"
"$docker" inspect --format '{{.Id}}' blackbox-companion-blackbox-bridge-1 > "$stage/bridge.before"
"$docker" inspect --format '{{.Id}}' blackbox-companion-qdrant-1 > "$stage/qdrant.before"
changed=0
cleanup(){
 status=$?
 trap - EXIT
 if [[ "$status" -ne 0 && "$changed" -eq 1 ]]; then
   echo "Caddy verification failed; attempting prior source configuration."
   "${oldcompose[@]}" up -d --no-deps --no-build --pull never --force-recreate caddy || true
 fi
 exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
changed=1
"${newcompose[@]}" up -d --no-deps --no-build --pull never --force-recreate caddy
"$docker" exec "$name" caddy validate --config /etc/caddy/Caddyfile
"$docker" exec "$name" sha256sum /data/caddy/pki/authorities/local/root.crt > "$stage/ca.after"
cmp -s "$stage/ca.before" "$stage/ca.after"
"$docker" inspect --format '{{.Id}}' blackbox-companion-blackbox-bridge-1 > "$stage/bridge.after"
"$docker" inspect --format '{{.Id}}' blackbox-companion-qdrant-1 > "$stage/qdrant.after"
cmp -s "$stage/bridge.before" "$stage/bridge.after"
cmp -s "$stage/qdrant.before" "$stage/qdrant.after"
"$docker" exec "$name" sha256sum /srv/dashboard/blackbox-portable-dashboard.html > "$stage/dashboard"
[[ "$(awk '{print $1}' "$stage/dashboard")" == "$(shasum -a 256 "$root/blackbox-portable-dashboard.html" | awk '{print $1}')" ]]
"$docker" inspect --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}' "$name" > "$stage/mounts"
grep -Fx "$root/bridge/Caddyfile /etc/caddy/Caddyfile" "$stage/mounts" >/dev/null
grep -Fx "$root/blackbox-portable-dashboard.html /srv/dashboard/blackbox-portable-dashboard.html" "$stage/mounts" >/dev/null
# Confirm HTTPS through the existing local trust root without changing trust settings.
"$docker" cp "$name:/data/caddy/pki/authorities/local/root.crt" "$stage/root.crt" >/dev/null
address="$("$docker" exec "$name" /bin/sh -c 'printf "%s" "${COMPANION_ADDRESS:-cda-macbook.local:8443}"')"
host="${address%:*}"
port="${address##*:}"
[[ "$port" == 8443 && "$host" =~ ^[A-Za-z0-9.-]+$ ]]
curl --fail --silent --show-error --max-time 15 --cacert "$stage/root.crt" --resolve "$host:$port:127.0.0.1" "https://$host:$port/" -o "$stage/dashboard.served"
cmp -s "$stage/dashboard.served" "$root/blackbox-portable-dashboard.html"
changed=0
echo "Caddy source mounts and HTTPS verified. Bridge, Qdrant and TLS root unchanged."
# Repoint only the existing updater receipt, not the signed or running Photos app.
if [[ -e "$support/.agent-upgrade-lock" ]]; then
 echo "Native updater became active; receipt unchanged."; exit 3
fi
chmod u+x "$helper"
cp -p "$receipt" "$stage/previous-update-helper-path"
tmp="$(mktemp "$support/.update-helper-path.XXXXXXXX")"
printf '%s\n' "$helper" > "$tmp"
mv "$tmp" "$receipt"
[[ "$(cat "$receipt")" == "$helper" && -x "$helper" ]]
echo "Swift update helper registered at canonical checkout; no app restart or Photos permission change."
echo "Source cutover complete. Other existing containers were intentionally not recreated."
