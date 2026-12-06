#!/usr/bin/env bash
# Finder-only upgrade in the real macOS login session. Never run under
# Handoff's isolated process HOME. Keep the existing pairing and Photos grant.
set -euo pipefail

script_dir="$(cd "$(dirname "$0")" && pwd)"
repo_root="$(cd "$script_dir/../.." && pwd)"
support="$HOME/Library/Application Support/BlackBoxCompanion"
app="$support/CompanionPhotosProbe.app"
binary="$app/Contents/MacOS/CompanionPhotosProbe"
pairing="$support/apple-agent.json"

if [[ ! -f "$pairing" || ! -f "$binary" ]]; then
    printf '%s\n' "Existing paired Companion Photos Agent not found." \
      "The safe upgrade helper does not create a pairing or Photos authorization."
    exit 2
fi

if /usr/bin/pgrep -f "$binary" >/dev/null; then
    printf '%s\n' "Companion Library Agent is still running." \
      "Quit it from macOS first to protect ongoing PhotoKit work." \
      "Then double-click this helper again."
    exit 3
fi

backup="$support/agent-backup-before-photokit-v07"
if [[ ! -d "$backup" ]]; then
    /usr/bin/ditto "$app" "$backup"
fi

restore() {
    status=$?
    if [[ "$status" -ne 0 ]]; then
        printf 'Upgrade failed (%s); restoring prior signed app bundle.\n' "$status"
        /usr/bin/ditto "$backup" "$app" || true
    fi
}
trap restore EXIT

cd "$repo_root"
/bin/bash agents/apple/build.sh

if [[ ! -f "$binary" ]]; then
    printf '%s\n' "Install did not produce the native executable."
    exit 4
fi

printf '%s\n' "PhotoKit agent build and code-signing checks passed." \
  "Launching the existing paired app. Grant Photos access again only if requested."
/usr/bin/open "$app"
printf '%s\n' "Installed. Refresh Assets in BlackBox Companion for local PhotoKit posters."
