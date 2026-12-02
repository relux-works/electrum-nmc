"""Namecoin Configure Name dialog (PyQt6) with JSON/CBOR validation and byte counter."""

import cbor2
import json
import sys
import traceback

from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel

from electrum.i18n import _
from electrum.network import BestEffortRequestFailed, TxBroadcastError
from electrum.nmc.commands_mixin import NameAlreadyExistsError
from electrum.nmc.names import (
    Encoding,
    format_name_identifier,
    format_name_identifier_split,
    get_domain_records,
    identifier_to_namespace,
    name_from_str,
    name_to_str,
    validate_A_record,
    validate_DNSSEC,
    validate_IMPORT,
    validate_SRV,
    validate_SSH,
    validate_TLS,
    validate_domains,
)
from electrum.util import NoDynamicFeeEstimates, NotEnoughFunds
from electrum.wallet import InternalAddressCorruption
from electrum.gui.qt.util import MessageBoxMixin

from .configure_dns_dialog import show_configure_dns
from .forms.configurenamedialog import Ui_ConfigureNameDialog

dialogs = []


def show_configure_name(identifier, value, parent, is_new):
    d = ConfigureNameDialog(identifier, value, parent, is_new)
    dialogs.append(d)
    d.finished.connect(lambda _res, dlg=d: dialogs.remove(dlg) if dlg in dialogs else None)
    d.show()


