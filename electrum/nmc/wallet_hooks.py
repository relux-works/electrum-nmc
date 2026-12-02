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
    name_expires_in,
    strip_name_script_bytes,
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
    """Adjust a transaction's history delta to hide the locked value on each name UTXO.

    Uses min(value, NAME_LOCKED_VALUE) per input/output so history balance matches
    nmc_hidden_value_for_utxo() even if a third party sends a name UTXO with < 0.01 NMC.
    """
    tx = adb.db.get_transaction(tx_hash)
    if tx is None:
        return delta
    domain_set = set(domain)
    for txin in tx.inputs():
        prev_txid = txin.prevout.txid.hex()
        prev_tx = adb.db.get_transaction(prev_txid)
        if prev_tx is None:
            continue
        if txin.prevout.out_idx < len(prev_tx.outputs()):
            prev_out = prev_tx.outputs()[txin.prevout.out_idx]
            if prev_out.name_op is not None and prev_out.address in domain_set:
                delta += min(prev_out.value, NAME_LOCKED_VALUE)
    for txout in tx.outputs():
        if txout.name_op is not None and txout.address in domain_set:
            delta -= min(txout.value, NAME_LOCKED_VALUE)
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


def nmc_finalize_unsigned_tx(tx) -> None:
    """Enforce Namecoin version 0x7100 and minimum 0.01 NMC lock on name outputs."""
    from ..util import NotEnoughFunds
    from .tx_hooks import apply_nmc_tx_version

    if any(o.name_op is not None and o.value < NAME_LOCKED_VALUE for o in tx.outputs()):
        raise NotEnoughFunds()
    apply_nmc_tx_version(tx)


def is_base_tx_compatible_with_name_op(base_tx, name_op: Optional[dict]) -> bool:
    """Disallow RBF-batching whenever either transaction involves a Namecoin operation.

    Preventing batching on name transactions protects queued NAME_FIRSTUPDATE
    triggers from txid mutation and prevents concatenating duplicate name outputs.
    """
    if name_op is not None:
        return False
    if any(o.name_op is not None for o in base_tx.outputs()):
        return False
    return True


def nmc_can_rbf_tx(wallet, tx, *, is_dscancel: bool = False) -> bool:
    """Return False if RBF or dscancel would break a queued name tx or burn a name UTXO."""
    txid = tx.txid()
    queued = getattr(wallet.db, 'queued_transactions', None) or {}
    trigger_txids = set()
    for item in queued.values():
        send_when = item.get('sendWhen') if isinstance(item, dict) else None
        if isinstance(send_when, dict) and send_when.get('txid'):
            trig = send_when['txid']
            trigger_txids.add(trig)
            if txid is not None and trig == txid:
                return False
    # Defense-in-depth if caller already stripped signatures so tx.txid() is None
    if txid is None and trigger_txids:
        tx_in_prevouts = [txin.prevout for txin in tx.inputs()]
        tx_out_spks = [(o.scriptpubkey, o.value) for o in tx.outputs()]
        for trig in trigger_txids:
            trig_tx = wallet.adb.db.get_transaction(trig)
            if trig_tx is not None:
                if (
                    [ti.prevout for ti in trig_tx.inputs()] == tx_in_prevouts
                    and [(o.scriptpubkey, o.value) for o in trig_tx.outputs()] == tx_out_spks
                ):
                    return False
        if any(o.name_op is not None and o.name_op.get("op") == OP_NAME_NEW for o in tx.outputs()):
            return False
    if is_dscancel:
        for txin in tx.inputs():
            if getattr(txin, 'name_op', None) is not None:
                return False
            prev_tx = wallet.adb.db.get_transaction(txin.prevout.txid.hex())
            if prev_tx is not None and txin.prevout.out_idx < len(prev_tx.outputs()):
                if prev_tx.outputs()[txin.prevout.out_idx].name_op is not None:
                    return False
        if any(o.name_op is not None for o in tx.outputs()):
            return False
    return True


def nmc_resolve_sweep_max_outputs(
    tx_inputs,
    outputs,
    *,
    to_distribute: int,
    fee: int,
    fee_estimator,
    dust_threshold: int,
):
    """Drop an unneeded 0-swartz/dust currency remainder output when sweeping an active name UTXO."""
    from ..transaction import PartialTransaction
    from ..util import NotEnoughFunds

    if to_distribute - fee >= dust_threshold:
        return None
    name_only = [o for o in outputs if o.name_op is not None]
    if not name_only:
        return None
    tx_name_only = PartialTransaction.from_io(list(tx_inputs), list(name_only))
    if to_distribute < fee_estimator(tx_name_only.estimated_size()):
        raise NotEnoughFunds()
    return name_only


def nmc_bump_fee_fixed_outputs(wallet, old_outputs, old_change_addrs):
    """Select fixed outputs for coinchooser RBF bump while strictly preserving name outputs."""
    from ..wallet import CannotBumpFee

    name_outs = [o for o in old_outputs if o.name_op is not None]
    if old_change_addrs:
        fixed = [o for o in old_outputs if o.name_op is not None or not wallet.is_change(o.address)]
    else:
        non_name = [o for o in old_outputs if o.name_op is None]
        if non_name and all(wallet.is_mine(o.address) for o in non_name) and not name_outs:
            raise CannotBumpFee(_('All outputs are non-change is_mine'))
        old_not_is_mine = [o for o in non_name if not wallet.is_mine(o.address)]
        fixed = name_outs + (old_not_is_mine if old_not_is_mine else non_name)
    return fixed


