#!/usr/bin/env python3
"""Generate and cryptographically verify Namecoin mainnet checkpoints.json.

Connects to one or more Namecoin ElectrumX servers, starts from existing trusted
checkpoints, downloads every subsequent 2016-block chunk with full AuxPoW proofs,
verifies prev_hash + Namecoin timewarp target + AuxPoW PoW for every single header,
and writes checkpoints up to `(tip - NAME_EXPIRATION) // 2016` chunks.
"""

import argparse
import json
import os
import socket
import ssl
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, ROOT)

from electrum import blockchain, constants  # noqa: E402
from electrum.nmc import auxpow  # noqa: E402

CHUNK_SIZE = 2016


class ElectrumXClient:
    def __init__(self, host: str, port: int = 50002):
        self.host = host
        self.port = port
        self.sock = None
        self.buf = b""
        self.req_id = 0
        self.proto = (1, 4)
        self.connect()

    def connect(self):
        self.close()
        ctx = ssl.create_default_context()
        raw_sock = socket.create_connection((self.host, self.port), timeout=30)
        self.sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)
        self.sock.settimeout(60)
        self.buf = b""
        self.req_id = 0
        ver = self.call("server.version", ["electrum-nmc-cpgen/4.8.4", ["1.4", "1.6"]])
        self.proto = tuple(int(x) for x in ver[1].split('.'))
        print(f"Connected to {self.host}:{self.port} -> {ver}", flush=True)

    def call(self, method: str, params: list):
        self.req_id += 1
        rid = self.req_id
        payload = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n"
        self.sock.sendall(payload.encode('utf-8'))
        while True:
            nl = self.buf.find(b"\n")
            if nl != -1:
                line = self.buf[:nl]
                self.buf = self.buf[nl + 1:]
                msg = json.loads(line.decode('utf-8'))
                if msg.get("id") == rid:
                    if "error" in msg and msg["error"] is not None:
                        raise RuntimeError(f"RPC error on {method}: {msg['error']}")
                    return msg["result"]
                continue
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("Server closed connection")
            self.buf += chunk

    def get_chunk_headers(self, chunk_idx: int, count: int = CHUNK_SIZE) -> list[bytes]:
        start_height = chunk_idx * CHUNK_SIZE
        res = self.call("blockchain.block.headers", [start_height, count])
        if self.proto >= (1, 6) and "headers" in res:
            return [bytes.fromhex(h) for h in res["headers"]]
        raw = bytes.fromhex(res["hex"])
        return auxpow.split_raw_headers(raw, start_height, res["count"])

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None


