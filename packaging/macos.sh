#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
app=dist/DeskRelay.app
pkg="artifacts/DeskRelay-macOS-$(uname -m).pkg"
mkdir -p artifacts
plutil -replace CFBundleIdentifier -string io.deskrelay.desktop "$app/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string 2.0.0 "$app/Contents/Info.plist"
plutil -replace CFBundleVersion -string 2.0.0b2 "$app/Contents/Info.plist"
plutil -insert NSAppleEventsUsageDescription -string 'DeskRelay reads playback status when you enable QuickTime tracking.' "$app/Contents/Info.plist"
codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"
# Installer can otherwise find the build tree and upgrade it in place.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/root"
ditto "$app" "$work/root/DeskRelay.app"
pkgbuild --analyze --root "$work/root" "$work/components.plist"
python3 - "$work/components.plist" <<'PY'
import plistlib
import sys
from pathlib import Path

path = Path(sys.argv[1])
components = plistlib.loads(path.read_bytes())
if not any(item["RootRelativeBundlePath"] == "DeskRelay.app" for item in components):
    raise SystemExit("Missing DeskRelay.app in package root")
for item in components:
    item["BundleIsRelocatable"] = False
path.write_bytes(plistlib.dumps(components))
PY
pkgbuild --root "$work/root" --component-plist "$work/components.plist" \
    --identifier io.deskrelay.desktop --version 2.0.0.2 --install-location /Applications \
    "$work/DeskRelay.pkg"
productbuild --package "$work/DeskRelay.pkg" "$pkg"
