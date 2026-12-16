#!/bin/bash
# Build the release zip: a self-contained SetGeoLoc.app that carries the
# project files inside Contents/Resources, so the bundle runs from anywhere.
# Usage: build_release.sh [version]  (default: the pyproject version)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="${1:-$(sed -n 's/^version = "\(.*\)"$/\1/p' "$ROOT/pyproject.toml")}"
NAME="SetGeoLoc-$VERSION"
STAGE="$ROOT/dist/$NAME"

rm -rf "$STAGE"
mkdir -p "$STAGE"
cd "$ROOT"

# Docs sit beside the bundle in the zip.
cp README.md LICENSE "$STAGE/"

APP="$STAGE/SetGeoLoc.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
awk -v ver="$VERSION" '
  prev ~ /<key>CFBundleShortVersionString<\/key>/ { sub(/<string>[^<]*<\/string>/, "<string>" ver "</string>") }
  { prev = $0; print }
' packaging/Info.plist > "$APP/Contents/Info.plist"
cp packaging/SetGeoLoc "$APP/Contents/MacOS/SetGeoLoc"
chmod +x "$APP/Contents/MacOS/SetGeoLoc"
cp packaging/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"

# The project files travel inside the bundle: the launcher resolves the
# project root to Contents/Resources and runs uv sync against it there.
cp pyproject.toml uv.lock README.md LICENSE "$APP/Contents/Resources/"
cp -R src "$APP/Contents/Resources/src"
find "$STAGE" -name '__pycache__' -type d -exec rm -rf {} +

cd "$ROOT/dist"
rm -f "$NAME.zip"
zip -qry "$NAME.zip" "$NAME"
echo "$ROOT/dist/$NAME.zip"
