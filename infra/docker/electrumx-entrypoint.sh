#!/usr/bin/env bash
set -euo pipefail

mkdir -p "${DB_DIRECTORY:-/data/db}"

if [[ -n "${SSL_CERTFILE:-}" && -n "${SSL_KEYFILE:-}" ]]; then
    if [[ ! -f "${SSL_CERTFILE}" || ! -f "${SSL_KEYFILE}" ]]; then
        mkdir -p "$(dirname "${SSL_CERTFILE}")" "$(dirname "${SSL_KEYFILE}")"
        echo "[electrumx] Generating self-signed TLS certificate at ${SSL_CERTFILE}"
        openssl req -x509 -newkey rsa:2048 -nodes \
            -keyout "${SSL_KEYFILE}" \
            -out "${SSL_CERTFILE}" \
            -days 3650 \
            -subj "/CN=${REPORT_SERVICES_HOST:-electrumx-nmc.local}"
    fi
fi

exec electrumx_server "$@"
