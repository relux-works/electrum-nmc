# -*- mode: python ; coding: utf-8 -*-

import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, collect_dynamic_libs

PACKAGE = 'Electrum-NMC'
MAIN_SCRIPT = 'run_electrum_nmc'
ROOT = os.path.abspath('.')
ELECTRUM_PKG_PARENT = os.path.join(ROOT, 'electrum_nmc')
ELECTRUM_PKG = os.path.join(ELECTRUM_PKG_PARENT, 'electrum')
ICONS_FILE = os.path.join(ELECTRUM_PKG, 'gui', 'icons', 'electrum_nmc.icns')

# Ensure PyInstaller finds `electrum` top-level package via electrum_nmc/electrum
sys.path.insert(0, ELECTRUM_PKG_PARENT)

VERSION = os.environ.get('ELECTRUM_NMC_BUNDLE_VERSION', '4.1.0')
for i, x in enumerate(sys.argv):
    if x == '--name' and i + 1 < len(sys.argv):
        VERSION = sys.argv[i + 1]
        break

block_cipher = None

hiddenimports = [
    'PyQt5.QtPrintSupport',
    'PyQt5.QtSvg',
    'cbor2',
    'qdarkstyle',
    'certifi',
    'aiorpcx',
    'aiohttp',
    'aiohttp_socks',
    'python_socks',
    'qrcode',
    'bitstring',
    'google.protobuf',
    'google.protobuf.descriptor',
    'google.protobuf.message',
    'google.protobuf.reflection',
    'google.protobuf.descriptor_pb2',
]
hiddenimports += collect_submodules(
    'electrum',
    filter=lambda name: not any(
        bad in name for bad in ('.kivy', '.tests', '.null_impl', '.scripts', '.plot')
    ),
)
hiddenimports += collect_submodules('dns')
hiddenimports += collect_submodules('cryptography')
hiddenimports += collect_submodules('bitstring')
hiddenimports += collect_submodules('bitarray')
hiddenimports += collect_submodules('tibs')
hiddenimports += collect_submodules('aiorpcx')
hiddenimports += collect_submodules('aiohttp_socks')
hiddenimports += collect_submodules('python_socks')
hiddenimports += collect_submodules('cbor2')
hiddenimports += collect_submodules('qrcode')

datas = [
    (os.path.join(ELECTRUM_PKG, '*.json'), 'electrum'),
    (os.path.join(ELECTRUM_PKG, 'lnwire', '*.csv'), 'electrum/lnwire'),
    (os.path.join(ELECTRUM_PKG, 'wordlist', '*.txt'), 'electrum/wordlist'),
    (os.path.join(ELECTRUM_PKG, 'locale'), 'electrum/locale'),
    (os.path.join(ELECTRUM_PKG, 'gui', 'icons'), 'electrum/gui/icons'),
    (os.path.join(ELECTRUM_PKG, 'plugins'), 'electrum/plugins'),
]
datas += collect_data_files('certifi')
datas += collect_data_files('qdarkstyle')

# Note: CalinsQRReader.app is copied to Contents/Helpers/ after BUNDLE so macOS
# code signing & notarization stay completely clean (no __dot__app symlinks).

binaries = [
    (os.path.join(ROOT, 'contrib', 'osx', 'libsecp256k1.0.dylib'), 'electrum'),
    (os.path.join(ROOT, 'contrib', 'osx', 'libusb-1.0.dylib'), '.'),
]
binaries += [b for b in collect_dynamic_libs('PyQt5') if 'macstyle' in b[0].lower()]

a = Analysis(
    [os.path.join(ROOT, MAIN_SCRIPT)],
    pathex=[ELECTRUM_PKG_PARENT, ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'kivy', 'electrum.tests', 'electrum.null_impl'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# Remove unnecessary __pycache__, .ui files, or unused Qt frameworks from datas & binaries
qt_bins2remove = ('qtweb', 'qt3d', 'qtgame', 'qtdesigner', 'qtquick', 'qtlocation', 'qttest', 'qtxml', 'qtqml', 'qtmultimedia', 'qtsensors', 'qtbluetooth', 'qtpositioning', 'qtnfc', 'qtserialport')
a.datas = [
    d for d in a.datas
    if '__pycache__' not in d[0]
    and not d[0].endswith('.pyc')
    and 'pyconfig' not in d[0]
    and not any(r in d[0].lower() for r in qt_bins2remove)
]
a.binaries = [
    x for x in a.binaries
    if not any(r in x[0].lower() for r in qt_bins2remove)
]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=MAIN_SCRIPT,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch='arm64',
    icon=ICONS_FILE,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name=PACKAGE,
)

app = BUNDLE(
    coll,
    name=PACKAGE + '.app',
    icon=ICONS_FILE,
    bundle_identifier='org.namecoin.electrum-nmc',
    version=VERSION,
    info_plist={
        'CFBundleName': PACKAGE,
        'CFBundleDisplayName': PACKAGE,
        'CFBundleShortVersionString': VERSION,
        'CFBundleVersion': VERSION,
        'NSHighResolutionCapable': True,
        'NSSupportsAutomaticGraphicsSwitching': True,
        'NSCameraUsageDescription': 'Electrum-NMC uses the camera to scan QR codes.',
        'CFBundleURLTypes': [
            {
                'CFBundleURLName': 'namecoin',
                'CFBundleURLSchemes': ['namecoin'],
            },
            {
                'CFBundleURLName': 'bitcoin',
                'CFBundleURLSchemes': ['bitcoin'],
            },
        ],
    },
)
