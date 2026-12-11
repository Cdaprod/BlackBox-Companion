#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd "$(dirname "$0")/../.." && pwd)"
agent_root="$HOME/Library/Application Support/BlackBoxCompanion"
app_path="$agent_root/CompanionPhotosProbe.app"
installed_app="$app_path"
if [[ $# -ne 0 ]]; then
    [[ $# -eq 2 && "$1" == "--stage" && "$2" == "$agent_root"/.agent-stage.*/CompanionPhotosProbe.app && ! -e "$2" ]] || { echo "Invalid staging destination" >&2; exit 2; }
    app_path="$2"
fi
# Pin a certificate fingerprint locally for repeatable application identity.
# Never silently fall back when a configured identity is unavailable.
identity_file="$agent_root/agent-signing-identity"
signing_identity="-"
if [[ -e "$identity_file" ]]; then
    signing_identity="$(/bin/cat "$identity_file")"
    if [[ ! "$signing_identity" =~ ^[[:xdigit:]]{40}$ ]]; then
        printf '%s\n' "Invalid agent-signing-identity: expected a 40-digit certificate fingerprint." >&2
        exit 2
    fi
    signing_identity="$(printf '%s' "$signing_identity" | /usr/bin/tr '[:lower:]' '[:upper:]')"
    identities="$(/usr/bin/security find-identity -v -p codesigning)"
    if ! printf '%s\n' "$identities" | /usr/bin/awk -v fingerprint="$signing_identity" '$2 == fingerprint { found=1 } END { exit !found }'; then
        printf '%s\n' "Pinned code-signing identity unavailable; installed agent left unchanged." >&2
        exit 2
    fi
elif [[ -d "$installed_app" ]]; then
    existing_signature="$(/usr/bin/codesign -dv "$installed_app" 2>&1)" || exit 2
    if ! printf '%s\n' "$existing_signature" | /usr/bin/grep -qx 'Signature=adhoc'; then
        printf '%s\n' "Existing agent is certificate-signed. Pin its signing identity before rebuilding." >&2
        exit 2
    fi
fi
if [[ "$signing_identity" == "-" ]]; then
    printf '%s\n' "Ad-hoc signing: a changed build may require the owner to grant Photos access again." >&2
fi
# Probe public symbols in the selected macOS SDK, without accessing Photos.
# A plain SwiftPM build remains compatible and uses the unsupported fallback.
sdk_path="$(xcrun --sdk macosx --show-sdk-path)"
if swiftc -typecheck -sdk "$sdk_path" "$repo_root/agents/apple/SDKChecks/ExtendedMetadata.swift" >/dev/null 2>&1; then
    printf 'PhotoKit extended metadata: SDK symbols available (runtime availability still required)\n'
    swift build --package-path "$repo_root/agents/apple" --scratch-path "$agent_root/build" -Xswiftc -DCOMPANION_PHOTOS_EXTENDED_METADATA
else
    printf 'PhotoKit extended metadata: SDK symbols unavailable; using read-only compatibility fallback\n'
    swift build --package-path "$repo_root/agents/apple" --scratch-path "$agent_root/build"
fi
# Report mutation symbol availability only; never define COMPANION_PHOTOS_METADATA_MUTATION.
if swiftc -typecheck -sdk "$sdk_path" "$repo_root/agents/apple/SDKChecks/MetadataMutation.swift" >/dev/null 2>&1; then
    printf 'PhotoKit mutation API symbols available; execution remains disabled\n'
else
    printf 'PhotoKit mutation API symbols unavailable; execution remains disabled\n'
fi
mkdir -p "$app_path/Contents/MacOS"
cp "$agent_root/build/debug/CompanionPhotosProbe" "$app_path/Contents/MacOS/CompanionPhotosProbe"
source_revision="$(git -C "$repo_root" rev-parse HEAD)"
source_dirty="$(git -C "$repo_root" status --porcelain --untracked-files=no)"
python3 - "$app_path/Contents/Info.plist" "$source_revision" "$source_dirty" <<'PY'
import plistlib,sys
from pathlib import Path
Path(sys.argv[1]).write_bytes(plistlib.dumps({'CFBundleExecutable':'CompanionPhotosProbe','CFBundleIdentifier':'dev.cdaprod.companion.photosprobe','CFBundleName':'Companion Photos Probe','CFBundlePackageType':'APPL','CFBundleVersion':'10','CompanionSourceRevision':sys.argv[2],'CompanionSourceDirty':bool(sys.argv[3]),'NSPhotoLibraryUsageDescription':'Companion catalogs authorized photo and video references, reads explicitly selected asset metadata, and reviews media without exporting originals.','NSSpeechRecognitionUsageDescription':'Companion recognizes selected speech locally, only with your permission; cloud speech fallback is disabled.','NSPrincipalClass':'NSApplication','LSMinimumSystemVersion':'15.0'}))
PY
/usr/libexec/PlistBuddy -c "Print :NSPhotoLibraryUsageDescription" "$app_path/Contents/Info.plist" >/dev/null
/usr/bin/xattr -dr com.apple.FinderInfo "$app_path" 2>/dev/null || true
/usr/bin/xattr -dr com.apple.ResourceFork "$app_path" 2>/dev/null || true
/usr/bin/codesign --force --sign "$signing_identity" "$app_path"
codesign --verify --deep --strict "$app_path"
printf 'Built: %s\n' "$app_path"
