#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
out="$PWD/tmp/mac"
app="$out/AurumDesk.app"
if [[ "${1:-}" != "--reuse-backend" ]]; then
  bash scripts/build_backend.sh
fi
mkdir -p "$out/swift"
xcrun swiftc -module-cache-path "$out/swift" -swift-version 5 -parse-as-library \
  -target "$(uname -m)-apple-macos13.0" macos/AurumDesk/MonitoringPolicy.swift macos/AurumDesk/AurumDesk.swift -o "$out/AurumDesk"
stage="$(mktemp -d "$out/stage.XXXXXX")"
contents="$stage/AurumDesk.app/Contents"
mkdir -p "$contents/MacOS" "$contents/Resources"
cp macos/AurumDesk/Info.plist "$contents/"
cp "$out/AurumDesk" "$contents/MacOS/"
ditto "$out/dist/AurumDeskService" "$contents/Resources/service"
codesign --force --deep --sign - "$stage/AurumDesk.app"
codesign --verify --deep --strict "$stage/AurumDesk.app"
if [[ -d "$app" ]]; then mv "$app" "$stage/previous.app"; fi
mv "$stage/AurumDesk.app" "$app"
echo "$app"
