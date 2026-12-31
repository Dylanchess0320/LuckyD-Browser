#!/usr/bin/env bash
# Build a Linux AppImage of the LuckyD Code CLI + Browser (recipe).
#
# Status: RECIPE — verified only for shell syntax (`bash -n`). The
# artifact is produced by the maintainer's build machine; this script
# was not executed end-to-end in the dev environment (it needs a
# PyInstaller build + appimagetool, neither assumed present).
#
#   bash packaging/linux/build-appimage.sh [output-dir]
#
# Steps: PyInstaller onedir build (luckyd-code.spec) -> AppDir layout
# -> appimagetool. Fails loudly with install hints when a tool is absent.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT_DIR="${1:-$REPO_ROOT/dist/linux}"
cd "$REPO_ROOT"

echo "==> [1/3] PyInstaller onedir build (luckyd-code.spec)"
if ! python3 -m PyInstaller --version >/dev/null 2>&1; then
    echo "error: PyInstaller not found. Install: pip install pyinstaller" >&2
    exit 1
fi
python3 -m PyInstaller --noconfirm --clean luckyd-code.spec

echo "==> [2/3] Staging AppDir"
APPDIR="$OUT_DIR/AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -r dist/luckyd-code/* "$APPDIR/usr/bin/" 2>/dev/null || cp dist/luckyd-code "$APPDIR/usr/bin/luckyd-code"
cat > "$APPDIR/luckyd-code.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=LuckyD Code
Exec=luckyd-code
Icon=luckyd-code
Categories=Development;
Terminal=true
EOF
cp "$APPDIR/luckyd-code.desktop" "$APPDIR/usr/share/applications/"
ln -sf "$APPDIR/usr/bin/luckyd-code" "$APPDIR/AppRun" 2>/dev/null || true

echo "==> [3/3] appimagetool"
if ! command -v appimagetool >/dev/null 2>&1; then
    echo "error: appimagetool not found." >&2
    echo "  wget https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage" >&2
    echo "  chmod +x appimagetool-x86_64.AppImage && PATH=\$PWD:\$PATH bash $0" >&2
    exit 1
fi
mkdir -p "$OUT_DIR"
ARCH=x86_64 appimagetool "$APPDIR" "$OUT_DIR/LuckyDCode-x86_64.AppImage"
echo "Built: $OUT_DIR/LuckyDCode-x86_64.AppImage"
