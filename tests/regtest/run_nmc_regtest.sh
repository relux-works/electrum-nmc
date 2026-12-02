#!/usr/bin/env bash
# End-to-End Namecoin Regtest test suite against Dockerized namecoind + spesmilo/electrumx.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
COMPOSE_FILE="${ROOT_DIR}/infra/docker/docker-compose.regtest.yml"
ELECTRUM_DIR="$(mktemp -d)"
WALLET_PATH="${ELECTRUM_DIR}/regtest_wallet"

cleanup() {
    set +e
    "${PYTHON_BIN}" "${ROOT_DIR}/run_electrum" --regtest -D "${ELECTRUM_DIR}" stop >/dev/null 2>&1 || true
    rm -rf "${ELECTRUM_DIR}"
}
trap cleanup EXIT

nmc_cli() {
    docker compose -f "${COMPOSE_FILE}" exec -T namecoind-regtest \
        namecoin-cli -regtest -datadir=/data -rpcuser=regtest -rpcpassword=regtest "$@"
}

elx() {
    "${PYTHON_BIN}" "${ROOT_DIR}/run_electrum" --regtest -D "${ELECTRUM_DIR}" "$@"
}

mine_and_sync() {
    local n="$1"
    nmc_cli -rpcwallet=miner generatetoaddress "${n}" "${MINER_ADDR}" >/dev/null
    local target
    target="$(nmc_cli getblockcount)"
    for _ in $(seq 1 60); do
        local h synced
        h="$(elx getinfo | "${PYTHON_BIN}" -c "import json,sys; print(json.load(sys.stdin).get('blockchain_height', 0))")"
        synced="$(elx -w "${WALLET_PATH}" is_synchronized 2>/dev/null || echo false)"
        if [ "${h}" -ge "${target}" ] && [ "${synced}" = "true" ]; then
            sleep 1
            return 0
        fi
        sleep 1
    done
    echo "Timeout waiting for Electrum-NMC to reach height ${target} (synchronized)" >&2
    exit 1
}

echo "[regtest] 1. Waiting for namecoind-regtest and electrumx-regtest..."
for _ in $(seq 1 60); do
    if nmc_cli getblockchaininfo >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

nmc_cli createwallet miner >/dev/null 2>&1 || nmc_cli loadwallet miner >/dev/null 2>&1 || true
MINER_ADDR="$(nmc_cli -rpcwallet=miner getnewaddress)"

CUR_BLOCKS="$(nmc_cli getblockcount)"
if [ "${CUR_BLOCKS}" -lt 105 ]; then
    nmc_cli -rpcwallet=miner generatetoaddress $((105 - CUR_BLOCKS)) "${MINER_ADDR}" >/dev/null
fi

for _ in $(seq 1 60); do
    if "${PYTHON_BIN}" -c "import socket; s=socket.create_connection(('127.0.0.1', 51001), 2); s.close()" 2>/dev/null; then
        break
    fi
    sleep 1
done

echo "[regtest] 2. Creating Electrum-NMC wallet & starting daemon..."
elx --offline create -w "${WALLET_PATH}" --encrypt_file=false >/dev/null
elx daemon -d --oneserver --server 127.0.0.1:51001:t
sleep 2
elx load_wallet -w "${WALLET_PATH}" >/dev/null

H=0
for _ in $(seq 1 60); do
    H="$(elx getinfo | "${PYTHON_BIN}" -c "import json,sys; print(json.load(sys.stdin).get('blockchain_height', 0))")"
    if [ "${H}" -ge 105 ]; then
        echo "[regtest] Daemon synced to height ${H}"
        break
    fi
    sleep 1
done
[ "${H}" -ge 105 ] || { echo "Timeout waiting for initial sync to 105 (got ${H})"; elx getinfo; exit 1; }

RECV_ADDR="$(elx -w "${WALLET_PATH}" getunusedaddress)"
OTHER_ADDR="$(elx -w "${WALLET_PATH}" createnewaddress)"
echo "[regtest] 3. Funding wallet address ${RECV_ADDR} with 10 NMC..."
nmc_cli -rpcwallet=miner sendtoaddress "${RECV_ADDR}" 10.0 >/dev/null
mine_and_sync 2

BAL="0"
for _ in $(seq 1 40); do
    BAL="$(elx -w "${WALLET_PATH}" getbalance | "${PYTHON_BIN}" -c "import json,sys; print(json.load(sys.stdin).get('confirmed', '0'))")"
    if [ "${BAL}" = "10" ] || [ "${BAL}" = "10.0" ]; then
        echo "[regtest] Confirmed balance: ${BAL} NMC"
        break
    fi
    sleep 1
