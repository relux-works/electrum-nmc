# -*- mode: python -*-
"""PyInstaller spec for Electrum-NMC (macOS arm64 / x86_64, PyQt6, Electrum 4.8.4)."""

import os
import sys
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

PACKAGE_NAME = 'Electrum-NMC.app'
PYPKG = 'electrum'
MAIN_SCRIPT = 'run_electrum'
PROJECT_ROOT = os.path.abspath(".")
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
os.environ["PYTHONPATH"] = (
    PROJECT_ROOT + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
)
ICONS_FILE = f"{PROJECT_ROOT}/{PYPKG}/nmc/icons/electrum_nmc.icns"

VERSION = os.environ.get("ELECTRUM_VERSION", "4.8.4")
TARGET_ARCH = os.environ.get("NMC_TARGET_ARCH") or None

block_cipher = None


def _optional_data_files(pkg: str):
    try:
        return collect_data_files(pkg)
    except Exception:
        return []


def _optional_metadata(pkg: str):
    try:
        return copy_metadata(pkg)
    except Exception:
        return []


def _optional_submodules(pkg: str):
    try:
        return collect_submodules(pkg)
    except Exception:
        return []


def _walk_electrum_submodules(rel_dir: str, *, exclude_basenames=()) -> list:
    """Deterministically collect all Python modules under a repo-relative package directory.

    Unlike PyInstaller's `collect_submodules()`, this does not silently return [] if an
    isolated subprocess cannot import `electrum` or if an optional dependency is absent.
    """
    base_dir = os.path.join(PROJECT_ROOT, rel_dir)
    if not os.path.isdir(base_dir):
        return []
    found = []
    for dirpath, dirnames, filenames in os.walk(base_dir):
        dirnames[:] = [d for d in sorted(dirnames) if d != '__pycache__']
        for fn in sorted(filenames):
            if not fn.endswith('.py'):
                continue
            if fn in exclude_basenames:
                continue
            rel_file = os.path.relpath(os.path.join(dirpath, fn), PROJECT_ROOT)
            mod = rel_file[:-3].replace(os.sep, '.')
            if mod.endswith('.__init__'):
                mod = mod[:-9]
            found.append(mod)
    return found


hiddenimports = [
    'cbor2',
    'electrum_ecc',
    'certifi',
    'electrum.gui',
    'electrum.gui.default_lang',
    'electrum.gui.messages',
    'electrum.gui.stdio',
    'electrum.gui.text',
]
hiddenimports += _optional_submodules('pkg_resources')
hiddenimports += _walk_electrum_submodules('electrum/nmc')
hiddenimports += _walk_electrum_submodules('electrum/gui/common_qt')
hiddenimports += _walk_electrum_submodules('electrum/gui/qt')
hiddenimports += _walk_electrum_submodules('electrum/hw_wallet')
hiddenimports += _walk_electrum_submodules('electrum/plugins', exclude_basenames=('qml.py',))
hiddenimports += _walk_electrum_submodules('electrum/qrreader')
hiddenimports += _walk_electrum_submodules('electrum/utils')
hiddenimports += _walk_electrum_submodules('electrum/_vendor')
hiddenimports = sorted(set(hiddenimports))

for _req_mod in (
    'electrum.gui.common_qt.plugins',
    'electrum.gui.qt.wizard.wallet',
    'electrum.gui.qt.nmc.main_window_mixin',
    'electrum.hw_wallet.qt',
    'electrum.plugins.trustedcoin.qt',
    'electrum.nmc.commands_mixin',
):
    assert _req_mod in hiddenimports, f"Missing required hiddenimport: {_req_mod}"

binaries = []
binaries += [b for b in collect_dynamic_libs('PyQt6') if 'macstyle' in b[0]]
binaries += collect_dynamic_libs('electrum_ecc')

