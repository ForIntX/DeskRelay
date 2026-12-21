#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
app=dist/DeskRelay.app
pkg="artifacts/DeskRelay-macOS-$(uname -m).pkg"
mkdir -p artifacts
plutil -replace CFBundleIdentifier -string io.deskrelay.desktop "$app/Contents/Info.plist"
plutil -replace CFBundleVersion -string 2.0.0 "$app/Contents/Info.plist"
plutil -insert NSAppleEventsUsageDescription -string 'DeskRelay reads playback status when you enable QuickTime tracking.' "$app/Contents/Info.plist"
codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"
productbuild --component "$app" /Applications "$pkg"
