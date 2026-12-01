#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-all}"
APP_PATH="${2:-dist/Electrum-NMC.app}"
DMG_PATH="${3:-dist/Electrum-NMC-4.1.0-arm64.dmg}"
ENTITLEMENTS="contrib/osx/entitlements.plist"
KEYCHAIN_ARGS=()
if [ -n "${CODESIGN_KEYCHAIN:-}" ]; then
    KEYCHAIN_ARGS=(--keychain "$CODESIGN_KEYCHAIN")
fi

if [ -n "${CODESIGN_CERT:-}" ]; then
    CERT="$CODESIGN_CERT"
else
    CERT="$(security find-identity -v -p codesigning ${CODESIGN_KEYCHAIN:+"$CODESIGN_KEYCHAIN"} \
        | grep "Developer ID Application" | head -n 1 | sed -E 's/.*"([^"]+)".*/\1/')"
fi

if [ -z "$CERT" ]; then
    echo "ERROR: No 'Developer ID Application' codesigning identity found." >&2
    exit 1
fi
echo "==> Using signing identity: $CERT"

sign_item() {
    local target="$1"
    codesign --force --options runtime --timestamp \
        "${KEYCHAIN_ARGS[@]}" \
        --entitlements "$ENTITLEMENTS" \
        --sign "$CERT" \
        "$target"
}

do_sign_app() {
    echo "==> Checking for broken symlinks inside $APP_PATH"
    BROKEN="$(find -L "$APP_PATH" -type l || true)"
    if [ -n "$BROKEN" ]; then
        echo "ERROR: Broken symlinks found in $APP_PATH:" >&2
        echo "$BROKEN" >&2
        exit 1
    fi

    echo "==> Cleaning extended attributes on $APP_PATH"
    xattr -cr "$APP_PATH"

    echo "==> 1. Signing nested Mach-O binaries inside Frameworks & Resources"
    python3 - "$APP_PATH" "$CERT" "$ENTITLEMENTS" "${CODESIGN_KEYCHAIN:-}" <<'PY'
import os, subprocess, sys

app, cert, ent, keychain = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
machos = []
for sub in ("Contents/Frameworks", "Contents/Resources"):
    base = os.path.join(app, sub)
    if not os.path.isdir(base):
        continue
    for root, _, files in os.walk(base):
        for f in files:
            p = os.path.join(root, f)
            if os.path.islink(p):
                continue
            out = subprocess.check_output(["file", "-b", p]).decode()
            if "Mach-O" in out:
                machos.append(p)

machos.sort(key=lambda p: p.count(os.sep), reverse=True)
print(f"Found {len(machos)} nested Mach-O files to sign")
kc_args = ["--keychain", keychain] if keychain else []
for p in machos:
    subprocess.run(
        ["codesign", "--force", "--options", "runtime", "--timestamp", *kc_args,
         "--entitlements", ent, "--sign", cert, p],
        check=True,
    )
PY

    echo "==> 2. Signing nested .framework bundles (if any)"
    find "$APP_PATH/Contents/Frameworks" -type d -name "*.framework" -print0 | while IFS= read -r -d '' fw; do
        sign_item "$fw"
    done

    echo "==> 3. Signing nested helper app CalinsQRReader.app"
    QR_APP="$APP_PATH/Contents/Helpers/CalinsQRReader.app"
    if [ -d "$QR_APP" ]; then
        sign_item "$QR_APP/Contents/MacOS/CalinsQRReader"
        sign_item "$QR_APP"
    fi

    echo "==> 4. Signing main executable and outer .app bundle"
    sign_item "$APP_PATH/Contents/MacOS/run_electrum_nmc"
    sign_item "$APP_PATH"

    echo "==> 5. Verifying strict code signature on $APP_PATH"
    codesign --verify --deep --strict --verbose=2 "$APP_PATH"
    codesign -dvv "$APP_PATH" 2>&1 | grep -E "Authority=|TeamIdentifier=|Identifier=|Runtime|Timestamp"
}

do_make_dmg() {
    echo "==> Creating DMG $DMG_PATH from $APP_PATH"
    STAGE_DIR="$(mktemp -d)"
    trap 'rm -rf "$STAGE_DIR"' RETURN
    cp -R "$APP_PATH" "$STAGE_DIR/"
    ln -s /Applications "$STAGE_DIR/Applications"
    rm -f "$DMG_PATH"
    hdiutil create -volname "Electrum-NMC" -srcfolder "$STAGE_DIR" -ov -format UDZO "$DMG_PATH"

    echo "==> Signing DMG $DMG_PATH"
    codesign --force --timestamp "${KEYCHAIN_ARGS[@]}" --sign "$CERT" "$DMG_PATH"
    codesign --verify --verbose=2 "$DMG_PATH"
}

case "$MODE" in
    sign-app)
        do_sign_app
        ;;
    make-dmg)
        do_make_dmg
        ;;
    all)
        do_sign_app
        do_make_dmg
        ;;
    *)
        echo "Usage: $0 [sign-app|make-dmg|all] [APP_PATH] [DMG_PATH]" >&2
        exit 1
        ;;
esac
