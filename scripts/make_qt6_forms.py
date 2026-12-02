#!/usr/bin/env python3
"""Compile Namecoin Qt Designer .ui forms to PyQt6 Python modules."""

import glob
import os
import re
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
FORMS_DIR = os.path.join(ROOT, 'electrum', 'gui', 'qt', 'nmc', 'forms')

CUSTOM_WIDGET_IMPORTS = (
    'qpaytoedit',
    'qvalidatedlineedit',
)


def compile_forms() -> None:
    ui_files = sorted(glob.glob(os.path.join(FORMS_DIR, '*.ui')))
    if not ui_files:
        raise RuntimeError(f"No .ui files found in {FORMS_DIR}")

    for ui_path in ui_files:
        py_path = os.path.splitext(ui_path)[0] + '.py'
        subprocess.run(
            [sys.executable, '-m', 'PyQt6.uic.pyuic', ui_path, '-o', py_path],
            check=True,
        )
        with open(py_path, 'r', encoding='utf-8') as f:
            code = f.read()
        # Convert bare promoted-widget imports to package-relative imports
        for mod in CUSTOM_WIDGET_IMPORTS:
            code = re.sub(rf'^from {mod} import ', f'from .{mod} import ', code, flags=re.MULTILINE)
        with open(py_path, 'w', encoding='utf-8') as f:
            f.write(code)
        print(f"Compiled {os.path.basename(ui_path)} -> {os.path.basename(py_path)}")


if __name__ == '__main__':
    compile_forms()
