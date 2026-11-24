#!/bin/bash
# One-time setup of the music bot on a Mac (Apple Silicon or Intel). Run from this folder:  bash setup-mac.sh
# Installs Python 3.12, ffmpeg and Node.js (Homebrew), both bot environments, the Stream view window (Electron)
# and the voice models (~650 MB, into ~/.cache/discord-music-bot). Safe to run again: it skips what's already there.
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v brew >/dev/null; then
  echo "Homebrew is needed first: open https://brew.sh, run the command shown there, then run this again."
  exit 1
fi
brew install python@3.12 ffmpeg node
PY="$(brew --prefix python@3.12)/bin/python3.12"

echo "== Music bot (.venv)"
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

echo "== Voice models (speech recognition, wake word, Piper voices)"
REL=https://github.com/k2-fsa/sherpa-onnx/releases/download
for m in asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8 \
         kws-models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01 \
         tts-models/vits-piper-es_MX-ald-medium \
         tts-models/vits-piper-es_MX-claude-high \
         tts-models/vits-piper-en_US-hfc_male-medium; do
  name="$(basename "$m")"
  if [ -d "$CACHE/models/$name" ]; then echo "   $name: already there"; continue; fi
  echo "   downloading $name"
  curl -fL --progress-bar "$REL/$m.tar.bz2" | tar -xj -C "$CACHE/models"
done

chmod +x "Music Bot.command"
echo
echo "Done. Double-click \"Music Bot.command\" in this folder to open the app"
echo "(the first time, macOS may ask: right-click it > Open > Open)."
