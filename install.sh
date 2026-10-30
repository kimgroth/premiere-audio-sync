#!/bin/bash
# Installs the Audio Sync panel for Premiere Pro (macOS, CEP).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/Library/Application Support/Adobe/CEP/extensions/com.kim.audiosync"

command -v ffmpeg >/dev/null || { echo "ffmpeg is required: brew install ffmpeg"; exit 1; }

if [ ! -x "$HERE/.venv/bin/python" ]; then
  PY="$(command -v python3.14 || command -v python3)"
  "$PY" -m venv "$HERE/.venv"
fi
"$HERE/.venv/bin/pip" install -q -r "$HERE/requirements.txt"

# Unsigned panels need PlayerDebugMode (CEP 11 and 12).
defaults write com.adobe.CSXS.11 PlayerDebugMode 1
defaults write com.adobe.CSXS.12 PlayerDebugMode 1

mkdir -p "$(dirname "$DEST")"
if [ -L "$DEST" ] || [ ! -e "$DEST" ]; then
  ln -sfn "$HERE" "$DEST"
else
  echo "$DEST exists and is not a symlink; remove it first." >&2
  exit 1
fi
echo "Installed. Restart Premiere Pro, then open Window > Extensions > Audio Sync."
