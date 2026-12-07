#!/bin/sh
# Builds dist/savehop-x86_64.AppImage from dist/savehop.pyz (run `python build.py` first).
# Runs on Linux or WSL. Downloads appimagetool into build/ on first use.
set -eu

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD="$ROOT/build/appimage"
APPDIR="$BUILD/savehop.AppDir"
TOOL="$BUILD/appimagetool-x86_64.AppImage"
TOOL_URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"

[ -f "$ROOT/dist/savehop.pyz" ] || { echo "dist/savehop.pyz missing: run 'python build.py' first" >&2; exit 1; }

mkdir -p "$BUILD"
if [ ! -x "$TOOL" ]; then
    echo "Downloading appimagetool..."
    curl -fsSL -o "$TOOL" "$TOOL_URL"
    chmod +x "$TOOL"
fi

rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/share/savehop"
cp "$ROOT/dist/savehop.pyz" "$APPDIR/usr/share/savehop/"
cp "$ROOT/packaging/appimage/AppRun" "$APPDIR/AppRun"
cp "$ROOT/packaging/appimage/savehop.desktop" "$APPDIR/"
cp "$ROOT/packaging/appimage/savehop.svg" "$APPDIR/"
# Files may come from a Windows checkout: normalize line endings and permissions.
sed -i 's/\r$//' "$APPDIR/AppRun" "$APPDIR/savehop.desktop"
chmod 755 "$APPDIR/AppRun"

ARCH=x86_64 "$TOOL" --appimage-extract-and-run --no-appstream "$APPDIR" "$ROOT/dist/savehop-x86_64.AppImage"
echo "Built $ROOT/dist/savehop-x86_64.AppImage"
