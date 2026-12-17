#!/bin/sh
# Build the notification helper app once (it is never built on a hotkey press: swiftc takes seconds).
# Usage: build-notify-helper.sh [app-path]   (default: ~/.cache/pretty-paste/pretty-paste-notify.app; the tool looks for
# <cache_dir>/pretty-paste-notify.app, so with a custom `cache_dir` pass <cache_dir>/pretty-paste-notify.app)
# The first notification asks macOS for permission to notify (System Settings > Notifications > pretty-paste-notify).
set -e
root=$(cd "$(dirname "$0")/.." && pwd)
app="${1:-$HOME/.cache/pretty-paste/pretty-paste-notify.app}"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS"
swiftc -O -swift-version 5 -o "$app/Contents/MacOS/pretty-paste-notify" "$root/helpers/notify.swift"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>local.pretty-paste.notify</string>
  <key>CFBundleName</key><string>pretty-paste-notify</string>
  <key>CFBundleExecutable</key><string>pretty-paste-notify</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST
codesign --force --deep --sign - "$app"
echo "built $app"
