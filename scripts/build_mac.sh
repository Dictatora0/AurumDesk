#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
out="$PWD/tmp/mac"
app="$out/GoldPrice.app"
if [[ "${1:-}" != "--reuse-backend" ]]; then
  bash scripts/build_backend.sh
fi
mkdir -p "$out/swift"
xcrun swiftc -module-cache-path "$out/swift" -swift-version 5 -parse-as-library \
  -target "$(uname -m)-apple-macos13.0" macos/GoldPrice/MonitoringPolicy.swift macos/GoldPrice/GoldPrice.swift -o "$out/GoldPrice"
stage="$(mktemp -d "$out/stage.XXXXXX")"
contents="$stage/GoldPrice.app/Contents"
mkdir -p "$contents/MacOS" "$contents/Resources"
cp macos/GoldPrice/Info.plist "$contents/"
cp "$out/GoldPrice" "$contents/MacOS/"
ditto "$out/dist/GoldPriceService" "$contents/Resources/service"
codesign --force --deep --sign - "$stage/GoldPrice.app"
codesign --verify --deep --strict "$stage/GoldPrice.app"
if [[ -d "$app" ]]; then mv "$app" "$stage/previous.app"; fi
mv "$stage/GoldPrice.app" "$app"
echo "$app"
