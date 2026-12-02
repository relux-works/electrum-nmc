# Electrum-NMC (Modern Core on Electrum 4.8.4)

Lightweight Namecoin SPV wallet and `.bit` / `id/` name management client built on modern **`spesmilo/electrum 4.8.4`** (`Python 3.11+`, `PyQt6`, `electrum_ecc`, `aiorpcx 0.25`, Electrum protocol `1.4.3` & `1.6`).

## Architecture: Clean Overlay + Thin Upstream Hooks

Unlike legacy Electrum-NMC forks that diverged by thousands of tangled commits, this repository uses an isolated overlay architecture:

- **`upstream-electrum` branch:** Clean mirror of `spesmilo/electrum 4.8.4`.
- **`nmc/auxpow` branch:** Namecoin AuxPoW consensus, timewarp retargeting, network constants, and cryptographically verified checkpoints up to height `816,479`.
- **`electrum/nmc/` & `electrum/gui/qt/nmc/`:** 90%+ of all Namecoin logic (AuxPoW, `names.py`, `OP_NAME_NEW`/`FIRSTUPDATE`/`UPDATE`, DNS/CBOR editor, `name_*` RPCs, queued transactions, PyQt6 tabs & dialogs, icons).
- **Thin `# --- NMC-HOOK: <id> ---` markers:** Upstream Electrum files are touched minimally and guarded by an automated CI hook-budget check (`scripts/check_upstream_diff.py`). See [docs/UPSTREAM_HOOKS.md](docs/UPSTREAM_HOOKS.md) and [docs/UPSTREAM_SYNC.md](docs/UPSTREAM_SYNC.md).

## Features

- Full **AuxPoW** merged-mining header verification (compatible with ElectrumX protocol `1.4.3` and `1.6`)
- Updated `servers.json` with live multi-operator TLS ElectrumX servers (`electrumx.testls.space`, `electrumx2.testls.space`, `nmc2.bitcoins.sk`) + Tor `.onion` endpoints, and **405 cryptographically AuxPoW-verified checkpoints** (`height 816,479`). *For high-value `.bit` domains, running your own private Namecoin Core + ElectrumX server (`infra/docker/`) is strongly recommended.*
- Complete Namecoin name operations: `name_new`, `name_firstupdate`, `name_update`, `name_autoregister`, `name_show` (protocol `1.4.3+` single-RTT `blockchain.name.get_value_proof` + fallback), `name_list`, `name_history`, `queuetransaction`, `updatequeuedtransactions`
- **UTXO Protection:** Normal sends and spend-max (`!`) automatically exclude `0.01 NMC` name UTXOs so names can never be accidentally burned
- Modern **PyQt6** GUI: **Buy Names**, **Manage Names**, **Configure Name** (real-time JSON/CBOR validation & 520-byte counter), and **DNS Record Editor** (IPv4/IPv6/Tor/I2P/IPFS/IPNS/CNAME/NS/DS/TLS/SSHFP/SRV/TXT/IMPORT)
- Private **Docker Compose** stack (`infra/docker/`) running `namecoind` + `spesmilo/electrumx` (`COIN=Namecoin`)
- Signed & Apple-notarized macOS `.dmg` releases via GitHub Actions

## Running from Source

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r contrib/requirements/requirements.txt -r contrib/requirements/requirements-binaries.txt cbor2
./run_electrum
```

## Running Your Own Private Namecoin ElectrumX Server

See [infra/docker/README.md](infra/docker/README.md):

```bash
cd infra/docker
cp .env.example .env
# Set a strong NMC_RPC_PASSWORD in .env
docker compose up -d --build
```

## Running Tests

```bash
# Unit, wallet safety, and PyQt6 offscreen smoke tests
QT_QPA_PLATFORM=offscreen python -m pytest -v tests/nmc/

# Upstream hook budget gate
python scripts/check_upstream_diff.py --base upstream-electrum
```
