"""Namecoin network helpers: broadcast error sanitization and protocol 1.4.3+ name queries."""

from typing import Optional, Any


NAME_VALIDATION_ERROR_MESSAGES_FRIENDLY = (
    "Multiple name inputs",
    "Multiple name outputs",
    "Non-name transaction has name input",
    "Non-name transaction has name output",
    "Name transaction has no name output",
    "Greedy name operation",
    "NAME_NEW with previous name input",
    "NAME_NEW's hash has the wrong size",
    "Name update has no previous name input",
    "Invalid name",
    "Invalid value",
    "Name input for NAME_UPDATE is not an update",
    "NAME_UPDATE name mismatch to name input",
    "NAME_UPDATE name does not exist",
    "NAME_UPDATE on an expired name",
    "NAME_FIRSTUPDATE input is not a NAME_NEW",
    "NAME_FIRSTUPDATE on immature NAME_NEW",
    "NAME_FIRSTUPDATE rand value is too large",
    "NAME_FIRSTUPDATE mismatch in hash / rand value",
    "NAME_FIRSTUPDATE on existing name",
)

NAME_VALIDATION_ERROR_MESSAGES = (
    "txn-mempool-name-error",
    "tx-multiple-name-inputs",
    "tx-multiple-name-outputs",
    "tx-nonname-with-name-input",
    "tx-nonname-with-name-output",
    "tx-name-without-name-output",
    "tx-name-greedy",
    "tx-namenew-with-name-input",
    "tx-namenew-wrong-size",
    "tx-nameupdate-without-name-input",
    "tx-name-invalid",
    "tx-value-invalid",
    "tx-nameupdate-invalid-prev",
    "tx-nameupdate-name-mismatch",
    "tx-nameupdate-nonexistant",
    "tx-nameupdate-expired",
    "tx-firstupdate-nonnew-input",
    "tx-firstupdate-immature",
    "tx-firstupdate-invalid-rand",
    "tx-firstupdate-hash-mismatch",
    "tx-firstupdate-existing-name",
    "rand must be hex",
)


def sanitize_nmc_broadcast_response(server_msg: str) -> Optional[str]:
    """Match Namecoin-specific transaction validation errors from server_msg."""
    for substring in NAME_VALIDATION_ERROR_MESSAGES_FRIENDLY:
        if substring in server_msg:
            return substring
    for substring in NAME_VALIDATION_ERROR_MESSAGES:
        if substring in server_msg:
            return substring
    return None


async def get_name_value_proof(interface, scripthash: str, cp_height: Optional[int] = None) -> Optional[Any]:
    """Call ElectrumX protocol >= 1.4.3 `blockchain.name.get_value_proof`.

    Returns the server response dict `{scripthash: [...]}` on success, or None
    if the connected server does not support the RPC method.
    """
    params = [scripthash] if cp_height is None else [scripthash, cp_height]
    try:
        res = await interface.session.send_request('blockchain.name.get_value_proof', params)
    except Exception:
        return None
    if isinstance(res, dict) and scripthash in res and isinstance(res[scripthash], list):
        return res[scripthash]
    return None


def nmc_register_daemon_callbacks(daemon) -> None:
    """Register blockchain_updated callback on Daemon to auto-broadcast queued name txs."""
    import asyncio
    from .. import util
    from ..commands import Commands

    if getattr(daemon, '_nmc_queued_cb_registered', False):
        return
    daemon._nmc_queued_cb_registered = True
    daemon._nmc_queued_lock = asyncio.Lock()
    daemon._nmc_queued_rescan = False

    async def _flush_all_wallets():
        if daemon._nmc_queued_lock.locked():
            daemon._nmc_queued_rescan = True
            return
        async with daemon._nmc_queued_lock:
            while True:
                daemon._nmc_queued_rescan = False
                if not daemon.network or not daemon.network.is_connected():
                    return
                cmd_runner = Commands(config=daemon.config, network=daemon.network, daemon=daemon)
                for wallet in list(daemon.get_wallets().values()):
                    queued = getattr(wallet.db, 'queued_transactions', None)
                    if not queued:
                        continue
                    try:
                        ok, errs = await cmd_runner.updatequeuedtransactions(wallet=wallet)
                        if not ok:
                            daemon.logger.warning(f"nmc queued tx auto-broadcast errors: {errs}")
                    except Exception as e:
                        daemon.logger.warning(f"nmc queued tx auto-broadcast failed: {e!r}")
                if not daemon._nmc_queued_rescan:
                    break

    def _on_blockchain_updated(*_args):
        loop = getattr(daemon, 'asyncio_loop', None)
        if loop is not None and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(_flush_all_wallets(), loop)

    daemon._nmc_on_blockchain_updated = _on_blockchain_updated
    util.register_callback(_on_blockchain_updated, ['blockchain_updated'])


def nmc_unregister_daemon_callbacks(daemon) -> None:
    """Unregister Daemon's blockchain_updated callback during shutdown."""
    from .. import util

    cb = getattr(daemon, '_nmc_on_blockchain_updated', None)
    if cb is not None:
        util.unregister_callback(cb)
        daemon._nmc_on_blockchain_updated = None
    daemon._nmc_queued_cb_registered = False
