#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd "$(dirname "$0")/../.." && pwd)"
agent_root="$HOME/Library/Application Support/BlackBoxCompanion"
swift build --package-path "$repo_root/agents/apple" --scratch-path "$agent_root/build"
app_path="$agent_root/CompanionPhotosProbe.app"
mkdir -p "$app_path/Contents/MacOS"
cp "$agent_root/build/debug/CompanionPhotosProbe" "$app_path/Contents/MacOS/CompanionPhotosProbe"
python3 - "$app_path/Contents/Info.plist" <<'PY'
import plistlib,sys
from pathlib import Path
Path(sys.argv[1]).write_bytes(plistlib.dumps({'CFBundleExecutable':'CompanionPhotosProbe','CFBundleIdentifier':'dev.cdaprod.companion.photosprobe','CFBundleName':'Companion Photos Probe','CFBundlePackageType':'APPL','CFBundleVersion':'6','NSPhotoLibraryUsageDescription':'Companion catalogs authorized photo and video references and samples provider-managed video previews without exporting originals.','NSPrincipalClass':'NSApplication','LSMinimumSystemVersion':'15.0'}))
PY
/usr/libexec/PlistBuddy -c "Print :NSPhotoLibraryUsageDescription" "$app_path/Contents/Info.plist" >/dev/null
/usr/bin/xattr -dr com.apple.FinderInfo "$app_path" 2>/dev/null || true
/usr/bin/xattr -dr com.apple.ResourceFork "$app_path" 2>/dev/null || true
codesign --force --sign - "$app_path"
codesign --verify --deep --strict "$app_path"
printf 'Built: %s\n' "$app_path"