def compute_next_target(first_ts: int, last_header: dict) -> int:
    target = blockchain.Blockchain.bits_to_target(last_header['bits'])
    n_actual = last_header['timestamp'] - first_ts
    n_target = 14 * 24 * 60 * 60
    n_actual = max(n_actual, n_target // 4)
    n_actual = min(n_actual, n_target * 4)
    new_target = min(blockchain.MAX_TARGET, (target * n_actual) // n_target)
    return blockchain.Blockchain.bits_to_target(blockchain.Blockchain.target_to_bits(new_target))


def save_checkpoints(path: str, checkpoints: list):
    tmp = path + ".tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(checkpoints, f, indent=4)
        f.write("\n")
    os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description="Cryptographically extend Namecoin checkpoints.json")
    parser.add_argument(
        "--hosts",
        default="electrumx2.testls.space:50002,electrumx.testls.space:50002",
        help="Comma-separated host:port list of ElectrumX TLS servers",
    )
    parser.add_argument("--delay", type=float, default=1.0, help="Delay in seconds between chunk requests")
    parser.add_argument(
        "--output",
        default=os.path.join(ROOT, "electrum/nmc/chains/mainnet/checkpoints.json"),
        help="Path to checkpoints.json",
    )
    args = parser.parse_args()

    endpoints = []
    for item in args.hosts.split(","):
        item = item.strip()
        if not item:
            continue
        h, p = item.rsplit(":", 1)
        endpoints.append((h, int(p)))

    clients = [ElectrumXClient(h, p) for h, p in endpoints]

    with open(args.output, 'r', encoding='utf-8') as f:
        checkpoints = json.load(f)

    tip_info = clients[0].call("blockchain.headers.subscribe", [])
    tip_height = int(tip_info["height"])
    target_chunks = max(len(checkpoints), (tip_height - constants.net.NAME_EXPIRATION) // CHUNK_SIZE)
    print(f"Tip height: {tip_height}, existing checkpoints: {len(checkpoints)}, target checkpoints: {target_chunks}", flush=True)

    if target_chunks <= len(checkpoints):
        print("Checkpoints already up to date.", flush=True)
        for c in clients:
            c.close()
        return

    # Fetch the last header of chunk (len(checkpoints) - 2) to verify link and timewarp timestamp
    seed_idx = len(checkpoints) - 1
    prev_chunk_last_height = seed_idx * CHUNK_SIZE - 1
    prev_hdr_hex = clients[0].call("blockchain.block.header", [prev_chunk_last_height])
    if isinstance(prev_hdr_hex, dict):
        prev_hdr_hex = prev_hdr_hex["header"]
    prev_chunk_last = blockchain.deserialize_pure_header(bytes.fromhex(prev_hdr_hex)[:80], prev_chunk_last_height)
    prev_hash = blockchain.hash_header(prev_chunk_last)
    expected_prev_hash, expected_target = checkpoints[seed_idx - 1]
    assert prev_hash == expected_prev_hash, f"Seed hash mismatch at {prev_chunk_last_height}: {prev_hash} != {expected_prev_hash}"

    new_checkpoints = list(checkpoints[:seed_idx])
    client_idx = 0
    for idx in range(seed_idx, target_chunks):
        raw_headers = None
        for attempt in range(8):
            client = clients[client_idx % len(clients)]
            client_idx += 1
            try:
                raw_headers = client.get_chunk_headers(idx, CHUNK_SIZE)
                break
            except Exception as e:
                wait_s = min(30.0, 2.0 * (attempt + 1))
                print(f"  [retry {attempt + 1}] chunk {idx} via {client.host}: {e} -> sleep {wait_s:.0f}s & reconnect", flush=True)
                time.sleep(wait_s)
                try:
                    client.connect()
                except Exception as ce:
                    print(f"  [reconnect failed] {client.host}: {ce}", flush=True)
        if raw_headers is None:
            raise RuntimeError(f"Failed to download chunk {idx} after retries")

        assert len(raw_headers) == CHUNK_SIZE, f"Short chunk {idx}: {len(raw_headers)}"
        first_ts = prev_chunk_last['timestamp']  # Namecoin timewarp: previous chunk's last block (>19200)
        last_hdr = None
        for i, raw in enumerate(raw_headers):
            h_height = idx * CHUNK_SIZE + i
            hdr = blockchain.deserialize_full_header(raw, h_height)
            blockchain.Blockchain.verify_header(hdr, prev_hash, expected_target, skip_auxpow=False)
            prev_hash = blockchain.hash_header(hdr)
            last_hdr = hdr
        next_target = compute_next_target(first_ts, last_hdr)
        if idx < len(checkpoints):
            assert checkpoints[idx][0] == prev_hash, f"Mismatch with existing checkpoint {idx} hash"
            assert blockchain.Blockchain.target_to_bits(checkpoints[idx][1]) == blockchain.Blockchain.target_to_bits(next_target), (
                f"Mismatch with existing checkpoint {idx} target bits"
            )
        new_checkpoints.append([prev_hash, next_target])
        prev_chunk_last = last_hdr
        expected_target = next_target

        done = idx - seed_idx + 1
        if done % 10 == 0 or idx == target_chunks - 1:
            save_checkpoints(args.output, new_checkpoints)
            print(
                f"  Saved {len(new_checkpoints)}/{target_chunks} checkpoints "
                f"(height {(idx + 1) * CHUNK_SIZE - 1}) hash={prev_hash[:16]}...",
                flush=True,
            )
        if args.delay > 0:
            time.sleep(args.delay)

    for c in clients:
        c.close()
    print(f"Done: {len(new_checkpoints)} verified checkpoints written to {args.output}", flush=True)


if __name__ == "__main__":
    main()
