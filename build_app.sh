#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
stage="$(mktemp -d "$PWD/.build-app.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
bundle="$stage/Dịch tài liệu.app"
mkdir -p "$bundle/Contents/MacOS" "$bundle/Contents/Resources"
mkdir -p "$bundle/Contents/Resources/locales"
for lang in vi zh ja ko ru hi es pt fr de it nl pl uk tr id ms th el sv da cs ro hu; do
  [[ -s "locales/$lang.json" ]] || { echo "Missing interface language: $lang" >&2; exit 1; }
done
cp -- locales/*.json "$bundle/Contents/Resources/locales/"
cat > "$bundle/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key><string>DichTaiLieu</string>
  <key>CFBundleIdentifier</key><string>local.doc-translate.app</string>
  <key>CFBundleName</key><string>PDF Translate</string>
  <key>CFBundleDisplayName</key><string>PDF Translate</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>2.6</string>
  <key>CFBundleVersion</key><string>11</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeName</key><string>PDF</string>
      <key>CFBundleTypeRole</key><string>Viewer</string>
      <key>LSHandlerRank</key><string>Alternate</string>
      <key>LSItemContentTypes</key><array><string>com.adobe.pdf</string></array>
    </dict>
    <dict>
      <key>CFBundleTypeName</key><string>EPUB</string>
      <key>CFBundleTypeRole</key><string>Viewer</string>
      <key>LSHandlerRank</key><string>Alternate</string>
      <key>LSItemContentTypes</key>
      <array>
        <string>org.idpf.epub-container</string>
        <string>com.apple.ibooks.epub</string>
        <string>org.idpf.epub-folder</string>
      </array>
    </dict>
  </array>
</dict>
</plist>
PLIST
/usr/bin/plutil -lint "$bundle/Contents/Info.plist"
xcrun swiftc -swift-version 5 -parse-as-library -O -target "$(uname -m)-apple-macosx13.0" \
  DichPDF.swift -o "$bundle/Contents/MacOS/DichTaiLieu"
/usr/bin/codesign --force --sign - "$bundle"
/usr/bin/codesign --verify --strict "$bundle"
if [[ -e "Dịch tài liệu.app" ]]; then
  [[ -d "Dịch tài liệu.app" && ! -L "Dịch tài liệu.app" ]] || exit 1
  mv -- "Dịch tài liệu.app" "$stage/previous.app"
fi
if ! mv -- "$bundle" "Dịch tài liệu.app"; then
  if [[ -d "$stage/previous.app" ]]; then
    trap - EXIT
    mv -- "$stage/previous.app" "Dịch tài liệu.app"
    rmdir "$stage" 2>/dev/null || true
  fi
  exit 1
fi
# Leave separately installed legacy bundles untouched.
