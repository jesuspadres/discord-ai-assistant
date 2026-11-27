#!/bin/bash
# Creates "Discord AI Assistant.app" in ~/Applications: the app with its own name in the Dock, Launchpad and Spotlight,
# no Terminal. It's a copy of Electron (the same one the Stream view uses) that runs stage-shell/main.js from this
# folder; that starts the app's Python side when needed. Run this again if you move the folder. setup-mac.sh runs it.
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"
ELECTRON_APP="$HOME/.cache/discord-music-bot/electron/node_modules/electron/dist/Electron.app"
APP="$HOME/Applications/Discord AI Assistant.app"
[ -d "$ELECTRON_APP" ] || { echo "Electron isn't installed yet: run setup-mac.sh first."; exit 1; }

mkdir -p "$HOME/Applications"
rm -rf "$APP" "$HOME/Applications/Discord Assistant.app"  # and the app under its old name
cp -Rc "$ELECTRON_APP" "$APP" 2>/dev/null || cp -R "$ELECTRON_APP" "$APP"  # -c: an APFS clone, no extra disk space

PLIST="$APP/Contents/Info.plist"
for key in CFBundleName CFBundleDisplayName; do
  /usr/libexec/PlistBuddy -c "Delete :$key" "$PLIST" 2>/dev/null || true
  /usr/libexec/PlistBuddy -c "Add :$key string Discord AI Assistant" "$PLIST"
done
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier local.discord-assistant" "$PLIST"

# Electron runs Resources/app when started without an app folder: point it at this project
mkdir -p "$APP/Contents/Resources/app"
printf '{"name": "discord-assistant", "productName": "Discord AI Assistant", "main": "index.js"}\n' \
  > "$APP/Contents/Resources/app/package.json"
node -e 'const [home, out] = process.argv.slice(1); require("fs").writeFileSync(out,
  `process.env.ASSISTANT_HOME = ${JSON.stringify(home)};\nrequire(${JSON.stringify(home + "/stage-shell/main.js")});\n`)' \
  "$HERE" "$APP/Contents/Resources/app/index.js"  # JSON.stringify: the folder path is quoted safely

codesign --force --deep --sign - "$APP" 2>/dev/null  # renamed bundle: sign it again (locally), or macOS refuses it
touch "$APP"  # so Finder and the Dock pick up the new name
echo "Created $APP"
