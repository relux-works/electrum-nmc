# Syncing Electrum-NMC with Future Upstream Electrum Releases

Because Electrum-NMC keeps 90%+ of its Namecoin logic isolated in `electrum/nmc/` and `electrum/gui/qt/nmc/`, and touches upstream `electrum/` files only through small `# --- NMC-HOOK: <id> --- ... # --- END NMC-HOOK ---` markers, upgrading to a new `spesmilo/electrum` release (e.g. `4.9.0`, `5.0.0`) is straightforward and repeatable.

## Branch Topology

- `upstream-electrum`: Exact mirror of the `spesmilo/electrum` release tag we are currently based on (zero Namecoin commits).
- `nmc/auxpow`: Clean AuxPoW + Namecoin network/header layer directly atop `upstream-electrum`.
- `main`: Active Electrum-NMC development branch (includes `nmc/auxpow` + Namecoin core engine + PyQt6 GUI + Docker infra + CI/macOS release).
- `legacy/4.1.0`: Archived historical Electrum-NMC 4.1.0 branch for reference.

## Upgrade Playbook (e.g. `4.8.4` → `4.9.0`)

1. Fetch upstream tag and fast-forward `upstream-electrum`:
   ```bash
   git fetch spesmilo --tags
   git checkout upstream-electrum
   git merge --ff-only 4.9.0
   ```
2. Update `nmc/auxpow` onto the new `upstream-electrum`:
   ```bash
   git checkout nmc/auxpow
   git merge upstream-electrum
   # Resolve any conflicts inside # --- NMC-HOOK: ... --- regions
   pytest tests/nmc/test_auxpow.py
   ```
3. Merge `nmc/auxpow` into `main` (or merge `upstream-electrum` directly into `main`):
   ```bash
   git checkout main
   git merge nmc/auxpow
   ```
4. Review every `# --- NMC-HOOK:` site listed in `docs/UPSTREAM_HOOKS.md` and run the full verification suite:
   ```bash
   python3 scripts/check_upstream_diff.py --base upstream-electrum
   python3 -m pytest tests/nmc/
   QT_QPA_PLATFORM=offscreen python3 -m pytest tests/nmc/test_qt_smoke.py
   ```
5. Optionally refresh `checkpoints.json` cryptographically:
   ```bash
   python3 scripts/generate_checkpoints.py
   ```
6. Tag and release (`v4.9.0-nmc.1`) to trigger GitHub Actions CI (including Regtest Docker E2E) and signed/notarized macOS `.dmg` release.
