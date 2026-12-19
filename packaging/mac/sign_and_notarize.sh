#!/bin/bash
# Sign a .app with the Developer ID in the build keychain (hardened runtime), notarise it with Apple, staple the
# ticket, then build the .zip (in-app updates) and a signed, notarised, stapled .dmg (first install).
#   sign_and_notarize.sh <path/to/App.app> <out.zip> <out.dmg> <dmg volume name>
# Needs: SIGN_IDENTITY, APPLE_API_KEY_PATH, APPLE_API_KEY_ID, APPLE_API_ISSUER_ID (set by the workflow).
set -euo pipefail
APP="$1"; ZIP="$2"; DMG="$3"; VOL="$4"
ENT="$(cd "$(dirname "$0")" && pwd)/entitlements.plist"
sign() { codesign --force --timestamp --options runtime --entitlements "$ENT" --sign "$SIGN_IDENTITY" "$1"; }

echo "== signing every library and program inside the app (inside-out)"
while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q "Mach-O"; then sign "$f"; fi
done < <(find "$APP/Contents" -type f -print0)
sign "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

notarize() {
  xcrun notarytool submit "$1" --key "$APPLE_API_KEY_PATH" --key-id "$APPLE_API_KEY_ID" \
    --issuer "$APPLE_API_ISSUER_ID" --wait --timeout 30m --output-format json | tee notary.json
  python3 -c "import json,sys; r=json.load(open('notary.json')); print('notarisation:', r.get('status')); sys.exit(0 if r.get('status')=='Accepted' else 1)" || {
    ID=$(python3 -c "import json; print(json.load(open('notary.json')).get('id',''))")
    [ -n "$ID" ] && xcrun notarytool log "$ID" --key "$APPLE_API_KEY_PATH" --key-id "$APPLE_API_KEY_ID" --issuer "$APPLE_API_ISSUER_ID" || true
    exit 1; }
}

echo "== notarising the app"
ditto -c -k --sequesterRsrc --keepParent "$APP" notarize-app.zip
notarize notarize-app.zip
xcrun stapler staple "$APP"
rm -f notarize-app.zip

echo "== update zip (from the stapled app)"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"

echo "== disk image"
STAGE=$(mktemp -d); cp -R "$APP" "$STAGE/"; ln -s /Applications "$STAGE/Applications"
hdiutil create -volname "$VOL" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
codesign --force --timestamp --sign "$SIGN_IDENTITY" "$DMG"
notarize "$DMG"
xcrun stapler staple "$DMG"

echo "== Gatekeeper check (what a customer's Mac will decide)"
spctl -a -vvv -t exec "$APP"
spctl -a -vvv -t open --context context:primary-signature "$DMG"
