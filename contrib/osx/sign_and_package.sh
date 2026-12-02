#!/usr/bin/env bash
# Inside-out macOS Hardened Runtime code signing, DMG packaging, and Apple notarization.
set -euo pipefail

APP_PATH="${1:?Usage: sign_and_package.sh <path/to/Electrum-NMC.app> <output.dmg> <output.app.zip>}"
DMG_PATH="${2:?Missing output DMG path}"
ZIP_PATH="${3:?Missing output app zip path}"
ENTITLEMENTS="${ENTITLEMENTS:-contrib/osx/entitlements_nmc.plist}"
SIGN_IDENTITY="${SIGN_IDENTITY:?SIGN_IDENTITY environment variable must be set}"

echo "[sign] Signing nested binaries inside-out: ${APP_PATH}"

# 1. Sign all nested Mach-O libraries and executables (excluding the main launcher, signed with .app).
# Pass --entitlements only to Mach-O executables (not .dylib/.so shared libraries).
MAIN_BIN="${APP_PATH}/Contents/MacOS/Electrum-NMC"
while IFS= read -r -d '' bin; do
    if [ "${bin}" = "${MAIN_BIN}" ]; then
        continue
    fi
    FTYPE="$(file -b "${bin}")"
    if echo "${FTYPE}" | grep -q "Mach-O"; then
        if echo "${FTYPE}" | grep -q "executable"; then
            codesign --force --timestamp --options runtime \
                --entitlements "${ENTITLEMENTS}" \
                --sign "${SIGN_IDENTITY}" \
                "${bin}"
        else
            codesign --force --timestamp --options runtime \
                --sign "${SIGN_IDENTITY}" \
                "${bin}"
        fi
    fi
done < <(find "${APP_PATH}/Contents" -type f \( -name "*.dylib" -o -name "*.so" -o -perm +111 \) -print0)

# 2. Sign nested .framework and .app bundles (deepest first, BSD-safe via python3)
while IFS= read -r -d '' bundle; do
    if [[ "${bundle}" == *.app ]]; then
        codesign --force --timestamp --options runtime \
            --entitlements "${ENTITLEMENTS}" \
            --sign "${SIGN_IDENTITY}" \
            "${bundle}"
    else
        codesign --force --timestamp --options runtime \
            --sign "${SIGN_IDENTITY}" \
            "${bundle}"
    fi
done < <(python3 - "${APP_PATH}/Contents" <<'PY'
import os, sys
root = sys.argv[1]
bundles = []
for dirpath, dirnames, _ in os.walk(root):
    for d in dirnames:
        full = os.path.join(dirpath, d)
        if d.endswith((".framework", ".app")) and not os.path.islink(full):
            bundles.append(full)
bundles.sort(key=lambda p: p.count(os.sep), reverse=True)
for b in bundles:
    sys.stdout.write(b + "\0")
PY
)

# 3. Sign main .app bundle
codesign --force --timestamp --options runtime \
    --entitlements "${ENTITLEMENTS}" \
    --sign "${SIGN_IDENTITY}" \
    "${APP_PATH}"

echo "[sign] Verifying .app signature..."
codesign --verify --deep --strict --verbose=2 "${APP_PATH}"

# 4. Notarize and staple the .app bundle (via zip)
echo "[notarize] Archiving .app for notarization -> ${ZIP_PATH}"
ditto -c -k --keepParent "${APP_PATH}" "${ZIP_PATH}"

xcrun notarytool submit "${ZIP_PATH}" \
    --key "${ASC_KEY_PATH:?ASC_KEY_PATH required}" \
    --key-id "${ASC_KEY_ID:?ASC_KEY_ID required}" \
    --issuer "${ASC_ISSUER_ID:?ASC_ISSUER_ID required}" \
    --wait

echo "[notarize] Stapling ticket to .app..."
xcrun stapler staple "${APP_PATH}"
xcrun stapler validate "${APP_PATH}"
spctl --assess --type execute --verbose=4 "${APP_PATH}"

# Re-create final distributable .app.zip WITH stapled notarization ticket inside!
rm -f "${ZIP_PATH}"
ditto -c -k --keepParent "${APP_PATH}" "${ZIP_PATH}"

# 5. Create DMG with Applications symlink, sign, notarize, and staple DMG
echo "[dmg] Creating DMG -> ${DMG_PATH}"
STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "${STAGE_DIR}"' EXIT
cp -R "${APP_PATH}" "${STAGE_DIR}/Electrum-NMC.app"
ln -s /Applications "${STAGE_DIR}/Applications"
rm -f "${DMG_PATH}"
hdiutil create -volname "Electrum-NMC" \
    -srcfolder "${STAGE_DIR}" \
    -ov -format UDZO \
    "${DMG_PATH}"

echo "[dmg] Signing DMG..."
codesign --force --timestamp --sign "${SIGN_IDENTITY}" "${DMG_PATH}"
codesign --verify --verbose=2 "${DMG_PATH}"

echo "[dmg] Notarizing DMG..."
xcrun notarytool submit "${DMG_PATH}" \
    --key "${ASC_KEY_PATH}" \
    --key-id "${ASC_KEY_ID}" \
    --issuer "${ASC_ISSUER_ID}" \
    --wait

echo "[dmg] Stapling ticket to DMG..."
xcrun stapler staple "${DMG_PATH}"
xcrun stapler validate "${DMG_PATH}"

echo "[done] Signed, notarized, and stapled: ${DMG_PATH} and ${ZIP_PATH}"
