#!/bin/bash
# Builds "Co-op Agent.app" and puts it in /Applications (or in the folder you give: mac/build.sh DIR).
# Needs Apple's command line tools (xcode-select --install). The app runs the agent from this folder,
# so run this again if you move the folder. Changes to agent/ or extension/ need no rebuild.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(dirname "$here")"
dest="${1:-/Applications}"
app="$dest/Co-op Agent.app"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
new="$tmp/Co-op Agent.app"

if pgrep -f "^$app/Contents/MacOS/CoopAgent" >/dev/null; then
  echo "Co-op Agent is open: quit it first (its menu bar icon -> Quit), then run this again." >&2
  exit 1
fi

mkdir -p "$new/Contents/MacOS" "$new/Contents/Resources" "$dest"
swiftc -O -swift-version 5 -target "$(uname -m)-apple-macos13.0" "$here/CoopAgent.swift" -o "$new/Contents/MacOS/CoopAgent"
swift "$here/icon.swift" "$tmp/AppIcon.iconset"
iconutil -c icns "$tmp/AppIcon.iconset" -o "$new/Contents/Resources/AppIcon.icns"

plist="$new/Contents/Info.plist"
cat > "$plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>local.coop-agent</string>
  <key>CFBundleName</key><string>Co-op Agent</string>
  <key>CFBundleExecutable</key><string>CoopAgent</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>NSAppleEventsUsageDescription</key><string>Brings the dashboard to the front when it's already open in Chrome.</string>
  <key>NSDesktopFolderUsageDescription</key><string>Reads your résumé and portfolio, if you keep them on the Desktop.</string>
  <key>NSDocumentsFolderUsageDescription</key><string>Reads your résumé and portfolio, if you keep them in Documents.</string>
  <key>NSDownloadsFolderUsageDescription</key><string>Reads your résumé and portfolio, if you keep them in Downloads.</string>
</dict></plist>
PLIST
plutil -insert CoopRoot -string "$root" "$plist"
plutil -lint -s "$plist"
codesign --force --sign - "$new"

rm -rf "$app"
mv "$new" "$app"
echo "Installed $app"
