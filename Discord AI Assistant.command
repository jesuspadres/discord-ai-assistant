#!/bin/bash
# Mac: double-click to open Discord AI Assistant (set it up once first with: bash setup-mac.sh).
# The app opens in Chrome / Edge / Brave as its own window; this Terminal window can be minimized but stay open.
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Not set up yet. In Terminal, in this folder, run:  bash setup-mac.sh"
  read -r -p "Press Enter to close."
  exit 1
fi
exec .venv/bin/python launcher.py
