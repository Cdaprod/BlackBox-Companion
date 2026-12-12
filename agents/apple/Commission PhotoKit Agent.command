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
source_candidate=""
expected_revision=""
if [[ $# -ne 0 ]]; then
    if [[ $# -ne 4 || "$1" != "--install-staged" || "$3" != "--revision" || ! "$4" =~ ^[0-9a-f]{40}$ ]]; then
        printf '%s\n' "Usage: $0 [--install-staged APP --revision FULL_SHA]" >&2
        exit 2
    fi
    source_candidate="$2"
    expected_revision="$4"
fi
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
if [[ -n "$source_candidate" ]]; then
    # A supplied checkpoint is immutable input, never cleanup/rollback storage.
    # Reject aliases and symlinks rather than resolving an untrusted path into
    # another project or allowing current dirty source to relabel this artifact.
    /usr/bin/python3 - "$support" "$source_candidate" "$expected_revision" <<'PY'
import os,plistlib,sys
from pathlib import Path
support=Path(sys.argv[1]).resolve(strict=True)
candidate=Path(sys.argv[2])
try:
    if (not candidate.is_absolute() or candidate != candidate.resolve(strict=True)
        or candidate.parent.parent != support or not candidate.parent.name.startswith('.agent-stage.')
        or candidate.parent.name == '.agent-stage.' or candidate.name != 'CompanionPhotosProbe.app'
        or candidate.parent.is_symlink() or any(p.is_symlink() for p in candidate.rglob('*'))
        or candidate.stat().st_uid != os.getuid()):
        raise ValueError('Invalid staged application path')
    info=plistlib.loads((candidate/'Contents/Info.plist').read_bytes())
    if (info.get('CFBundleIdentifier') != 'dev.cdaprod.companion.photosprobe'
        or info.get('CFBundleExecutable') != 'CompanionPhotosProbe'
        or info.get('CompanionSourceRevision') != sys.argv[3]
        or info.get('CompanionSourceDirty') is not False
        or not (candidate/'Contents/MacOS/CompanionPhotosProbe').is_file()):
        raise ValueError('Staged application identity or source revision does not match')
except (OSError,ValueError,TypeError,plistlib.InvalidFileException) as error:
    print('Staged admission denied: '+type(error).__name__,file=sys.stderr)
    sys.exit(2)
PY
    /usr/bin/codesign --verify --deep --strict "$source_candidate"
fi
stage="$(/usr/bin/mktemp -d "$support/.agent-stage.XXXXXXXX")"
candidate="$stage/CompanionPhotosProbe.app"
if [[ -n "$source_candidate" ]]; then
    printf '%s\n' "Verifying immutable staged replacement; no source rebuild."
    /usr/bin/ditto "$source_candidate" "$candidate"
else
    # Never compile over the installed executable.
    printf '%s\n' "Building and verifying replacement; existing agent stays available."
    /bin/bash "$script_dir/build.sh" --stage "$candidate"
fi
/usr/bin/codesign --verify --deep --strict "$candidate"
# A certificate-signed installation must retain its designated requirement.
# A changed ad-hoc hash may require Photos authorization again.
old_signature="$(/usr/bin/codesign -dv "$app" 2>&1)"
if printf '%s\n' "$old_signature" | /usr/bin/grep -qx 'Signature=adhoc'; then
    if [[ -n "$source_candidate" ]]; then
        printf '%s\n' "Staged cutover requires the installed certificate signing requirement." >&2
        exit 5
    fi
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
