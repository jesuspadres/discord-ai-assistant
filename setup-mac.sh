#!/bin/bash
# One-time setup of Discord AI Assistant on a Mac (Apple Silicon or Intel). Run from this folder:  bash setup-mac.sh
# Installs Python 3.12, ffmpeg and Node.js (Homebrew), both bot environments, the Stream view window (Electron)
# and the voice models (~650 MB, into ~/.cache/discord-music-bot). Safe to run again: it skips what's already there.
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v brew >/dev/null; then
  echo "Homebrew is needed first: open https://brew.sh, run the command shown there, then run this again."
  exit 1
fi
brew install python@3.12 ffmpeg node opus
PY="$(brew --prefix python@3.12)/bin/python3.12"

echo "== Bot (.venv)"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

echo "== Voice commands (.venv-voice)"
[ -d .venv-voice ] || "$PY" -m venv .venv-voice
.venv-voice/bin/pip install -q --upgrade pip
.venv-voice/bin/pip install -q -r requirements-voice.txt

CACHE="$HOME/.cache/discord-music-bot"
mkdir -p "$CACHE/electron" "$CACHE/models"

echo "== Stream view window (Electron)"
[ -x "$CACHE/electron/node_modules/electron/dist/Electron.app/Contents/MacOS/Electron" ] || \
  npm install --prefix "$CACHE/electron" --no-fund --no-audit electron@44.11.3
# newer Electron packages don't download the browser itself on install: fetch it if it's missing
[ -x "$CACHE/electron/node_modules/electron/dist/Electron.app/Contents/MacOS/Electron" ] || \
  node "$CACHE/electron/node_modules/electron/install.js"

echo "== Voice models (speech recognition, wake word, Piper voices)"
.venv/bin/python models.py

chmod +x "Discord AI Assistant.command"
bash make-mac-app.sh
echo
echo "Done. Open \"Discord AI Assistant\" from Launchpad or Spotlight (it's in your Applications folder)."
echo "Drag it to the Dock to keep it there. \"Discord AI Assistant.command\" in this folder still works too."
