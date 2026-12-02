# Private Namecoin Core + ElectrumX Docker Stack

This directory provides a self-contained Docker Compose setup for running your own private **Namecoin Core (`namecoind`)** full node paired with upstream **`spesmilo/electrumx`** (`COIN=Namecoin`, native AuxPoW + NameIndex + Electrum protocol `1.4.3`/`1.6`).

## Quickstart (Mainnet)

```bash
cd infra/docker
cp .env.example .env
# Edit .env and set a strong NMC_RPC_PASSWORD
docker compose up -d --build
```

Follow initial blockchain sync and ElectrumX indexing:

```bash
docker compose logs -f namecoind electrumx
```

### Connecting Electrum-NMC to Your Private Server

By default, ElectrumX generates a self-signed TLS certificate on first start at `/data/ssl/server.crt` (inside the `electrumx-data` volume) and listens on TLS port `50002`.

- **GUI:** Tools → Network → uncheck "Select server automatically" → enter `<your-server-ip-or-host>:50002:s`.
- **CLI / Daemon:**
  ```bash
  ./run_electrum daemon -d --oneserver --server <your-host>:50002:s
  ```

For a public domain with Let's Encrypt, mount your `fullchain.pem` and `privkey.pem` over `/data/ssl/server.crt` and `/data/ssl/server.key`.

> **AuxPoW note:** `MAX_SEND=20000000` and `COST_HARD_LIMIT=0` are pre-configured so clients downloading full AuxPoW header chunks (~3 MB per 2016 blocks) are never rate-limited by your private server.

## Regtest E2E Testing

```bash
cd infra/docker
docker compose -f docker-compose.regtest.yml up -d --build
# Run the full Electrum-NMC regtest suite from repository root:
../../tests/regtest/run_nmc_regtest.sh
docker compose -f docker-compose.regtest.yml down -v
```
