#!/usr/bin/env bash
# End-to-end smoke test for a PyInstaller-bundled Electrum-NMC.app on macOS.
# Verifies:
#   1. CLI `--offline version`
#   2. Encrypted default_wallet -> GUI Wizard startup stays alive with zero tracebacks
#   3. Existing unencrypted wallet -> Qt Main Window reaches main loop with zero tracebacks
#   4. Optional PYZ TOC audit (when PYTHON_BIN has PyInstaller installed)

set -euo pipefail

APP_PATH="${1:?Usage: $0 path/to/Electrum-NMC.app}"
BIN="${APP_PATH}/Contents/MacOS/Electrum-NMC"
test -x "${BIN}"

TMPD="$(mktemp -d)"
cleanup() {
    rm -rf "${TMPD}"
}
trap cleanup EXIT

echo "[smoke] 1/4 CLI version check..."
"${BIN}" --offline -D "${TMPD}/cli" version

echo "[smoke] 2/4 Bundled GUI Wizard startup (encrypted default_wallet, offscreen Qt6)..."
mkdir -p "${TMPD}/wiz/wallets"
cat > "${TMPD}/wiz/config" <<'JSON'
{"config_version": 3, "terms_of_use_accepted": true}
JSON
"${BIN}" --offline -D "${TMPD}/wiz" create -w "${TMPD}/wiz/wallets/default_wallet" --encrypt_file true --password "smoke-test-pw" >/dev/null
WIZ_LOG="${TMPD}/wizard.log"
QT_QPA_PLATFORM=offscreen "${BIN}" -v --offline -D "${TMPD}/wiz" >"${WIZ_LOG}" 2>&1 &
WIZ_PID=$!
sleep 4
if ! kill -0 "${WIZ_PID}" 2>/dev/null; then
    echo "ERROR: Bundled Electrum-NMC GUI Wizard exited prematurely!" >&2
    cat "${WIZ_LOG}" >&2
    exit 1
fi
kill "${WIZ_PID}" 2>/dev/null || true
wait "${WIZ_PID}" 2>/dev/null || true
if grep -E "Traceback|ModuleNotFoundError|exception caught by crash reporter" "${WIZ_LOG}"; then
    echo "ERROR: Exception detected during bundled GUI Wizard startup!" >&2
    cat "${WIZ_LOG}" >&2
    exit 1
fi
echo "[smoke] GUI Wizard stayed alive with zero tracebacks."

echo "[smoke] 3/4 Bundled GUI Main Window startup (open wallet, offscreen Qt6)..."
mkdir -p "${TMPD}/main/wallets"
cat > "${TMPD}/main/config" <<'JSON'
{"config_version": 3, "terms_of_use_accepted": true}
JSON
"${BIN}" --offline -D "${TMPD}/main" create -w "${TMPD}/main/wallets/default_wallet" >/dev/null
MAIN_LOG="${TMPD}/main.log"
QT_QPA_PLATFORM=offscreen "${BIN}" -v --offline -D "${TMPD}/main" -w "${TMPD}/main/wallets/default_wallet" >"${MAIN_LOG}" 2>&1 &
MAIN_PID=$!
sleep 4
if ! kill -0 "${MAIN_PID}" 2>/dev/null; then
    echo "ERROR: Bundled Electrum-NMC Main Window exited prematurely!" >&2
    cat "${MAIN_LOG}" >&2
    exit 1
fi
kill "${MAIN_PID}" 2>/dev/null || true
wait "${MAIN_PID}" 2>/dev/null || true
if grep -E "Traceback|ModuleNotFoundError|exception caught by crash reporter" "${MAIN_LOG}"; then
    echo "ERROR: Exception detected during bundled Main Window startup!" >&2
    cat "${MAIN_LOG}" >&2
    exit 1
fi
if ! grep -q "starting Qt main loop" "${MAIN_LOG}"; then
    echo "ERROR: Main Window never reached 'starting Qt main loop'!" >&2
    cat "${MAIN_LOG}" >&2
    exit 1
fi
echo "[smoke] Main Window reached Qt main loop cleanly."

if [ -n "${PYTHON_BIN:-}" ]; then
    echo "[smoke] 4/4 Auditing PYZ archive TOC..."
    "${PYTHON_BIN}" - "${BIN}" <<'PY'
import sys
from PyInstaller.archive.readers import CArchiveReader

pkg = CArchiveReader(sys.argv[1])
pyz = pkg.open_embedded_archive("PYZ.pyz")
bundled = set(pyz.toc.keys())
required = (
    "electrum.gui.common_qt.plugins",
    "electrum.gui.qt.wizard.wallet",
    "electrum.gui.qt.nmc.main_window_mixin",
    "electrum.hw_wallet.qt",
    "electrum.plugins.trustedcoin.qt",
    "electrum.nmc.commands_mixin",
)
missing = [m for m in required if m not in bundled]
if missing:
    raise SystemExit(f"ERROR: Missing required modules in PYZ.pyz: {missing}")
print(f"[smoke] PYZ audit PASS ({len(bundled)} modules bundled, all required electrum modules present).")
PY
else
    echo "[smoke] 4/4 Skipping PYZ TOC audit (PYTHON_BIN not set)."
fi

echo "[smoke] ALL BUNDLE SMOKE TESTS PASSED!"
