#!/bin/bash
# Build the release zip: the runtime project files plus the SetGeoLoc.app
# bundle, laid out so the bundle launcher finds the project beside itself.
# Usage: build_release.sh [version]  (default: the pyproject version)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="${1:-$(sed -n 's/^version = "\(.*\)"$/\1/p' "$ROOT/pyproject.toml")}"
NAME="SetGeoLoc-$VERSION"
STAGE="$ROOT/dist/$NAME"

rm -rf "$STAGE"
mkdir -p "$STAGE"
cd "$ROOT"
cp pyproject.toml uv.lock README.md LICENSE "$STAGE/"
cp -R src "$STAGE/src"
find "$STAGE" -name '__pycache__' -type d -exec rm -rf {} +

APP="$STAGE/SetGeoLoc.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
awk -v ver="$VERSION" '
  prev ~ /<key>CFBundleShortVersionString<\/key>/ { sub(/<string>[^<]*<\/string>/, "<string>" ver "</string>") }
  { prev = $0; print }
' packaging/Info.plist > "$APP/Contents/Info.plist"
cp packaging/SetGeoLoc "$APP/Contents/MacOS/SetGeoLoc"
cp packaging/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
chmod +x "$APP/Contents/MacOS/SetGeoLoc"

cd "$ROOT/dist"
rm -f "$NAME.zip"
zip -qry "$NAME.zip" "$NAME"
echo "$ROOT/dist/$NAME.zip"