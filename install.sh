#!/usr/bin/env bash
# Installs libimobiledevice + a Python virtualenv with Flask, mvt and pymobiledevice3.
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }

say "Installing libimobiledevice (USB tools for iOS)"
case "$(uname -s)" in
  Darwin)
    if ! command -v brew >/dev/null; then
      echo "Homebrew is required: https://brew.sh" >&2; exit 1
    fi
    brew install libimobiledevice ideviceinstaller
    ;;
  Linux)
    if command -v apt-get >/dev/null; then
      sudo apt-get update && sudo apt-get install -y libimobiledevice-utils ideviceinstaller usbmuxd python3-venv
    elif command -v dnf >/dev/null; then
      sudo dnf install -y libimobiledevice-utils ideviceinstaller usbmuxd
    elif command -v pacman >/dev/null; then
      sudo pacman -S --needed libimobiledevice ideviceinstaller usbmuxd
    else
      echo "Install libimobiledevice with your package manager, then re-run." >&2
    fi
    ;;
  *) echo "Unsupported OS - use macOS or Linux (WSL2 on Windows)." >&2; exit 1 ;;
esac

PY=${PYTHON:-python3}
"$PY" -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10+ required"'

say "Creating virtualenv .venv"
"$PY" -m venv .venv
.venv/bin/pip install --upgrade pip >/dev/null
.venv/bin/pip install -r requirements.txt

say "Downloading spyware indicators"
.venv/bin/mvt-ios download-iocs || echo "(offline? indicators will be downloaded on first scan)"

say "Done. Start the GUI with:  ./run.sh"
