#!/usr/bin/env bash
# User-initiated update in the real macOS login session.
set -euo pipefail
script_dir="$(cd "$(dirname "$0")" && pwd)"
repo_root="$(cd "$script_dir/../.." && pwd)"
support="$HOME/Library/Application Support/BlackBoxCompanion"
app="$support/CompanionPhotosProbe.app"
binary="$app/Contents/MacOS/CompanionPhotosProbe"
pairing="$support/apple-agent.json"
lock="$support/.agent-upgrade-lock"
if [[ ! -f "$pairing" || ! -f "$binary" ]]; then
    printf '%s\n' "Existing paired Companion Photos Agent not found; no pairing or permission changes made."
    exit 2
fi
if ! mkdir "$lock" 2>/dev/null; then
    printf '%s\n' "Another update is active (or its lock needs operator review): $lock"
    exit 3
fi
stage=""
backup=""
swapped=0
quit_requested=0
cleanup() {
    status=$?
    trap - EXIT
    if [[ "$status" -ne 0 && "$swapped" -eq 1 && -d "$backup" ]]; then
        printf '%s\n' "Update failed; restoring previous signed application."
        if [[ -d "$app" ]]; then /bin/mv "$app" "$stage/failed.app"; fi
       /bin/mv "$backup" "$app" && /usr/bin/open "$app" || true
    fi
    if [[ "$status" -ne 0 && "$quit_requested" -eq 1 && "$swapped" -eq 0 && -d "$app" ]]; then
        /usr/bin/open "$app" || true
    fi
    if [[ -n "$stage" && -d "$stage" ]]; then /bin/rm -rf "$stage"; fi
    /bin/rmdir "$lock" || true
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
stage="$(/usr/bin/mktemp -d "$support/.agent-stage.XXXXXXXX")"
candidate="$stage/CompanionPhotosProbe.app"
# Never compile over the installed executable.
printf '%s\n' "Building and verifying replacement; existing agent stays available."
/bin/bash "$script_dir/build.sh" --stage "$candidate"
/usr/bin/codesign --verify --deep --strict "$candidate"
# A certificate-signed installation must retain its designated requirement.
# A changed ad-hoc hash may require Photos authorization again.
old_signature="$(/usr/bin/codesign -dv "$app" 2>&1)"
if printf '%s\n' "$old_signature" | /usr/bin/grep -qx 'Signature=adhoc'; then
    printf '%s\n' "Previous build uses ad-hoc identity; check Photos access after relaunch."
else
    old_requirement="$(/usr/bin/codesign -d -r- "$app" 2>&1 | /usr/bin/sed -n 's/^designated => //p')"
    if [[ -z "$old_requirement" ]] || ! /usr/bin/codesign --verify -R="$old_requirement" "$candidate"; then
        printf '%s\n' "Replacement does not satisfy the installed signing requirement; refusing cutover." >&2
        exit 5
    fi
fi
if /usr/bin/cmp -s "$binary" "$candidate/Contents/MacOS/CompanionPhotosProbe" && /usr/bin/cmp -s "$app/Contents/Info.plist" "$candidate/Contents/Info.plist"; then
    printf '%s\n' "Installed agent is already current."
    printf '%s\n' "$script_dir/Commission PhotoKit Agent.command" > "$stage/helper-path"
   /bin/mv "$stage/helper-path" "$support/update-helper-path"
    /usr/bin/open "$app"
    exit 0
fi
printf '%s\n' "Requesting a normal application quit (never force-quitting)."
# Exact bundle path, not a process-name match. The app may defer or refuse.
/usr/bin/swift "$script_dir/RequestAgentQuit.swift" "$app"
quit_requested=1
if /usr/bin/pgrep -f "$binary" >/dev/null; then
    printf '%s\n' "A matching executable is still running; installed bundle unchanged."
    exit 4
fi
backup="$support/agent-backup-$(/bin/date +%Y%m%d-%H%M%S)-$$.app"
# Move the intact old bundle aside, then install the staged signed bundle.
/bin/mv "$app" "$backup"
swapped=1
/bin/mv "$candidate" "$app"
/usr/bin/codesign --verify --deep --strict "$app"
printf '%s\n' "$script_dir/Commission PhotoKit Agent.command" > "$stage/helper-path"
/bin/mv "$stage/helper-path" "$support/update-helper-path"
/usr/bin/open "$app"
swapped=0
printf '%s\n' "Installed and relaunched. Grant Photos access again only if macOS requests it." "Previous signed bundle: $backup"
