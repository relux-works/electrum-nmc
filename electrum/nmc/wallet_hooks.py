"""Namecoin wallet & address_synchronizer hooks: UTXO protection, balance hiding, queued tx, sweep."""

from typing import Iterable, List, Optional, Sequence, Set

from .. import bitcoin
from ..i18n import _
from ..util import UserFacingException
from .names import (
    NAME_LOCKED_VALUE,
    OP_NAME_FIRSTUPDATE,
    OP_NAME_NEW,
    OP_NAME_UPDATE,
    get_wallet_name_delta,
    name_expires_in,
)


def filter_nmc_utxo(
    txo,
    *,
    include_names: bool = True,
    only_uno_txids: Optional[Iterable[str]] = None,
    only_uno_identifiers: Optional[Iterable[bytes]] = None,
) -> bool:
    """Return True iff `txo` satisfies the Namecoin UTXO filter criteria.

    CRITICAL SAFETY INVARIANT:
    Normal currency spends pass `include_names=False` so that `0.01 NMC` name
    UTXOs are NEVER selected and accidentally burned as fees/currency.
    """
    name_op = txo.name_op
    if not include_names and name_op is not None:
        return False
    if only_uno_txids is not None:
        if name_op is None:
            return False
        if txo.prevout.txid.hex() not in only_uno_txids:
            return False
    if only_uno_identifiers is not None:
        if name_op is None:
            return False
        if "name" not in name_op:
            return False
        if name_op["name"] not in only_uno_identifiers:
            return False
    return True


def nmc_hidden_value_for_utxo(utxo, local_height: int, hide_expired: bool = False) -> int:
    """Return the satoshi amount hidden from display balance for a Namecoin UTXO."""
    name_op = utxo.name_op
    if name_op is None:
        return 0
    v = utxo.value_sats() or 0
    if hide_expired and 'name' in name_op:
        expires_in = name_expires_in(utxo.block_height, local_height)
        if expires_in is not None and expires_in <= 0:
            return v
    return min(v, NAME_LOCKED_VALUE)


def nmc_adjust_history_delta(adb, tx_hash: str, delta: int, domain) -> int:
    """Adjust a transaction's history delta to hide the 0.01 NMC locked in name ops."""
    tx = adb.db.get_transaction(tx_hash)
    if tx is not None:
        sent_name, received_name, _ = get_wallet_name_delta(adb, tx, domain)
        if sent_name:
            delta += NAME_LOCKED_VALUE
        if received_name:
            delta -= NAME_LOCKED_VALUE
    return delta


def get_queued_tx_addresses(db) -> Set[str]:
    """Collect all output addresses referenced by queued transactions.

    Used by change-address selection to prevent change address reuse with
    queued (not-yet-broadcast) transactions without polluting db.transactions.
    """
    from ..transaction import Transaction

    addrs: Set[str] = set()
    queued = getattr(db, 'queued_transactions', None) or {}
    for item in queued.values():
        tx_hex = item.get('tx') if isinstance(item, dict) else None
        if not tx_hex:
            continue
        try:
            tx = Transaction(tx_hex)
            for o in tx.outputs():
                if o.address:
                    addrs.add(o.address)
        except Exception:
            continue
    return addrs


def validate_nmc_tx_outputs(outputs) -> Optional[dict]:
    """Ensure at most one name output is present in a transaction; return its name_op or None."""
    name_op = None
    for o in outputs:
        if o.name_op is not None:
            if name_op is not None:
                raise Exception("More than one name output")
            name_op = o.name_op
    return name_op


def is_base_tx_compatible_with_name_op(base_tx, name_op: Optional[dict]) -> bool:
    """Check whether merging `base_tx` with `name_op` respects Namecoin's 1-name-per-tx rule."""
    if name_op is None:
        return True
    if name_op["op"] in (OP_NAME_NEW, OP_NAME_FIRSTUPDATE):
        return not any(o.name_op is not None for o in base_tx.outputs())
    # OP_NAME_UPDATE: disallow merging with registration ops or a different name identifier
    for o in base_tx.outputs():
        if o.name_op is None:
            continue
        if o.name_op["op"] in (OP_NAME_NEW, OP_NAME_FIRSTUPDATE):
            return False
        if o.name_op.get("name") != name_op.get("name"):
            return False
    return True


def nmc_sweep_scripthash_matches(scripthash: str, prev_txout) -> bool:
    """Return True if prev_txout matches scripthash directly or after stripping a Namecoin prefix."""
    if scripthash == bitcoin.script_to_scripthash(prev_txout.scriptpubkey):
        return True
    addr = prev_txout.address
    if addr is not None and scripthash == bitcoin.address_to_scripthash(addr):
        return True
    return False


