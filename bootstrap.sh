#!/usr/bin/env bash
# Set up content_tools and the cerca media on a new Mac or Linux machine.
#   curl -fsSL https://raw.githubusercontent.com/smartinez1/content_tools/main/bootstrap.sh | bash -s -- ~/cerca
# Safe to run again: it updates the code and only fetches what is missing or newer.
set -euo pipefail

ROOT="${1:-$HOME/cerca}"
REPO="${CONTENT_TOOLS_REPO:-https://github.com/smartinez1/content_tools.git}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"

need() { command -v "$1" >/dev/null 2>&1; }
install_hint() { echo "Install $1 first:  $2" >&2; exit 1; }

if [[ "$(uname)" == "Darwin" ]]; then
  need brew || install_hint Homebrew "https://brew.sh"
  need python3 || brew install python
  need git || brew install git
  need ffmpeg || brew install ffmpeg
  need rclone || brew install rclone
else
  need python3 || install_hint python3 "sudo apt install python3 python3-venv"
  need git || install_hint git "sudo apt install git"
  need ffmpeg || install_hint ffmpeg "sudo apt install ffmpeg"
  need rclone || install_hint rclone "sudo apt install rclone"
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || install_hint "Python 3.10+" "https://www.python.org/downloads/"

mkdir -p "$ROOT"
ROOT="$(cd "$ROOT" && pwd)"
APP="$ROOT/content_tools"
if [[ -d "$APP/.git" ]]; then
  git -C "$APP" pull --ff-only
elif [[ -n "$HERE" && -f "$HERE/drive_sync.py" ]]; then
  APP="$HERE"   # run from a checkout (e.g. a branch not on main yet): use it in place
else
  git clone "$REPO" "$APP"
fi

[[ -d "$APP/.venv" ]] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --quiet --upgrade pip
"$APP/.venv/bin/pip" install --quiet -e "$APP"

SYNC=("$APP/.venv/bin/python" "$APP/drive_sync.py" --root "$ROOT")
"${SYNC[@]}" setup

read -r -p "Pull the media from Google Drive now (about 26 GB)? [y/N] " answer </dev/tty || answer=n
if [[ "$answer" =~ ^[Yy] ]]; then
  "${SYNC[@]}" pull
fi

cat <<MSG

Done. Start the studio with:
  cd "$APP" && .venv/bin/python lyrics_sync_ui.py --project-root "$ROOT"
and open http://127.0.0.1:8765
Sync later with:  "$APP/.venv/bin/python" "$APP/drive_sync.py" --root "$ROOT" push|pull|status
MSG
