#!/usr/bin/env bash
# Build the Don Coupé Studios .deb package into <repo>/dist/
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$ROOT/.." && pwd)"
PACKAGING="$ROOT/packaging"
PKG="don-coupe-studios"
ARCH="amd64"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/don_coupe/__init__.py")"
if [ -z "$VERSION" ]; then
  echo "Could not read the version from don_coupe/__init__.py" >&2
  exit 1
fi

OUT="$REPO/dist"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/${PKG}_${VERSION}_${ARCH}"

mkdir -p "$STAGE/DEBIAN" \
         "$STAGE/usr/bin" \
         "$STAGE/usr/lib/don-coupe-studios" \
         "$STAGE/usr/share/applications" \
         "$STAGE/usr/share/doc/$PKG" \
         "$STAGE/usr/share/icons/hicolor"

# Python package (without caches)
cp -r "$ROOT/don_coupe" "$STAGE/usr/lib/don-coupe-studios/"
find "$STAGE" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$STAGE" -name '*.pyc' -delete

# Launcher, desktop entry, docs
install -m 755 "$PACKAGING/don-coupe-studios" "$STAGE/usr/bin/don-coupe-studios"
install -m 644 "$PACKAGING/don-coupe-studios.desktop" "$STAGE/usr/share/applications/don-coupe-studios.desktop"
install -m 644 "$PACKAGING/copyright" "$STAGE/usr/share/doc/$PKG/copyright"

# Icons for every size we ship
for icon in "$ROOT"/assets/png/icon-*.png; do
  size="$(basename "$icon" .png)"
  size="${size#icon-}"
  dir="$STAGE/usr/share/icons/hicolor/${size}x${size}/apps"
  mkdir -p "$dir"
  install -m 644 "$icon" "$dir/don-coupe-studios.png"
done

# Debian control files
sed "s/@VERSION@/$VERSION/g" "$PACKAGING/debian/control" > "$STAGE/DEBIAN/control"
install -m 755 "$PACKAGING/debian/postinst" "$STAGE/DEBIAN/postinst"
install -m 755 "$PACKAGING/debian/postrm" "$STAGE/DEBIAN/postrm"

SIZE_KB="$(du -sk "$STAGE" | cut -f1)"
sed -i "s/^Installed-Size:.*/Installed-Size: $SIZE_KB/" "$STAGE/DEBIAN/control"

mkdir -p "$OUT"
DEB="$OUT/${PKG}_${VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "$STAGE" "$DEB"
echo "Built $DEB ($(du -h "$DEB" | cut -f1))"
