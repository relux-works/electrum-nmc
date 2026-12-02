"""Namecoin tabs and window helpers mixin for ElectrumWindow (PyQt6)."""

from PyQt6.QtWidgets import QWidget

from electrum import constants, util
from electrum.i18n import _
from electrum.network import BestEffortRequestFailed
from electrum.nmc.commands_mixin import (
    NameNotFoundError,
    NameSemiExpiredError,
    NameUnconfirmedError,
)
from electrum.commands import NotSynchronizedException
from electrum.nmc.names import (
    Encoding,
    format_name_identifier,
    get_wallet_name_count,
    name_from_str,
    name_new_mature_in,
    name_to_str,
)
from electrum.transaction import Transaction

from .configure_name_dialog import show_configure_name
from .forms.buynamespage import Ui_BuyNamesPage
from .forms.managenamespage import Ui_ManageNamesPage
from .uno_list import UNOList


class NamecoinMainWindowMixin:
    """Adds Buy Names tab, Manage Names tab, status bar name counter, and queued-tx auto-broadcast."""

    def init_nmc_tabs(self, tabs, read_QIcon):
        self.buy_names_tab = self.create_buy_names_tab()
        self.names_tab = self.create_names_tab()
        tabs.addTab(self.buy_names_tab, read_QIcon("namecoin-logo.png"), _('Buy Names'))
        tabs.addTab(self.names_tab, read_QIcon("namecoin-logo.png"), _('Manage Names'))

    def get_nmc_status_suffix(self) -> str:
        confirmed_count, pending_count = get_wallet_name_count(self.wallet, self.network)
        return f", {confirmed_count} {_('names')}, {pending_count} {_('pending registration')}"

    def create_buy_names_tab(self) -> QWidget:
        w = QWidget()
        self.buy_names_ui = Ui_BuyNamesPage()
        self.buy_names_ui.setupUi(w)

        self.buy_names_new_name_ascii_lineedit = self.buy_names_ui.registerNameAscii
        self.buy_names_new_name_ascii_lineedit.textEdited.connect(self.update_register_name_from_ascii)

        self.buy_names_new_name_hex_lineedit = self.buy_names_ui.registerNameHex
        self.buy_names_new_name_hex_lineedit.textChanged.connect(self.update_buy_names_preview)
        self.buy_names_new_name_hex_lineedit.textEdited.connect(self.update_register_name_from_hex)

        self.buy_names_new_name_domain_lineedit = self.buy_names_ui.registerNameDomain
        self.buy_names_new_name_domain_lineedit.textEdited.connect(self.update_register_name_from_domain)

        self.buy_names_preview_label = self.buy_names_ui.previewLabel
        self.buy_names_check_name_availability_button = self.buy_names_ui.checkNameButton
        self.buy_names_check_name_availability_button.clicked.connect(self.check_name_availability)

        self.buy_names_status_label = self.buy_names_ui.statusLabel
        self.buy_names_register_button = self.buy_names_ui.registerNameButton
        self.buy_names_register_button.clicked.connect(self.register_new_name)
        self.buy_names_register_button.hide()
        return w

    def update_buy_names_preview(self):
        self.buy_names_register_button.hide()
        self.buy_names_status_label.setText("")
        try:
            identifier_hex = self.buy_names_new_name_hex_lineedit.text()
            identifier = name_from_str(identifier_hex, Encoding.HEX)
            self.buy_names_preview_label.setText(_("Name to register: ") + format_name_identifier(identifier))
            self.buy_names_check_name_availability_button.setEnabled(True)
        except Exception as e:
            self.buy_names_preview_label.setText(f"Error: {e}")
            self.buy_names_check_name_availability_button.setEnabled(False)

    def update_register_name_from_hex(self):
        try:
            identifier_hex = self.buy_names_new_name_hex_lineedit.text()
            identifier = name_from_str(identifier_hex, Encoding.HEX)
            try:
                identifier_ascii = name_to_str(identifier, Encoding.ASCII)
                self.buy_names_new_name_ascii_lineedit.setText(identifier_ascii)
                if identifier_hex.startswith("642f"):
                    self.buy_names_new_name_domain_lineedit.setText(identifier_ascii[len("d/"):] + ".bit")
                else:
                    self.buy_names_new_name_domain_lineedit.setText("")
            except Exception:
                pass
        except Exception as e:
            self.buy_names_preview_label.setText(f"Error: {e}")
            self.buy_names_check_name_availability_button.setEnabled(False)

    def update_register_name_from_ascii(self):
        try:
            identifier_ascii = self.buy_names_new_name_ascii_lineedit.text()
            identifier = name_from_str(identifier_ascii, Encoding.ASCII)
            identifier_hex = name_to_str(identifier, Encoding.HEX)
            self.buy_names_new_name_hex_lineedit.setText(identifier_hex)
            if identifier_hex.startswith("642f"):
                self.buy_names_new_name_domain_lineedit.setText(identifier_ascii[len("d/"):] + ".bit")
            else:
                self.buy_names_new_name_domain_lineedit.setText("")
        except Exception as e:
            self.buy_names_preview_label.setText(f"Error: {e}")
            self.buy_names_check_name_availability_button.setEnabled(False)

    def update_register_name_from_domain(self):
        try:
            domain_text = self.buy_names_new_name_domain_lineedit.text()
            if domain_text.endswith(".bit"):
                label_bytes = domain_text[:-len(".bit")].encode('ascii')
                identifier_hex = name_to_str(label_bytes, Encoding.HEX)
                self.buy_names_new_name_hex_lineedit.setText("642f" + identifier_hex)
                self.buy_names_new_name_ascii_lineedit.setText("d/" + domain_text[:-len(".bit")])
                self.update_buy_names_preview()
            else:
                raise ValueError("Domain must end with '.bit'")
            self.buy_names_check_name_availability_button.setEnabled(True)
        except ValueError as e:
            self.buy_names_preview_label.setText(f"Error: {e}")
            self.buy_names_check_name_availability_button.setEnabled(False)

    def check_name_availability(self):
        identifier_hex = self.buy_names_new_name_hex_lineedit.text()
        identifier = name_from_str(identifier_hex, Encoding.HEX)
        identifier_formatted = format_name_identifier(identifier)

        name_list = self.console.namespace.get('name_list')
        name_show = self.console.namespace.get('name_show')

        name_exists = True
        name_pending_mine = False
        name_snipe_pending_mine = False
        name_pending_unverified = False
        name_valid = True
        name_mine = False
        name_mine_unverified = False
        chain_syncing = False

        try:
            name_list_result = name_list(
                identifier=identifier_hex,
                wallet=self.wallet,
                name_encoding=Encoding.HEX.value,
                value_encoding=Encoding.HEX.value,
            )
            for item in name_list_result:
                if not item["expired"] and item["ismine"]:
                    chain_height = self.network.get_local_height()
                    mature_in = name_new_mature_in(item["height"], chain_height)
                    if mature_in is not None and mature_in <= 0:
                        name_mine = True
                    else:
                        name_mine_unverified = True

            for queue_item in self.wallet.db.queued_transactions.values():
                tx = Transaction(queue_item["tx"])
                for o in tx.outputs():
                    if o.name_op is not None and o.name_op.get("name") == identifier:
                        trigger_depth = queue_item["sendWhen"]["confirmations"]
                        if trigger_depth == 12:
                            name_pending_mine = True
                        elif trigger_depth == constants.net.NAME_EXPIRATION + 1:
                            name_snipe_pending_mine = True

            if not name_mine and not name_pending_mine and not name_snipe_pending_mine:
                show_res = name_show(
                    identifier_hex,
                    wallet=self.wallet,
                    name_encoding=Encoding.HEX.value,
                    value_encoding=Encoding.HEX.value,
                )
                name_mine = bool(show_res.get("ismine"))
        except NameUnconfirmedError:
            name_pending_unverified = True
        except NameNotFoundError:
            name_exists = False
        except NotSynchronizedException:
            chain_syncing = True
        except util.BitcoinException:
            name_valid = False
        except NameSemiExpiredError:
            pass
        except BestEffortRequestFailed as e:
            self.show_error(repr(e))
            return

        if chain_syncing:
            self.buy_names_register_button.hide()
            self.buy_names_status_label.setText(_("The blockchain is still syncing; please wait and then try again."))
        elif not name_valid:
            self.buy_names_register_button.hide()
            self.buy_names_status_label.setText(
                _("That name is invalid (probably exceeded the 255-byte limit) and therefore cannot be registered.")
            )
        elif name_mine:
            self.buy_names_register_button.hide()
            self.buy_names_status_label.setText(_("You already own ") + identifier_formatted + _("!"))
        elif name_pending_mine:
            self.buy_names_register_button.hide()
            self.buy_names_status_label.setText(_("You already have a registration pending for ") + identifier_formatted + _("!"))
        elif name_snipe_pending_mine:
            self.buy_names_register_button.hide()
            self.buy_names_status_label.setText(
                _("You already have a snipe pending for ") + identifier_formatted
                + _("! Your snipe will be broadcast if/when the name expires.")
            )
        elif name_exists and not name_pending_unverified:
            self.buy_names_register_button.hide()
            self.buy_names_status_label.setText(identifier_formatted + _(" is already registered, sorry!"))
        elif name_pending_unverified:
            self.buy_names_register_button.show()
            who = _("you") if name_mine_unverified else _("someone else")
            self.buy_names_status_label.setText(
                _("The server reports that {} already registered {} in approximately the past 2 hours, "
                  "but Electrum-NMC couldn't verify this. If you believe the server is wrong, you can try "
                  "to register it, but you may forfeit the name registration fee.").format(who, identifier_formatted)
            )
        else:
            self.buy_names_register_button.show()
            self.buy_names_status_label.setText(identifier_formatted + _(" is available to register!"))

    def register_new_name(self):
        identifier_hex = self.buy_names_new_name_hex_lineedit.text()
        identifier = name_from_str(identifier_hex, Encoding.HEX)
        show_configure_name(identifier, b'', self, True)

    def create_names_tab(self) -> QWidget:
        w = QWidget()
        self.names_ui = Ui_ManageNamesPage()
        self.names_ui.setupUi(w)

        self.names_uno_list = l = UNOList(self)
        old_item = self.names_ui.verticalLayout.replaceWidget(self.names_ui.tableView, self.names_uno_list)
        self.names_ui.tableView = self.names_uno_list
        if old_item and old_item.widget():
            old_item.widget().setParent(None)

        self.names_configure_button = self.names_ui.configureNameButton
        self.names_configure_button.clicked.connect(l.configure_selected_item)
        self.names_renew_button = self.names_ui.renewNameButton
        self.names_renew_button.clicked.connect(l.renew_selected_items)

        l.selectionModel().selectionChanged.connect(self.update_name_buttons_enabled)
        self.update_name_buttons_enabled()
        return w

    def update_name_buttons_enabled(self):
        selected = self.names_uno_list.selected_in_column(UNOList.Columns.NAME)
        if not selected:
            self.names_configure_button.setDisabled(True)
            self.names_configure_button.setToolTip(
                _('Change the value of the selected name or transfer ownership (you must select a name first)')
            )
            self.names_renew_button.setDisabled(True)
            self.names_renew_button.setToolTip(
                _('Renew the selected names with their current values (you must select at least 1 name first)')
            )
        elif len(selected) == 1:
            self.names_configure_button.setEnabled(True)
            self.names_configure_button.setToolTip(_('Change the value of the selected name or transfer ownership'))
            self.names_renew_button.setEnabled(True)
            self.names_renew_button.setToolTip(_('Renew the selected names with their current values'))
        else:
            self.names_configure_button.setDisabled(True)
            self.names_configure_button.setToolTip(_('You must select only a single name to configure'))
            self.names_renew_button.setEnabled(True)
            self.names_renew_button.setToolTip(_('Renew the selected names with their current values'))

    def update_queued_transactions(self):
        if not self.network or not getattr(self.wallet.db, 'queued_transactions', None):
            return
        fn = self.console.namespace.get('updatequeuedtransactions')
        if fn is None:
            return
        try:
            status, msg = fn(wallet=self.wallet)
            if not status:
                self.show_error(
                    _("Error broadcasting the following queued transactions (you'll need to manually broadcast them): ")
                    + str(msg)
                )
        except Exception as e:
            self.logger.warning(f"update_queued_transactions error: {e!r}")

    def nmc_show_update_check(self):
        from electrum import constants, version

        releases_url = f"{constants.GIT_REPO_URL}/releases"
        self.show_message(
            _("Electrum-NMC {} releases are published at:<br/><a href='{u}'>{u}</a>").format(
                version.ELECTRUM_VERSION, u=releases_url
            ),
            rich_text=True,
        )

    def nmc_on_sweep_prepared(self, result, addr: str):
        from electrum.nmc.wallet_hooks import nmc_prepare_gui_sweep
        from electrum.util import UserFacingException

        coins, keypairs = result
        try:
            coins, outputs = nmc_prepare_gui_sweep(coins, to_address=addr, network=self.network)
        except UserFacingException as e:
            self.show_error(str(e))
            return
        self.warn_if_watching_only()
        self.send_tab.pay_onchain_dialog(
            outputs, external_keypairs=keypairs, get_coins=lambda *args, **kwargs: coins
        )
