#!/usr/bin/env bash
# Builds a self-contained "iOS Forensic Lab.app" and a .dmg in dist/ (Apple silicon).
# Needs, on the build Mac only: Xcode command line tools, uv (https://docs.astral.sh/uv) and Homebrew libimobiledevice.
# The finished app needs none of them.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD; NAME="iOS Forensic Lab"; PYV=3.13
B=$ROOT/build; APP="$B/$NAME.app"; RES="$APP/Contents/Resources"
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' iflab/__init__.py)
say() { printf '==> %s\n' "$*"; }
rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS" "$RES/bin" "$RES/lib" "$RES/app" dist

say "USB tools"
queue=()
for t in idevice_id ideviceinfo idevicepair idevicebackup2 idevicecrashreport; do
  cp -L "$(command -v $t)" "$RES/bin/$t"; queue+=("$RES/bin/$t")
done
while ((${#queue[@]})); do
  f=${queue[0]}; queue=("${queue[@]:1}"); chmod u+w "$f"
  case $f in */bin/*) rel=@loader_path/../lib ;; *) rel=@loader_path; install_name_tool -id "@rpath/$(basename "$f")" "$f" 2>/dev/null ;; esac
  while read -r dep; do
    n=$(basename "$dep"); [[ $n == "$(basename "$f")" ]] && continue
    if [[ ! -e "$RES/lib/$n" ]]; then cp -L "$dep" "$RES/lib/$n"; queue+=("$RES/lib/$n"); fi
    install_name_tool -change "$dep" "$rel/$n" "$f" 2>/dev/null
  done < <(otool -L "$f" | awk 'NR>1 {print $1}' | grep -E '^(/opt/homebrew|/usr/local)' || true)
done
MINOS=$(for f in "$RES"/bin/* "$RES"/lib/*; do otool -l "$f" | awk '/minos/ {print $2}'; done | sort -V | tail -1)

say "Python $PYV"
uv python install -q $PYV
cp -R "$(dirname "$(dirname "$(readlink -f "$(uv python find --managed-python $PYV)")")")" "$RES/python"
PY="$RES/python/bin/python3"; rm -f "$RES"/python/lib/python*/EXTERNALLY-MANAGED
uv pip install -q --python "$PY" --system -r requirements.txt
P="$RES/python/lib/python$PYV"
rm -rf "$RES/python/include" "$RES/python/share" "$P"/{test,idlelib,tkinter,turtledemo,ensurepip,config-*} "$RES"/python/lib/{tcl*,tk*,itcl*,thread*,libtcl*,libtk*} \
       "$P"/lib-dynload/_tkinter* "$P"/site-packages/pip*
find "$RES/python/bin" -type f ! -name 'python3*' -delete; find "$RES/python/bin" -type l ! -name 'python3*' -delete

say "App code"
cp -R iflab "$RES/app/"; rm -rf "$RES/app/iflab/web/scenes"
wrap() { printf '#!/bin/sh\nexec "$(dirname "$0")/../python/bin/python3" -c "import sys; sys.argv[0]='"'%s'"'; from %s import main; sys.exit(main())" "$@"\n' "$1" "$2" > "$RES/bin/$1"; chmod +x "$RES/bin/$1"; }
wrap mvt-ios mvt.ios
wrap pymobiledevice3 pymobiledevice3.__main__

say "Licences"
cp LICENSE "$RES/LICENSE.txt"; cp macos/THIRD-PARTY.md "$RES/THIRD-PARTY.md"

say "Native shell"
swiftc -O -target arm64-apple-macos"${MINOS%%.*}" macos/main.swift -o "$APP/Contents/MacOS/iFLab"
sed "s/@VERSION@/$VERSION/; s/@MINOS@/$MINOS/" macos/Info.plist > "$APP/Contents/Info.plist"
cp macos/AppIcon.icns "$RES/"

say "Precompile and sign"
find "$RES" -name __pycache__ -type d -prune -exec rm -rf {} +
"$PY" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$RES/python/lib" "$RES/app" >/dev/null 2>&1 || true
find "$APP" -name .DS_Store -delete
find "$RES" -type f \( -perm -u+x -o -name '*.so' -o -name '*.dylib' \) -print0 | xargs -0 file | awk -F: '/Mach-O/ {print $1}' | sed 's/ (for architecture.*//' | sort -u \
  | tr '\n' '\0' | xargs -0 -P 8 -n 20 codesign --force -s "${SIGN_ID:--}" 2>/dev/null
codesign --force -s "${SIGN_ID:--}" "$APP" 2>/dev/null
codesign --verify --strict "$APP"

say "Disk image"
S=$(mktemp -d); trap 'rm -rf "$S"' EXIT
cp -cR "$APP" "$S/" 2>/dev/null || cp -R "$APP" "$S/"; ln -s /Applications "$S/Applications"
rm -f "dist/$NAME.dmg"; hdiutil create -quiet -volname "$NAME" -srcfolder "$S" -format UDZO "dist/$NAME.dmg"
say "Done: dist/$NAME.dmg ($(du -h "dist/$NAME.dmg" | cut -f1)), needs macOS $MINOS or later on Apple silicon"
