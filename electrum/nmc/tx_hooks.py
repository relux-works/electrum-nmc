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
    return txout.value - min(txout.value, NAME_LOCKED_VALUE)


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
    return val - min(val, NAME_LOCKED_VALUE)


def nmc_scriptcode_for_sighash(txin, base_script: bytes) -> bytes:
    """Return exact consensus scriptCode for legacy P2PK/P2PKH Namecoin inputs.

    Per Namecoin consensus rules, P2PK and P2PKH sighash preimages include the
    exact on-chain leading name script prefix (preserving historical <20-byte
    salts and non-canonical push opcodes); P2SH and SegWit (BIP143) do NOT.
    """
    from ..bitcoin import opcodes
    from ..transaction import get_script_type_from_output_script, script_GetOp

    name_op = txin.name_op
    if name_op is None:
        return base_script
    if txin.is_segwit() or txin.redeem_script:
        return base_script
    spk = txin.scriptpubkey
    if spk is not None:
        script_type = get_script_type_from_output_script(spk)
        if script_type in ('p2pkh', 'p2pk'):
            # Strip any OP_CODESEPARATOR (unlikely in P2PK/P2PKH, matches Bitcoin/Namecoin FindAndDelete)
            if bytes([opcodes.OP_CODESEPARATOR]) not in spk:
                return spk
            cleaned = bytearray()
            pos = 0
            for op, _data, next_pos in script_GetOp(spk):
                if op != opcodes.OP_CODESEPARATOR:
                    cleaned.extend(spk[pos:next_pos])
                pos = next_pos
            return bytes(cleaned)
    return base_script


def apply_nmc_tx_version(tx) -> None:
    """Set tx.version = NAMECOIN_VERSION (0x7100) whenever any output has a name_op."""
    if any(o.name_op is not None for o in tx.outputs()):
        tx.version = NAMECOIN_VERSION


class NamecoinTxOutputMixin:
    """Mixin adding Namecoin name_op and value_display helpers to TxOutput."""

    @property
    def name_op(self) -> Optional[dict]:
        spk = self._scriptpubkey
        if getattr(self, '_name_op_spk', None) != spk:
            self._name_op = get_name_op_from_output_script(spk)
            self._name_op_spk = spk
        return self._name_op

    def add_name_op(self, name_op: dict) -> None:
        txout_add_name_op(self, name_op)

    @property
    def value_display(self) -> Union[int, str]:
        return txout_get_value_display(self)

    @value_display.setter
    def value_display(self, value: Union[int, str]) -> None:
        txout_set_value_display(self, value)


class NamecoinTxInputMixin:
    """Mixin adding Namecoin name_op and value_sats_display helpers to TxInput."""

    @property
    def name_op(self) -> Optional[dict]:
        return txin_get_name_op(self)

    def value_sats_display(self) -> Optional[int]:
        return txin_value_sats_display(self)


class NamecoinTransactionMixin:
    """Mixin adding Namecoin display value totals to Transaction."""

    def input_value_display(self) -> int:
        from ..transaction import MissingTxInputAmount

        input_values = [txin.value_sats_display() for txin in self.inputs()]
        if any(val is None for val in input_values):
            raise MissingTxInputAmount()
        return sum(input_values)

    def output_value_display(self) -> int:
        return sum(o.value_display for o in self.outputs())

    def get_fee_display(self) -> Optional[int]:
        from ..transaction import MissingTxInputAmount

        try:
            return self.input_value_display() - self.output_value_display()
        except MissingTxInputAmount:
            return None
