"""Namecoin transaction dialog and confirmation dialog display helpers (PyQt6)."""

from electrum.i18n import _
from electrum.nmc.names import NAME_LOCKED_VALUE, OP_NAME_NEW, format_name_op


def get_tx_name_registration_fee(tx) -> int:
    """Return locked Namecoin registration fee (0.01 NMC) if tx contains OP_NAME_NEW."""
    if tx is None:
        return 0
    for o in tx.outputs():
        if o.name_op is not None and o.name_op['op'] == OP_NAME_NEW:
            return NAME_LOCKED_VALUE
    return 0


def format_tx_name_fee_str(tx, format_amount, base_unit: str) -> str:
    name_fee = get_tx_name_registration_fee(tx)
    if name_fee:
        return _("Name Registration Fee") + f": {format_amount(name_fee)} {base_unit}"
    return ""


def append_name_op_to_cursor(cursor, txout, text_format) -> None:
    """Append formatted Namecoin operation details under a TxOutput row in TxDialog."""
    name_op = txout.name_op
    if name_op is not None:
        cursor.insertText(format_name_op(name_op), text_format)
        cursor.insertBlock()


def nmc_update_confirm_extra_fees(dialog) -> None:
    """Display the 0.01 NMC Name Registration Fee row in ConfirmTxDialog when applicable."""
    name_fee = get_tx_name_registration_fee(dialog.tx) if dialog.tx else 0
    dialog.extra_fee_label.setText(_("Name Registration Fee") + ": ")
    dialog.extra_fee_label.setVisible(bool(name_fee))
    dialog.extra_fee_value.setVisible(bool(name_fee))
    if name_fee:
        dialog.extra_fee_value.setText(dialog.main_window.format_amount_and_units(name_fee))
