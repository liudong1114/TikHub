#!/bin/zsh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$ROOT_DIR/TikHub.app"
CONTENTS_DIR="$APP_DIR/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
BACKEND_DIR="$RESOURCES_DIR/backend"

TMP_BUILD="$(mktemp -d /tmp/tikhub_build.XXXXXX)"
trap 'rm -rf "$TMP_BUILD"' EXIT
export TMPDIR="/tmp"
MOD_CACHE="$TMP_BUILD/modcache"
mkdir -p "$MOD_CACHE"

echo "[1/4] Building TikHub native macOS shell..."
rm -rf "$APP_DIR"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR" "$BACKEND_DIR"

swiftc -O \
  -module-cache-path "$MOD_CACHE" \
  -Xcc -fmodules-cache-path="$MOD_CACHE" \
  -framework Cocoa \
  -framework WebKit \
  "$ROOT_DIR/macos/TikHubApp.swift" \
  -o "$MACOS_DIR/TikHub"

echo "[2/4] Generating AppIcon.icns..."
ICON_PNG="$TMP_BUILD/icon_1024.png"
ICONSET_DIR="$TMP_BUILD/AppIcon.iconset"
ICON_BIN="$TMP_BUILD/make_icon"
mkdir -p "$ICONSET_DIR"

swiftc -O \
  -module-cache-path "$MOD_CACHE" \
  -Xcc -fmodules-cache-path="$MOD_CACHE" \
  -framework Cocoa \
  "$ROOT_DIR/macos/make_icon.swift" \
  -o "$ICON_BIN"

ART_PNG="$ROOT_DIR/macos/icon_art.png"
if [ -f "$ART_PNG" ]; then
  "$ICON_BIN" "$ICON_PNG" "$ART_PNG"
else
  "$ICON_BIN" "$ICON_PNG"
fi

# Export crisp 128x128 squircle icon for the in-app toolbar logo & 512x512 for runtime Dock icon
mkdir -p "$ROOT_DIR/static/img"
sips -z 128 128 "$ICON_PNG" --out "$ROOT_DIR/static/img/app-icon.png" >/dev/null
sips -z 512 512 "$ICON_PNG" --out "$RESOURCES_DIR/AppIcon.png" >/dev/null

BUILD_VER="$(date +%Y%m%d%H%M%S)"
ICON_NAME="AppIcon_${BUILD_VER}"

for sz in 16 32 128 256 512; do
  sips -z "$sz" "$sz" "$ICON_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}.png" >/dev/null
  dbl=$((sz * 2))
  sips -z "$dbl" "$dbl" "$ICON_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}@2x.png" >/dev/null
done

if ! iconutil -c icns "$ICONSET_DIR" -o "$RESOURCES_DIR/${ICON_NAME}.icns" 2>/dev/null; then
  python3 - "$ICONSET_DIR" "$RESOURCES_DIR/${ICON_NAME}.icns" << 'PYEOF'
import os, struct, sys

iconset_dir, out_icns = sys.argv[1], sys.argv[2]
# Standard Apple ICNS PNG-based icon type tags
mapping = [
    ("icp4", "icon_16x16.png"),
    ("icp5", "icon_32x32.png"),
    ("ic11", "icon_16x16@2x.png"),
    ("ic12", "icon_32x32@2x.png"),
    ("ic07", "icon_128x128.png"),
    ("ic13", "icon_128x128@2x.png"),
    ("ic08", "icon_256x256.png"),
    ("ic14", "icon_256x256@2x.png"),
    ("ic09", "icon_512x512.png"),
    ("ic10", "icon_512x512@2x.png"),
]
chunks = []
for tag, fname in mapping:
    fpath = os.path.join(iconset_dir, fname)
    with open(fpath, "rb") as f:
        data = f.read()
    chunks.append(struct.pack(">4sI", tag.encode("ascii"), 8 + len(data)) + data)
body = b"".join(chunks)
with open(out_icns, "wb") as out:
    out.write(struct.pack(">4sI", b"icns", 8 + len(body)) + body)
PYEOF
fi

echo "[3/4] Bundling Info.plist and Python backend..."
cat > "$CONTENTS_DIR/Info.plist" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>zh_CN</string>
  <key>CFBundleExecutable</key>
  <string>TikHub</string>
  <key>CFBundleIconFile</key>
  <string>${ICON_NAME}</string>
  <key>CFBundleIdentifier</key>
  <string>com.tikhub.desktop</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>TikHub</string>
  <key>CFBundleDisplayName</key>
  <string>TikHub</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>0.2.0</string>
  <key>CFBundleVersion</key>
  <string>${BUILD_VER}</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
</dict>
</plist>
EOF

cp "$ROOT_DIR/app.py" "$BACKEND_DIR/"
cp -R "$ROOT_DIR/tikhub" "$BACKEND_DIR/"
cp -R "$ROOT_DIR/static" "$BACKEND_DIR/"
find "$BACKEND_DIR" -name "__pycache__" -type d -exec rm -rf {} +

echo "[4/4] Signing TikHub.app and refreshing LaunchServices cache..."
codesign --force --deep --sign - "$APP_DIR" >/dev/null 2>&1 || true
touch "$APP_DIR"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP_DIR" >/dev/null 2>&1 || true

echo "✅ Built: $APP_DIR"
