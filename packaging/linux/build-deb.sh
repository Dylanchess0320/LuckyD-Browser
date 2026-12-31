#!/usr/bin/env bash
# Build a .deb of the LuckyD Code CLI (recipe; no fpm dependency).
#
# Status: RECIPE — verified only for shell syntax (`bash -n`). The
# artifact is produced by the maintainer's build machine after a
# PyInstaller onedir build; not executed end-to-end in dev.
#
#   bash packaging/linux/build-deb.sh [output-dir] [version]
#
# Layout: /opt/luckyd-code/<onedir build>, /usr/bin/luckyd-code wrapper.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT_DIR="${1:-$REPO_ROOT/dist/linux}"
VERSION="${2:-11.3.4}"
cd "$REPO_ROOT"

echo "==> PyInstaller onedir build (luckyd-code.spec)"
if ! python3 -m PyInstaller --version >/dev/null 2>&1; then
    echo "error: PyInstaller not found. Install: pip install pyinstaller" >&2
    exit 1
fi
python3 -m PyInstaller --noconfirm --clean luckyd-code.spec

STAGE="$OUT_DIR/deb-root"
rm -rf "$STAGE"
mkdir -p "$STAGE/opt/luckyd-code" "$STAGE/usr/bin" "$STAGE/DEBIAN"
cp -r dist/luckyd-code/. "$STAGE/opt/luckyd-code/"
cat > "$STAGE/usr/bin/luckyd-code" <<'EOF'
#!/bin/sh
exec /opt/luckyd-code/luckyd-code "$@"
EOF
chmod +x "$STAGE/usr/bin/luckyd-code"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: luckyd-code
Version: $VERSION
Section: devel
Priority: optional
Architecture: amd64
Maintainer: LuckyD
Description: LuckyD Code — local-first AI coding agent
 Free, unlimited, private, offline-capable AI coding agent (MIT).
EOF
mkdir -p "$OUT_DIR"
dpkg-deb --build "$STAGE" "$OUT_DIR/luckyd-code_${VERSION}_amd64.deb"
echo "Built: $OUT_DIR/luckyd-code_${VERSION}_amd64.deb"
