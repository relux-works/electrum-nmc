#!/usr/bin/env python3
"""CI Gate: Enforce the Electrum-NMC upstream hook budget.

Measures every file modified outside the isolated Namecoin overlay directories
(`electrum/nmc/`, `electrum/gui/qt/nmc/`, `tests/nmc/`, `tests/regtest/`,
`infra/`, `scripts/`, `docs/`, `.github/`, `contrib/osx/`) relative to the
`upstream-electrum` base commit/branch, and enforces:
  1. Maximum number of modified upstream files
  2. Maximum total changed code lines (excluding `# --- NMC-HOOK` / `# --- END NMC-HOOK` markers)
  3. Every modified upstream `.py` file contains `# --- NMC-HOOK:` markers
"""

import argparse
import os
import re
import subprocess
import sys
from typing import List, Tuple

ALLOWED_OVERLAY_PREFIXES = (
    'electrum/nmc/',
    'electrum/gui/qt/nmc/',
    'tests/nmc/',
    'tests/regtest/',
    'infra/',
    'scripts/',
    'docs/',
    '.github/',
    'contrib/osx/',
)

ALLOWED_ROOT_FILES = (
    'README.md',
    'RELEASE-NOTES',
    'pyproject.toml',
)

MARKER_RE = re.compile(r'^[+-]\s*#\s*---\s*(END\s+)?NMC-HOOK\b')


def is_overlay_path(path: str) -> bool:
    if path in ALLOWED_ROOT_FILES:
        return True
    return any(path.startswith(prefix) for prefix in ALLOWED_OVERLAY_PREFIXES)


def resolve_base_ref(base: str) -> str:
    candidates = [base, f'origin/{base}', 'refs/tags/4.8.4', '4.8.4']
    for ref in candidates:
        res = subprocess.run(
            ['git', 'rev-parse', '--verify', '--quiet', ref],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        if res.returncode == 0:
            return ref
    raise RuntimeError(
        f"Could not find upstream base ref (tried {', '.join(candidates)}). "
        "Fetch `upstream-electrum` branch or pass --base <ref>."
    )


def get_changed_files(base_ref: str) -> List[str]:
    res = subprocess.run(
        ['git', 'diff', '--name-only', f'{base_ref}...HEAD'],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def count_code_diff_lines(base_ref: str, path: str) -> Tuple[int, int, int]:
    """Return (added_code_lines, deleted_code_lines, marker_lines) for path."""
    res = subprocess.run(
        ['git', 'diff', '-U0', f'{base_ref}...HEAD', '--', path],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    added = deleted = markers = 0
    for line in res.stdout.splitlines():
        if line.startswith('+++') or line.startswith('---') or line.startswith('@@'):
            continue
        if MARKER_RE.match(line):
            markers += 1
            continue
        if line.startswith('+'):
            added += 1
        elif line.startswith('-'):
            deleted += 1
    return added, deleted, markers


def extract_hook_ids(path: str) -> List[str]:
    if not path.endswith('.py') or not os.path.exists(path):
        return []
    with open(path, 'r', encoding='utf-8') as f:
        return re.findall(r'#\s*---\s*NMC-HOOK:\s*([^\s-]+)', f.read())


def main() -> int:
    parser = argparse.ArgumentParser(description='Enforce Electrum-NMC upstream hook budget')
    parser.add_argument('--base', default='upstream-electrum', help='Upstream base git ref')
    parser.add_argument('--max-files', type=int, default=28, help='Max modified upstream files')
    parser.add_argument('--max-lines', type=int, default=550, help='Max changed code lines in upstream files')
    parser.add_argument('--write-doc', default='', help='Optional path to write docs/UPSTREAM_HOOKS.md')
    args = parser.parse_args()

    base_ref = resolve_base_ref(args.base)
    files = get_changed_files(base_ref)

    upstream_rows = []
    overlay_files = 0
    for path in files:
        if is_overlay_path(path):
            overlay_files += 1
        else:
            added, deleted, markers = count_code_diff_lines(base_ref, path)
            hooks = extract_hook_ids(path)
            upstream_rows.append((added, deleted, markers, path, hooks))

    total_added = sum(r[0] for r in upstream_rows)
    total_deleted = sum(r[1] for r in upstream_rows)
    total_changed = total_added + total_deleted

    print(f"Base ref: {base_ref}")
    print(f"Overlay files (isolated): {overlay_files}")
    print(f"Modified upstream files:  {len(upstream_rows)} (budget <= {args.max_files})")
    print(f"Changed upstream code:    +{total_added} / -{total_deleted} = {total_changed} lines (budget <= {args.max_lines})")
    print()

    missing_markers = []
    upstream_rows.sort(key=lambda r: -(r[0] + r[1]))
    for added, deleted, _markers, path, hooks in upstream_rows:
        if path.endswith('.py') and not hooks:
            missing_markers.append(path)
            note = " [MISSING NMC-HOOK MARKER]"
        else:
            note = f" ({len(hooks)} hooks)" if hooks else ""
        print(f"  +{added:3d} / -{deleted:3d}  {path}{note}")

    if args.write_doc:
        lines = [
            "# Upstream Electrum Hook Registry",
            "",
            f"Base upstream Electrum ref: `{base_ref}` (`spesmilo/electrum 4.8.4`).",
            "",
            f"- **Isolated overlay files** (`electrum/nmc/`, `electrum/gui/qt/nmc/`, `tests/`, `infra/`, `scripts/`, `docs/`, `.github/`, `contrib/osx/`): **{overlay_files}**",
            f"- **Modified upstream files:** **{len(upstream_rows)}** (CI budget ≤ {args.max_files})",
            f"- **Changed upstream code lines (excluding hook markers):** **+{total_added} / -{total_deleted} ({total_changed} lines)** (CI budget ≤ {args.max_lines})",
            "",
            "| Upstream File | Diff (+/- code lines) | Hook IDs |",
            "| :--- | :---: | :--- |",
        ]
        for added, deleted, _markers, path, hooks in upstream_rows:
            hook_str = ", ".join(f"`{h}`" for h in hooks) if hooks else "—"
            lines.append(f"| `{path}` | `+{added}/-{deleted}` | {hook_str} |")
        lines.append("")
        os.makedirs(os.path.dirname(args.write_doc), exist_ok=True)
        with open(args.write_doc, 'w', encoding='utf-8') as f:
            f.write("\n".join(lines))
        print(f"\nWrote hook registry to {args.write_doc}")

    failed = False
    if len(upstream_rows) > args.max_files:
        print(f"\nFAIL: Modified upstream files ({len(upstream_rows)}) exceed budget ({args.max_files})", file=sys.stderr)
        failed = True
    if total_changed > args.max_lines:
        print(f"\nFAIL: Changed upstream code lines ({total_changed}) exceed budget ({args.max_lines})", file=sys.stderr)
        failed = True
    if missing_markers:
        print(f"\nFAIL: Missing `# --- NMC-HOOK:` marker in: {', '.join(missing_markers)}", file=sys.stderr)
        failed = True

    if failed:
        return 1
    print("\nPASS: Upstream hook budget satisfied.")
    return 0


if __name__ == '__main__':
    sys.exit(main())