def nmc_sweep_scripthash_matches(scripthash: str, prev_txout) -> bool:
    """Return True if prev_txout matches scripthash directly or after stripping a Namecoin prefix."""
    if scripthash == bitcoin.script_to_scripthash(prev_txout.scriptpubkey):
        return True
    stripped = strip_name_script_bytes(prev_txout.scriptpubkey)
    if stripped != prev_txout.scriptpubkey and scripthash == bitcoin.script_to_scripthash(stripped):
        return True
    addr = prev_txout.address
    if addr is not None and scripthash == bitcoin.address_to_scripthash(addr):
        return True
    return False


def _filter_sweep_inputs_and_name_outputs(inputs, *, to_address: str, network):
    """Filter out expired name UTXOs and build OP_NAME_UPDATE outputs for active names."""
    from ..transaction import PartialTxOutput

    to_spk = bitcoin.address_to_script(to_address)
    local_height = network.get_local_height() if network else 0
    valid_inputs = []
    name_outputs: List[PartialTxOutput] = []
    name_value_total = 0

    for txin in inputs:
        prev_out = None
        if txin.utxo is not None and txin.prevout.out_idx < len(txin.utxo.outputs()):
            prev_out = txin.utxo.outputs()[txin.prevout.out_idx]
        name_op = prev_out.name_op if prev_out is not None else getattr(txin, 'name_op', None)
        if name_op is None:
            valid_inputs.append(txin)
            continue
        if "name" in name_op and "value" in name_op:
            # Skip expired names (unspendable by Namecoin consensus rules) so currency can still be swept
            block_height = getattr(txin, 'block_height', None)
            if block_height and block_height > 0 and local_height > 0:
                exp = name_expires_in(block_height, local_height)
                if exp is not None and exp <= 0:
                    continue
            name_txout = PartialTxOutput(scriptpubkey=to_spk, value=0)
            name_txout.add_name_op({
                "op": OP_NAME_UPDATE,
                "name": name_op["name"],
                "value": name_op["value"],
            })
            name_outputs.append(name_txout)
            name_value_total += name_txout.value
            valid_inputs.append(txin)
        else:
            raise UserFacingException(
                _("Cannot sweep a pending NAME_NEW pre-registration output; complete or wait for it first.")
            )

    if len(name_outputs) > 1:
        raise UserFacingException(
            _("Cannot sweep multiple names in a single transaction (Namecoin allows at most 1 name per tx). "
              "Import the private key into a wallet to transfer each name individually.")
        )
    if not valid_inputs:
        raise UserFacingException(_("No spendable outputs found on address (expired names cannot be swept)."))
    return valid_inputs, name_outputs, name_value_total


def nmc_prepare_gui_sweep(coins, *, to_address: str, network):
    """Prepare GUI sweep inputs and outputs while preserving any active name UTXO."""
    from ..transaction import PartialTxOutput

    valid_coins, name_outputs, _ = _filter_sweep_inputs_and_name_outputs(
        coins, to_address=to_address, network=network
    )
    outputs = list(name_outputs) + [PartialTxOutput.from_address_and_value(to_address, value='!')]
    return valid_coins, outputs


def nmc_build_sweep_outputs(
    inputs,
    *,
    to_address: str,
    fee_policy,
    network,
    dust_threshold_sat: int,
):
    """Build sweep outputs preserving any active name UTXO via OP_NAME_UPDATE (PR #397, fixed)."""
    from ..transaction import PartialTransaction, PartialTxOutput

    valid_inputs, name_outputs, name_value_total = _filter_sweep_inputs_and_name_outputs(
        inputs, to_address=to_address, network=network
    )
    # Mutate caller's inputs list in-place so expired name UTXOs are excluded from the final tx
    inputs[:] = valid_inputs

    total = sum(txin.value_sats() for txin in inputs)
    to_spk = bitcoin.address_to_script(to_address)

    est_coin_value = max(0, total - name_value_total)
    est_outputs = list(name_outputs) + [PartialTxOutput(scriptpubkey=to_spk, value=est_coin_value)]
    est_tx = PartialTransaction.from_io(inputs, est_outputs)
    fee = fee_policy.estimate_fee(est_tx.estimated_size(), network=network)

    remaining = total - fee - name_value_total
    if name_outputs and remaining < dust_threshold_sat:
        # Try sweeping with only the OP_NAME_UPDATE output (sending any < dust remainder to fee)
        est_name_tx = PartialTransaction.from_io(inputs, list(name_outputs))
        fee_name_only = fee_policy.estimate_fee(est_name_tx.estimated_size(), network=network)
        if total - name_value_total < fee_name_only:
            raise Exception(
                _('Not enough funds on address.') + '\nTotal: %d swartz\nFee: %d' % (total, fee_name_only)
            )
        return list(name_outputs)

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
    allow_unconfirmed_name_input: bool = False,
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
                confirmed_only=False if allow_unconfirmed_name_input else None,
                include_names=True,
                only_uno_txids=list(name_input_txids),
            )
        )
    if name_input_identifiers:
        name_coins.extend(
            wallet.get_spendable_coins(
                domain_list,
                confirmed_only=False if allow_unconfirmed_name_input else None,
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