def nmc_build_sweep_outputs(
    inputs,
    *,
    to_address: str,
    fee_policy,
    network,
    dust_threshold_sat: int,
):
    """Build sweep outputs preserving any name UTXO via OP_NAME_UPDATE (PR #397, fixed)."""
    from ..transaction import PartialTransaction, PartialTxOutput

    total = sum(txin.value_sats() for txin in inputs)
    to_spk = bitcoin.address_to_script(to_address)

    name_outputs: List[PartialTxOutput] = []
    name_value_total = 0
    for txin in inputs:
        if txin.utxo is None:
            continue
        prev_out = txin.utxo.outputs()[txin.prevout.out_idx]
        name_op = prev_out.name_op
        if name_op is None:
            continue
        if "name" in name_op and "value" in name_op:
            # Create with display value 0 so add_name_op locks exactly NAME_LOCKED_VALUE (0.01 NMC).
            name_txout = PartialTxOutput(scriptpubkey=to_spk, value=0)
            name_txout.add_name_op({
                "op": OP_NAME_UPDATE,
                "name": name_op["name"],
                "value": name_op["value"],
            })
            name_outputs.append(name_txout)
            name_value_total += name_txout.value
        else:
            raise UserFacingException(
                _("Cannot sweep a pending NAME_NEW pre-registration output; complete or wait for it first.")
            )

    if len(name_outputs) > 1:
        raise UserFacingException(
            _("Cannot sweep multiple names in a single transaction (Namecoin allows at most 1 name per tx). "
              "Import the private key into a wallet to transfer each name individually.")
        )

    est_coin_value = max(0, total - name_value_total)
    est_outputs = list(name_outputs) + [PartialTxOutput(scriptpubkey=to_spk, value=est_coin_value)]
    est_tx = PartialTransaction.from_io(inputs, est_outputs)
    fee = fee_policy.estimate_fee(est_tx.estimated_size(), network=network)

    remaining = total - fee - name_value_total
    if remaining < 0:
        raise Exception(
            _('Not enough funds on address.') + '\nTotal: %d swartz\nFee: %d' % (total, fee)
        )
    if 0 < remaining < dust_threshold_sat:
        raise Exception(
            _('Not enough funds on address.')
            + '\nTotal: %d swartz\nFee: %d\nDust Threshold: %d' % (total, fee, dust_threshold_sat)
        )

    outputs = list(name_outputs)
    if remaining >= dust_threshold_sat:
        outputs.append(PartialTxOutput(scriptpubkey=to_spk, value=remaining))
    elif not name_outputs:
        raise Exception(
            _('Not enough funds on address.')
            + '\nTotal: %d swartz\nFee: %d\nDust Threshold: %d' % (total, fee, dust_threshold_sat)
        )
    return outputs


def nmc_create_name_transaction(
    wallet,
    outputs,
    *,
    fee_policy,
    change_addr: Optional[str] = None,
    domain_addr: Optional[Sequence[str]] = None,
    domain_coins: Optional[Sequence[str]] = None,
    unsigned: bool = False,
    rbf: bool = True,
    password: Optional[str] = None,
    locktime: Optional[int] = None,
    name_input_txids: Sequence[str] = (),
    name_input_identifiers: Sequence[bytes] = (),
):
    """Create (and optionally sign) a Namecoin transaction with explicit name inputs."""
    domain_list = list(domain_addr) if domain_addr is not None else None

    coins = list(wallet.get_spendable_coins(domain_list))
    if domain_coins is not None:
        domain_coins_set = set(domain_coins)
        coins = [c for c in coins if c.prevout.to_str() in domain_coins_set]

    name_coins = []
    if name_input_txids:
        name_coins.extend(
            wallet.get_spendable_coins(
                domain_list,
                include_names=True,
                only_uno_txids=list(name_input_txids),
            )
        )
    if name_input_identifiers:
        name_coins.extend(
            wallet.get_spendable_coins(
                domain_list,
                include_names=True,
                only_uno_identifiers=list(name_input_identifiers),
            )
        )
    expected_count = len(name_input_txids) + len(name_input_identifiers)
    if len(name_coins) != expected_count:
        raise UserFacingException("Name input not spendable in wallet")

    for txin in name_coins:
        wallet.add_input_info(txin)
        txin.nsequence = 0xffffffff - (2 if rbf else 1)

    tx = wallet.make_unsigned_transaction(
        coins=coins,
        inputs=name_coins,
        outputs=outputs,
        fee_policy=fee_policy,
        change_addr=change_addr,
        rbf=rbf,
        locktime=locktime,
    )
    if not unsigned:
        wallet.sign_transaction(tx, password)
    return tx
