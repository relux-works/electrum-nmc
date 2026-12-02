"""Namecoin transaction hooks: version 0x7100, TxOutput name_op/value_display, sighash scriptCode."""

from typing import Optional, Union

from .names import (
    NAME_LOCKED_VALUE,
    get_name_op_from_output_script,
    name_op_to_script,
)

NAMECOIN_VERSION = 0x7100


def txout_add_name_op(txout, name_op: dict) -> None:
    """Prepend a Namecoin name_op script to txout.scriptpubkey and lock 0.01 NMC."""
    if txout.name_op is not None:
        raise Exception("TxOutput already has a name operation")
    display_val = txout.value_display
    name_script = name_op_to_script(name_op)
    txout.scriptpubkey = name_script + txout.scriptpubkey
    txout.value_display = display_val


def txout_get_value_display(txout) -> Union[int, str]:
    if isinstance(txout.value, str):
        return txout.value
    if txout.name_op is None:
        return txout.value
    return txout.value - NAME_LOCKED_VALUE


def txout_set_value_display(txout, value: Union[int, str]) -> None:
    if isinstance(value, str):
        txout.value = value
        return
    if txout.name_op is None:
        txout.value = value
        return
    txout.value = value + NAME_LOCKED_VALUE


def txin_get_name_op(txin) -> Optional[dict]:
    spk = txin.scriptpubkey
    if spk:
        return get_name_op_from_output_script(spk)
    return None


def txin_value_sats_display(txin) -> Optional[int]:
    val = txin.value_sats()
    if val is None:
        return None
    if txin.name_op is None:
        return val
    return val - NAME_LOCKED_VALUE


def nmc_scriptcode_for_sighash(txin, base_script: bytes) -> bytes:
    """Prepend the Namecoin name_op prefix to scriptCode for legacy P2PK/P2PKH inputs.

    Per Namecoin consensus rules, P2PK and P2PKH sighash preimages include the
    leading name script prefix; P2SH and SegWit (BIP143) inputs do NOT.
    """
    from ..transaction import get_script_type_from_output_script

    name_op = txin.name_op
    if name_op is None:
        return base_script
    if txin.is_segwit() or txin.redeem_script:
        return base_script
    spk = txin.scriptpubkey
    if spk is not None:
        script_type = get_script_type_from_output_script(spk)
        if script_type in ('p2pkh', 'p2pk'):
            return name_op_to_script(name_op) + base_script
    return base_script


def apply_nmc_tx_version(tx) -> None:
    """Set tx.version = NAMECOIN_VERSION (0x7100) whenever any output has a name_op."""
    if any(o.name_op is not None for o in tx.outputs()):
        tx.version = NAMECOIN_VERSION