class ConfigureNameDialog(QDialog, MessageBoxMixin):
    def __init__(self, identifier, value, parent, is_new):
        QDialog.__init__(self, parent=None)

        self.main_window = parent
        self.wallet = self.main_window.wallet
        self.identifier = identifier

        self.ui = Ui_ConfigureNameDialog()
        self.ui.setupUi(self)

        # Add real-time byte-size indicator next to JSON/CBOR status label (PR #394)
        self.labelValueSize = QLabel(self)
        if hasattr(self.ui, 'formLayout'):
            self.ui.formLayout.addRow(_("Size:"), self.labelValueSize)

        if is_new:
            self.setWindowTitle(_("Configure New Name"))
            self.ui.labelSubmitHint.setText(_("Name registration will take approximately 2 to 4 hours."))
            self.accepted.connect(
                lambda: self.register_and_broadcast(self.identifier, self.ui.dataEditHex.text(), self.ui.transferTo)
            )
        else:
            self.setWindowTitle(_("Reconfigure Name"))
            self.ui.labelSubmitHint.setText(_("Name update will take approximately 10 minutes to 2 hours."))
            self.accepted.connect(
                lambda: self.update_and_broadcast(self.identifier, self.ui.dataEditHex.text(), self.ui.transferTo)
            )

        self.SubmitHintText = self.ui.labelSubmitHint.text()
        self.ui.labelSubmitHint.setWordWrap(True)

        formatted_name_split = format_name_identifier_split(self.identifier)
        self.ui.labelNamespace.setText(formatted_name_split.category + ":")
        self.ui.labelName.setText(formatted_name_split.specifics)

        self.namespace = identifier_to_namespace(self.identifier)
        self.namespace_is_dns = self.namespace in ("d", "dd")

        self.ui.btnDNSEditor.setVisible(self.namespace_is_dns)
        self.ui.btnDNSEditor.clicked.connect(
            lambda: show_configure_dns(name_from_str(self.ui.dataEditHex.text(), Encoding.HEX), self)
        )

        self.configure_name_ascii_lineedit = self.ui.dataEdit
        self.configure_name_ascii_lineedit.textEdited.connect(self.update_value_from_ascii)

        self.configure_name_hex_lineedit = self.ui.dataEditHex
        self.configure_name_hex_lineedit.textEdited.connect(self.update_value_from_hex)
        self.configure_name_hex_lineedit.textChanged.connect(self.update_value_size)
        self.configure_name_hex_lineedit.textChanged.connect(self.validate_value_data)

        self.LabelValidJSON = self.ui.labelValidJSON
        self.LabelValidJSON.setWordWrap(True)
        self.configure_name_ascii_lineedit.textChanged.connect(self.validate_value_data)
        self.ui.tabWidget.currentChanged.connect(self.validate_value_data)

        self.set_value(value)

    def set_value(self, value: bytes):
        value_hex = name_to_str(value, Encoding.HEX)
        self.ui.dataEditHex.setText(value_hex)
        self.update_value_from_hex()
        self.update_value_size()
        self.validate_value_data()

    def update_value_size(self):
        hex_text = self.ui.dataEditHex.text().strip()
        try:
            nbytes = len(name_from_str(hex_text, Encoding.HEX))
        except Exception:
            nbytes = len(hex_text) // 2
        if nbytes > 520:
            self.labelValueSize.setText(f"<span style='color: red;'>\u26A0 {nbytes} / 520 bytes</span>")
        else:
            self.labelValueSize.setText(f"{nbytes} / 520 bytes")

    def get_transfer_address(self, transfer_to):
        return transfer_to.get_transfer_address()

    def register_and_broadcast(self, identifier, value_hex, transfer_to):
        recipient_address = self.get_transfer_address(transfer_to)
        if recipient_address is False:
            return
        name_autoregister = self.main_window.console.namespace.get('name_autoregister')
        try:
            name_autoregister(
                name_to_str(identifier, Encoding.HEX),
                value_hex,
                destination=recipient_address,
                wallet=self.wallet,
                name_encoding=Encoding.HEX.value,
                value_encoding=Encoding.HEX.value,
            )
        except (NameAlreadyExistsError, NotEnoughFunds, NoDynamicFeeEstimates) as e:
            formatted_name = format_name_identifier(identifier)
            self.main_window.show_message(_("Error registering ") + formatted_name + ": " + str(e))
        except InternalAddressCorruption as e:
            formatted_name = format_name_identifier(identifier)
            self.main_window.show_error(_("Error registering ") + formatted_name + ": " + str(e))
            raise
        except TxBroadcastError as e:
            self.main_window.show_error(e.get_message_for_gui())
        except BestEffortRequestFailed as e:
            self.main_window.show_error(repr(e))
        except BaseException as e:
            traceback.print_exc(file=sys.stdout)
            formatted_name = format_name_identifier(identifier)
            self.main_window.show_message(_("Error registering ") + formatted_name + ": " + str(e))

    def update_and_broadcast(self, identifier, value_hex, transfer_to):
        recipient_address = self.get_transfer_address(transfer_to)
        if recipient_address is False:
            return
        name_update = self.main_window.console.namespace.get('name_update')
        broadcast = self.main_window.console.namespace.get('broadcast')
        try:
            tx = name_update(
                name_to_str(identifier, Encoding.HEX),
                value_hex,
                destination=recipient_address,
                wallet=self.wallet,
                name_encoding=Encoding.HEX.value,
                value_encoding=Encoding.HEX.value,
            )
        except (NotEnoughFunds, NoDynamicFeeEstimates) as e:
            formatted_name = format_name_identifier(identifier)
            self.main_window.show_message(_("Error creating update for ") + formatted_name + ": " + str(e))
            return
        except InternalAddressCorruption as e:
            formatted_name = format_name_identifier(identifier)
            self.main_window.show_error(_("Error creating update for ") + formatted_name + ": " + str(e))
            raise
        except BaseException as e:
            traceback.print_exc(file=sys.stdout)
            formatted_name = format_name_identifier(identifier)
            self.main_window.show_message(_("Error creating update for ") + formatted_name + ": " + str(e))
            return

        if not tx:
            return
        try:
            broadcast(tx)
        except Exception as e:
            formatted_name = format_name_identifier(identifier)
            self.main_window.show_error(_("Error broadcasting update for ") + formatted_name + ": " + str(e))

    def update_value_from_ascii(self):
        try:
            value_ascii = self.ui.dataEdit.text()
            value = name_from_str(value_ascii, Encoding.ASCII)
            self.ui.dataEditHex.setText(name_to_str(value, Encoding.HEX))
            self.ui.labelSubmitHint.setText(self.SubmitHintText)
            self.ui.btnDNSEditor.setDisabled(False)
            ok_btn = self.ui.buttonBox.button(QDialogButtonBox.StandardButton.Ok)
            if ok_btn:
                ok_btn.setDisabled(len(value) > 520)
        except Exception as e:
            self.ui.labelSubmitHint.setText(f"{e}")
            self.ui.btnDNSEditor.setDisabled(True)

    def update_value_from_hex(self):
        ok_btn = self.ui.buttonBox.button(QDialogButtonBox.StandardButton.Ok)
        try:
            value_hex = self.ui.dataEditHex.text()
            value = name_from_str(value_hex, Encoding.HEX)
            self.ui.labelSubmitHint.setText(self.SubmitHintText)
            self.ui.btnDNSEditor.setDisabled(False)
            if ok_btn:
                ok_btn.setDisabled(len(value) > 520)

            # Only treat hex as CBOR when it decodes to a CBOR map (dict); scalar ASCII strings
            # such as "0", "a1", "b12" can accidentally parse as CBOR ints/strings.
            try:
                cbor_data = cbor2.loads(value)
                if isinstance(cbor_data, dict):
                    # Valid CBOR map: keep DNS Editor enabled (show_configure_dns supports CBOR dicts),
                    # show Hex tab, and clear stale ASCII text.
                    self.ui.tabWidget.setCurrentIndex(1)
                    self.ui.dataEdit.setText("")
                    self.ui.btnDNSEditor.setDisabled(False)
                    return
            except Exception:
                pass

            try:
                value_ascii = name_to_str(value, Encoding.ASCII)
                self.ui.dataEdit.setText(value_ascii)
            except Exception:
                self.ui.tabWidget.setCurrentIndex(1)
                self.ui.btnDNSEditor.setDisabled(True)
        except Exception as e:
            self.ui.labelSubmitHint.setText(f"{e}")
            self.ui.btnDNSEditor.setDisabled(True)
            if ok_btn:
                ok_btn.setDisabled(True)

    def validate_value_data(self):
        """Validate JSON (ASCII tab) or CBOR (Hex tab) and display compactness/diagnostic info."""
        if self.ui.tabWidget.currentIndex() == 1:
            hex_text = self.ui.dataEditHex.text().strip()
            if not hex_text:
                self.LabelValidJSON.clear()
                return
            try:
                raw = name_from_str(hex_text, Encoding.HEX)
            except Exception:
                self.LabelValidJSON.setText(_("Invalid hex"))
                return
            try:
                cbor_obj = cbor2.loads(raw)
                preview = repr(cbor_obj)
                if len(preview) > 120:
                    preview = preview[:117] + "..."
                self.LabelValidJSON.setText(_("✓ Valid CBOR: {}").format(preview))
                return
            except Exception:
                pass

        json_string = self.ui.dataEdit.text()
        if not json_string:
            self.LabelValidJSON.clear()
            return

        try:
            parsed = json.loads(json_string)
        except json.JSONDecodeError:
            self.LabelValidJSON.setText(_("Invalid JSON"))
            return

        address_type_dict = {
            "ip4": "IPv4", "ip6": "IPv6", "tor": "Tor",
            "i2p": "I2P", "freenet": "Freenet", "zeronet": "ZeroNet",
        }
        try:
            records, self.extra_records = get_domain_records(self.ui.labelName.text(), json_string)
            for _domain, record_type, data in records:
                if record_type == "address":
                    if data[0] in address_type_dict:
                        validate_A_record(data[1], address_type_dict[data[0]])
                    elif data[0] in ("ipfs", "ipns"):
                        pass
                    else:
                        raise ValueError("Unknown address type")
                elif record_type in ("cname", "ns"):
                    validate_domains(data)
                elif record_type == "ds":
                    validate_DNSSEC(data[3], data[2], data[1])
                elif record_type == "tls":
                    if isinstance(data, str):
                        validate_TLS(data)
                elif record_type == "sshfp":
                    validate_SSH(data[0], data[1], data[2])
                elif record_type == "txt":
                    pass
                elif record_type == "srv":
                    validate_SRV(data[0], data[1], data[2], data[3])
                elif record_type == "import":
                    validate_IMPORT(data[0])
                else:
                    raise ValueError("Unknown record type")

            compact_json = json.dumps(parsed, sort_keys=True, separators=(',', ':'))
            saved = len(json_string) - len(compact_json)
            if saved > 0:
                self.LabelValidJSON.setText(_("Valid JSON; not compact ({} bytes can be saved)").format(saved))
            else:
                self.LabelValidJSON.setText(_("✓ Valid JSON; compact"))
        except Exception as e:
            self.LabelValidJSON.setText(f"{e}")