datas = [
    (f"{PROJECT_ROOT}/{PYPKG}/*.json", PYPKG),
    (f"{PROJECT_ROOT}/{PYPKG}/lnwire/*.csv", f"{PYPKG}/lnwire"),
    (f"{PROJECT_ROOT}/{PYPKG}/wordlist/english.txt", f"{PYPKG}/wordlist"),
    (f"{PROJECT_ROOT}/{PYPKG}/wordlist/slip39.txt", f"{PYPKG}/wordlist"),
    (f"{PROJECT_ROOT}/{PYPKG}/chains", f"{PYPKG}/chains"),
    (f"{PROJECT_ROOT}/{PYPKG}/nmc/chains", f"{PYPKG}/nmc/chains"),
    (f"{PROJECT_ROOT}/{PYPKG}/nmc/icons", f"{PYPKG}/nmc/icons"),
    (f"{PROJECT_ROOT}/{PYPKG}/nmc/tld_list.json", f"{PYPKG}/nmc"),
    (f"{PROJECT_ROOT}/{PYPKG}/nmc/bip39_wallet_formats.json", f"{PYPKG}/nmc"),
    (f"{PROJECT_ROOT}/{PYPKG}/plugins", f"{PYPKG}/plugins"),
    (f"{PROJECT_ROOT}/{PYPKG}/gui/icons", f"{PYPKG}/gui/icons"),
    (f"{PROJECT_ROOT}/{PYPKG}/gui/fonts", f"{PYPKG}/gui/fonts"),
]
if os.path.isdir(f"{PROJECT_ROOT}/{PYPKG}/locale"):
    datas.append((f"{PROJECT_ROOT}/{PYPKG}/locale", f"{PYPKG}/locale"))

datas += collect_data_files(f"{PYPKG}.plugins")
datas += collect_data_files('certifi')
datas += _optional_data_files('electrum_ecc')
for opt_pkg in ('trezorlib', 'safetlib', 'ckcc', 'bitbox02'):
    datas += _optional_data_files(opt_pkg)
for opt_meta in ('slip10', 'trezor', 'electrum_ecc'):
    datas += _optional_metadata(opt_meta)

excludes = [
    "PyQt6.QtBluetooth",
    "PyQt6.QtDesigner",
    "PyQt6.QtNfc",
    "PyQt6.QtPositioning",
    "PyQt6.QtQml",
    "PyQt6.QtQuick",
    "PyQt6.QtQuick3D",
    "PyQt6.QtQuickWidgets",
    "PyQt6.QtRemoteObjects",
    "PyQt6.QtSensors",
    "PyQt6.QtSerialPort",
    "PyQt6.QtSpatialAudio",
    "PyQt6.QtSql",
    "PyQt6.QtTest",
    "PyQt6.QtTextToSpeech",
    "PyQt6.QtWebChannel",
    "PyQt6.QtWebSockets",
    "PyQt6.QtXml",
]

a = Analysis(
    [
        f"{PROJECT_ROOT}/{MAIN_SCRIPT}",
        f"{PROJECT_ROOT}/{PYPKG}/gui/qt/main_window.py",
        f"{PROJECT_ROOT}/{PYPKG}/gui/qt/qrreader/qtmultimedia/camera_dialog.py",
        f"{PROJECT_ROOT}/{PYPKG}/gui/qt/nmc/main_window_mixin.py",
        f"{PROJECT_ROOT}/{PYPKG}/gui/qt/nmc/configure_name_dialog.py",
        f"{PROJECT_ROOT}/{PYPKG}/gui/qt/nmc/configure_dns_dialog.py",
        f"{PROJECT_ROOT}/{PYPKG}/gui/qt/nmc/uno_list.py",
        f"{PROJECT_ROOT}/{PYPKG}/gui/text.py",
        f"{PROJECT_ROOT}/{PYPKG}/util.py",
        f"{PROJECT_ROOT}/{PYPKG}/wallet.py",
        f"{PROJECT_ROOT}/{PYPKG}/simple_config.py",
        f"{PROJECT_ROOT}/{PYPKG}/bitcoin.py",
        f"{PROJECT_ROOT}/{PYPKG}/dnssec.py",
        f"{PROJECT_ROOT}/{PYPKG}/commands.py",
    ],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    excludes=excludes,
)

for d in list(a.datas):
    if 'pyconfig' in d[0]:
        a.datas.remove(d)
        break

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name='Electrum-NMC',
    debug=False,
    strip=False,
    upx=False,
    icon=ICONS_FILE,
    console=False,
    target_arch=TARGET_ARCH,
)

app = BUNDLE(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    version=VERSION,
    name=PACKAGE_NAME,
    icon=ICONS_FILE,
    bundle_identifier='works.relux.electrum-nmc',
    info_plist={
        'CFBundleName': 'Electrum-NMC',
        'CFBundleDisplayName': 'Electrum-NMC',
        'CFBundleShortVersionString': VERSION,
        'CFBundleVersion': VERSION,
        'NSHighResolutionCapable': True,
        'NSSupportsAutomaticGraphicsSwitching': True,
        'CFBundleURLTypes': [
            {
                'CFBundleURLName': 'namecoin',
                'CFBundleURLSchemes': ['namecoin'],
            }
        ],
        'LSMinimumSystemVersion': '12.0',
        'NSCameraUsageDescription': 'Electrum-NMC would like to access the camera to scan for QR codes.',
    },
)
