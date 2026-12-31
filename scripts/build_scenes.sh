#!/usr/bin/env bash
# Rebuilds iflab/web/static/scenes.js from iflab/web/scenes/main.js (needs Node.js; end users don't need this).
set -euo pipefail
cd "$(dirname "$0")/.."
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
cp iflab/web/scenes/main.js "$T/"
(cd "$T" && npm init -y >/dev/null && npm i --silent three@0.188.0 esbuild >/dev/null && npx esbuild main.js --bundle --minify \
  --format=esm --target=safari16,chrome110 --legal-comments=eof --outfile=scenes.js)
cp "$T/scenes.js" iflab/web/static/scenes.js