done
[ "${BAL}" = "10" ] || [ "${BAL}" = "10.0" ] || { echo "Expected 10 NMC balance, got ${BAL}"; exit 1; }

echo "[regtest] 4. Testing name_new -> 12 blocks -> name_firstupdate -> 12 blocks -> name_show..."
NEW_JSON="$(elx -w "${WALLET_PATH}" name_new --identifier d/regtest-e2e --feerate 120)"
NEW_TX="$(echo "${NEW_JSON}" | "${PYTHON_BIN}" -c "import json,sys; print(json.load(sys.stdin)['tx'])")"
NEW_TXID="$(elx broadcast "${NEW_TX}")"
echo "[regtest] Broadcast name_new txid=${NEW_TXID}"
mine_and_sync 12

FU_TX="$(elx -w "${WALLET_PATH}" name_firstupdate d/regtest-e2e --value '{"ip":"127.0.0.1"}' --feerate 120)"
FU_TXID="$(elx broadcast "${FU_TX}")"
echo "[regtest] Broadcast name_firstupdate txid=${FU_TXID}"
mine_and_sync 12

SHOW1="$(elx -w "${WALLET_PATH}" name_show d/regtest-e2e)"
echo "[regtest] name_show(d/regtest-e2e) = ${SHOW1}"
echo "${SHOW1}" | "${PYTHON_BIN}" -c "import json,sys; d=json.load(sys.stdin); assert d['name']=='d/regtest-e2e' and d['value']=='{\"ip\":\"127.0.0.1\"}' and d['ismine'] is True, d"

LIST1="$(elx -w "${WALLET_PATH}" name_list)"
echo "${LIST1}" | "${PYTHON_BIN}" -c "import json,sys; lst=json.load(sys.stdin); assert any(x['name']=='d/regtest-e2e' for x in lst), lst"

echo "[regtest] 5. Testing name_update & name_history..."
UPD_TX="$(elx -w "${WALLET_PATH}" name_update d/regtest-e2e --value '{"ip":"10.0.0.1"}' --feerate 120)"
UPD_TXID="$(elx broadcast "${UPD_TX}")"
echo "[regtest] Broadcast name_update txid=${UPD_TXID}"
mine_and_sync 12

SHOW2="$(elx -w "${WALLET_PATH}" name_show d/regtest-e2e)"
echo "${SHOW2}" | "${PYTHON_BIN}" -c "import json,sys; d=json.load(sys.stdin); assert d['value']=='{\"ip\":\"10.0.0.1\"}', d"

HIST="$(elx -w "${WALLET_PATH}" name_history d/regtest-e2e)"
echo "${HIST}" | "${PYTHON_BIN}" -c "import json,sys; h=json.load(sys.stdin); assert len(h)==2 and h[0]['op']=='name_firstupdate' and h[1]['op']=='name_update', h"

echo "[regtest] 6. Testing spend-max (!) safety: must NEVER burn name UTXO..."
MAX_TX="$(elx -w "${WALLET_PATH}" payto "${OTHER_ADDR}" '!' --feerate 120)"
elx broadcast "${MAX_TX}" >/dev/null
mine_and_sync 2
LIST_AFTER_MAX="$(elx -w "${WALLET_PATH}" name_list)"
echo "${LIST_AFTER_MAX}" | "${PYTHON_BIN}" -c "import json,sys; lst=json.load(sys.stdin); assert any(x['name']=='d/regtest-e2e' for x in lst), f'Name UTXO was burned! {lst}'"

echo "[regtest] 7. Testing name_autoregister + automatic daemon queued-tx broadcast..."
elx -w "${WALLET_PATH}" name_autoregister d/auto-e2e --value '{"ip":"1.1.1.1"}' --feerate 120 >/dev/null
mine_and_sync 12
# Give daemon's blockchain_updated callback a moment to auto-broadcast queued NAME_FIRSTUPDATE
sleep 3
# Calling updatequeuedtransactions again must be idempotent
elx -w "${WALLET_PATH}" updatequeuedtransactions >/dev/null
mine_and_sync 12
SHOW_AUTO="$(elx -w "${WALLET_PATH}" name_show d/auto-e2e)"
echo "${SHOW_AUTO}" | "${PYTHON_BIN}" -c "import json,sys; d=json.load(sys.stdin); assert d['name']=='d/auto-e2e' and d['value']=='{\"ip\":\"1.1.1.1\"}', d"

echo "[regtest] ALL NAMECOIN REGTEST E2E CHECKS PASSED!"
