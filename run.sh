#!/usr/bin/env bash
# Start the GUI (http://127.0.0.1:8765). Extra args are passed through, e.g. ./run.sh --port 9000
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Run ./install.sh first." >&2
  exit 1
fi
# make the venv's mvt-ios visible to the app
export PATH="$PWD/.venv/bin:$PATH"
exec .venv/bin/python -m iflab "$@"
