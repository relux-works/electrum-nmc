"""Unspent Name Outputs (UNO) list view for Manage Names tab (PyQt6)."""

import enum
import sys
import traceback
from typing import Dict, List, Optional, TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QAbstractItemView, QMenu

from electrum import constants
from electrum.i18n import _
from electrum.nmc.commands_mixin import NameUpdatedTooRecentlyError
from electrum.nmc.names import (
    OP_NAME_UPDATE,
    blocks_remaining_until_confirmations,
    format_name_identifier,
    format_name_value,
    get_queued_firstupdate_from_new,
    name_expiration_datetime_estimate,
    name_semi_expires_in,
)
from electrum.transaction import PartialTxInput
from electrum.util import NoDynamicFeeEstimates, NotEnoughFunds
from electrum.wallet import InternalAddressCorruption
from electrum.gui.qt.my_treeview import MySortModel, MyTreeView
from electrum.gui.qt.util import ColorScheme, MONOSPACE_FONT

from .configure_name_dialog import show_configure_name

if TYPE_CHECKING:
    from electrum.gui.qt.main_window import ElectrumWindow


class UNOList(MyTreeView):
    """Tree view displaying all Unspent Name Outputs (UNOs) owned by the wallet."""

    class Columns(MyTreeView.BaseColumnsEnum):
        NAME = enum.auto()
        VALUE = enum.auto()
        SEMI_EXPIRES_IN = enum.auto()
        STATUS = enum.auto()

    headers = {
        Columns.NAME: _('Name'),
        Columns.VALUE: _('Value'),
        Columns.SEMI_EXPIRES_IN: _('Semi-Expires (Est.)'),
        Columns.STATUS: _('Status'),
    }
    filter_columns = [Columns.NAME, Columns.VALUE]
    stretch_column = Columns.VALUE

    ROLE_TXOUT = Qt.ItemDataRole.UserRole + 1000
    ROLE_NAME = Qt.ItemDataRole.UserRole + 1001
    ROLE_VALUE = Qt.ItemDataRole.UserRole + 1002
    key_role = ROLE_TXOUT

    def __init__(self, main_window: 'ElectrumWindow'):
        super().__init__(
            main_window=main_window,
            stretch_column=self.stretch_column,
        )
        self.wallet = main_window.wallet
        self.network = main_window.network
        self._utxo_dict: Dict[str, PartialTxInput] = {}
        self.std_model = QStandardItemModel(self)
        self.proxy = MySortModel(self, sort_role=Qt.ItemDataRole.DisplayRole)
        self.proxy.setSourceModel(self.std_model)
        self.setModel(self.proxy)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSortingEnabled(True)
        self.doubleClicked.connect(self.configure_selected_item)

    def update(self):
        self.network = self.main_window.network
        self.proxy.setDynamicSortFilter(False)
        self._utxo_dict = {}
        self.std_model.clear()
        self.update_headers(self.__class__.headers)
        for idx, utxo in enumerate(self.wallet.get_utxos()):
            self.insert_utxo(idx, utxo)
        self.filter()
        self.proxy.setDynamicSortFilter(True)

    def insert_utxo(self, idx: int, utxo: PartialTxInput):
        name_op = utxo.name_op
        if name_op is None:
            return

        txid = utxo.prevout.txid.hex()
        vout = utxo.prevout.out_idx
        height = utxo.block_height
        chain = self.network.blockchain() if self.network else None
        header_at_tip = chain.header_at_tip() if chain else None

        if height is None or height <= 0:
            height_estimated = (header_at_tip['block_height'] + 1) if header_at_tip else None
        else:
            height_estimated = height

        status_tooltip = None
        expires_in = expires_datetime = None
        semi_expires_in = semi_expires_datetime = None

        if 'name' not in name_op:
            queue_item, firstupdate_output = get_queued_firstupdate_from_new(self.wallet, txid, vout)
            if firstupdate_output is not None and firstupdate_output.name_op is not None:
                name_op = firstupdate_output.name_op
            if height_estimated is not None and header_at_tip is not None and queue_item is not None:
                sendwhen_depth = queue_item["sendWhen"]["confirmations"]
                blocks_left = blocks_remaining_until_confirmations(
                    height_estimated, header_at_tip['block_height'], sendwhen_depth
                )
                eta_min = max(0, 10 * ((blocks_left or 0) + 1))
                status = _('Registration Pending, ETA %dmin') % eta_min
            else:
                status = _('Registration Pending')
        else:
            if header_at_tip is not None and height_estimated is not None:
                expires_in, expires_datetime = name_expiration_datetime_estimate(height_estimated, chain)
                semi_expires_in, semi_expires_datetime = name_expiration_datetime_estimate(
                    height_estimated, chain, blocks_func=name_semi_expires_in
                )
            if height is not None and height > 0:
                if expires_in is not None and expires_in <= 0:
                    status = _('Expired')
                elif semi_expires_in is not None and semi_expires_in <= 0:
                    status = _('Semi-Expired')
                    status_tooltip = _(
                        'This name has stopped resolving because it was not renewed on time. '
                        'Renew it ASAP to restore resolution and avoid losing ownership of the name.'
                    )
                elif semi_expires_in is not None and semi_expires_in <= (
                    constants.net.NAME_EXPIRATION - constants.net.NAME_SEMI_EXPIRATION
                ):
                    status = _('Semi-Expiring Soon')
                    status_tooltip = _(
                        'This name will stop resolving soon if it is not renewed. Renew it ASAP to keep it resolving.'
                    )
                else:
                    status = _('Confirmed')
            else:
                if name_op['op'] == OP_NAME_UPDATE:
                    status = _('Update Pending')
                else:
                    status = _('Registration Pending, ETA %dmin') % 10

        if 'name' in name_op:
            name = name_op['name']
            formatted_name = format_name_identifier(name)
            value = name_op['value']
            formatted_value = format_name_value(value)
        else:
            name = None
            formatted_name = ''
            value = None
            formatted_value = ''

        formatted_expires_dt = expires_datetime.isoformat(' ')[:-3] if expires_datetime is not None else ''
        formatted_semi_dt = semi_expires_datetime.isoformat(' ')[:-3] if semi_expires_datetime is not None else ''
        formatted_expires_in = (
            _(
                'Semi-Expires in %d blocks\nExpires %s (in %d blocks)\n'
                'Date/time is only an estimate; do not rely on it!'
            ) % (semi_expires_in, formatted_expires_dt, expires_in)
            if expires_in is not None and semi_expires_in is not None
            else ''
        )

        txout = f"{txid}:{vout}"
        self._utxo_dict[txout] = utxo

        labels = [formatted_name, formatted_value, formatted_semi_dt, status]
        utxo_item = [QStandardItem(x) for x in labels]
        self.set_editability(utxo_item)
        utxo_item[self.Columns.NAME].setFont(QFont(MONOSPACE_FONT))
        utxo_item[self.Columns.VALUE].setFont(QFont(MONOSPACE_FONT))
        utxo_item[self.Columns.NAME].setData(txout, self.ROLE_TXOUT)
        utxo_item[self.Columns.NAME].setData(name, self.ROLE_NAME)
        utxo_item[self.Columns.NAME].setData(value, self.ROLE_VALUE)

        utxo_item[self.Columns.NAME].setToolTip(_("Double-click name to configure"))
        utxo_item[self.Columns.VALUE].setToolTip(_("Double-click name to configure"))
        utxo_item[self.Columns.SEMI_EXPIRES_IN].setToolTip(formatted_expires_in)
        if status_tooltip is not None:
            utxo_item[self.Columns.STATUS].setToolTip(status_tooltip)

        address = utxo.address
        if address and (self.wallet.is_frozen_address(address) or self.wallet.is_frozen_coin(utxo)):
            utxo_item[self.Columns.NAME].setBackground(ColorScheme.BLUE.as_color(True))
            if self.wallet.is_frozen_address(address) and self.wallet.is_frozen_coin(utxo):
                utxo_item[self.Columns.NAME].setToolTip(_('Address and coin are frozen'))
            elif self.wallet.is_frozen_address(address):
                utxo_item[self.Columns.NAME].setToolTip(_('Address is frozen'))
            else:
                utxo_item[self.Columns.NAME].setToolTip(_('Coin is frozen'))
        self.std_model.appendRow(utxo_item)

    def selected_txouts(self) -> List[str]:
        return [idx.data(self.ROLE_TXOUT) for idx in self.selected_in_column(self.Columns.NAME)]

    def selected_identifiers(self) -> List[Optional[bytes]]:
        return [idx.data(self.ROLE_NAME) for idx in self.selected_in_column(self.Columns.NAME)]

    def selected_values(self) -> List[Optional[bytes]]:
        return [idx.data(self.ROLE_VALUE) for idx in self.selected_in_column(self.Columns.NAME)]

    def create_menu(self, position):
        selected = self.selected_txouts()
        if not selected:
            return
        menu = QMenu()
        menu.addAction(_("Renew"), self.renew_selected_items)
        if len(selected) == 1:
            txid = selected[0].split(':')[0]
            tx = self.wallet.db.get_transaction(txid)
            if tx:
                label = self.wallet.get_label_for_txid(txid) or None
                menu.addAction(_("Configure"), self.configure_selected_item)
                menu.addAction(_("Transaction Details"), lambda: self.main_window.show_transaction(tx, tx_desc=label))

        col = self.indexAt(position).column()
        if col == self.Columns.NAME:
            selected_data, selected_data_type = self.selected_identifiers(), "identifier"
        elif col == self.Columns.VALUE:
            selected_data, selected_data_type = self.selected_values(), "value"
        else:
            selected_data, selected_data_type = None, ""

        if selected_data and len(selected_data) == 1 and selected_data[0] is not None:
            data = selected_data[0]
            try:
                copy_ascii = data.decode('ascii')
                menu.addAction(
                    _("Copy {} as ASCII").format(selected_data_type),
                    lambda: self.main_window.app.clipboard().setText(copy_ascii),
                )
            except UnicodeDecodeError:
                pass
            copy_hex = data.hex()
            menu.addAction(
                _("Copy {} as hex").format(selected_data_type),
                lambda: self.main_window.app.clipboard().setText(copy_hex),
            )

        menu.exec(self.viewport().mapToGlobal(position))

    def renew_selected_items(self):
        selected = self.selected_in_column(self.Columns.NAME)
        if not selected:
            return
        password = None
        if self.wallet.has_password():
            password = self.main_window.password_dialog(
                _("Enter your password to renew the selected name(s):")
            )
            if password is None:
                return
        name_update = self.main_window.console.namespace.get('name_update')
        broadcast = self.main_window.console.namespace.get('broadcast')
        addtransaction = self.main_window.console.namespace.get('addtransaction')

        for idx in selected:
            identifier = idx.data(self.ROLE_NAME)
            if identifier is None:
                continue
            try:
                tx = name_update(
                    identifier.hex(),
                    name_encoding='hex',
                    password=password,
                    wallet=self.wallet,
                )
            except NameUpdatedTooRecentlyError:
                continue
            except (NotEnoughFunds, NoDynamicFeeEstimates) as e:
                self.main_window.show_message(str(e))
                return
            except InternalAddressCorruption as e:
                self.main_window.show_error(str(e))
                raise
            except BaseException as e:
                traceback.print_exc(file=sys.stdout)
                self.main_window.show_message(str(e))
                return

            if not tx:
                return

            try:
                broadcast(tx)
            except Exception as e:
                self.main_window.show_error(
                    _("Error broadcasting renewal for %s: %s") % (format_name_identifier(identifier), str(e))
                )
                continue

            status = addtransaction(tx)
            if not status:
                self.main_window.show_error(
                    _("Error adding renewal for %s to wallet") % format_name_identifier(identifier)
                )

    def configure_selected_item(self):
        selected = self.selected_in_column(self.Columns.NAME)
        if not selected or len(selected) != 1:
            return
        idx = selected[0]
        identifier = idx.data(self.ROLE_NAME)
        initial_value = idx.data(self.ROLE_VALUE)
        if identifier is None:
            return
        show_configure_name(identifier, initial_value or b'', self.main_window, False)
