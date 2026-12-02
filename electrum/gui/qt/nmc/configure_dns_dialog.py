"""Namecoin DNS record editor dialog (PyQt6)."""

import cbor2
from copy import deepcopy
from enum import IntEnum
import json
from typing import Dict, List, Union

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QAbstractItemView, QDialog

from electrum.i18n import _
from electrum.nmc.names import (
    add_domain_record,
    get_domain_records,
    validate_A_record,
    validate_DNSSEC,
    validate_IMPORT,
    validate_SRV,
    validate_SSH,
    validate_TLS,
    validate_domains,
)
from electrum.gui.qt.util import MessageBoxMixin

from .forms.dnsdialog import Ui_DNSDialog
from .forms.dnssubdomaindialog import Ui_DNSSubDomainDialog

dialogs = []  # Keep references alive so Python doesn't GC open non-modal dialogs


def show_configure_dns(value, parent):
    if value != b"":
        try:
            cbor_decode_data = cbor2.loads(value)
            if isinstance(cbor_decode_data, dict):
                value = cbor_decode_data
            else:
                raise ValueError("CBOR is not a dict")
        except Exception:
            try:
                json.loads(value)
            except (json.decoder.JSONDecodeError, UnicodeDecodeError):
                parent.show_error(
                    _("Current value of name is not valid JSON; please fix this before using the DNS editor.")
                )
                return

    d = ConfigureDNSDialog(value, parent)
    dialogs.append(d)
    d.finished.connect(lambda _res, dlg=d: dialogs.remove(dlg) if dlg in dialogs else None)
    d.show()


class ConfigureDNSDialog(QDialog, MessageBoxMixin):
    class Columns(IntEnum):
        DOMAIN = 0
        TYPE = 1
        DATA = 2

    headers = {
        Columns.DOMAIN: _('Domain'),
        Columns.TYPE: _('Type'),
        Columns.DATA: _('Data'),
    }

    TEXT_ADD_SUBDOMAIN = "Add Subdomain…"

    def __init__(self, value, parent):
        QDialog.__init__(self, parent=parent)

        self.name_dialog = parent
        self.ui = Ui_DNSDialog()
        self.ui.setupUi(self)
        self.editing_row = None

        identifier = self.name_dialog.identifier.decode('ascii')
        if self.name_dialog.namespace == "d":
            self.base_domain = identifier[len("d/"):] + ".bit"
        elif self.name_dialog.namespace == "dd":
            self.base_domain = "(…).bit"
        else:
            raise Exception(f"Identifier '{identifier}' is not d/ or dd/")

        self.ui.labelTLSDesc.setText(self.ui.labelTLSDesc.text().replace("example.bit", self.base_domain))

        subdomains = {self.base_domain}
        records, self.extra_records = get_domain_records(self.base_domain, value)
        subdomains.update(record[0] for record in records)

        self.ui.comboDomain.addItem(_(self.__class__.TEXT_ADD_SUBDOMAIN))
        for domain in subdomains:
            self.add_domain(domain)

        self.ui.comboDomain.setCurrentIndex(0)
        self.ui.comboDomain.activated.connect(self.domain_changed)

        self.ui.listDNSRecords.setModel(QStandardItemModel(self))
        self.ui.listDNSRecords.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.ui.listDNSRecords.setSortingEnabled(True)
        self.ui.listDNSRecords.model().clear()
        self.update_headers(self.__class__.headers)

        self.update_byte_usage()
        for idx, record in enumerate(records):
            self.insert_record(idx, record)

        self.ui.btnACreate.clicked.connect(self.create_address_record)
        self.ui.btnCNAMECreate.clicked.connect(self.create_cname_record)
        self.ui.btnNSCreate.clicked.connect(self.create_ns_record)
        self.ui.btnDSCreate.clicked.connect(self.create_ds_record)
        self.ui.btnTLSCreate.clicked.connect(self.create_tls_record)
        self.ui.btnSSHFPCreate.clicked.connect(self.create_sshfp_record)
        self.ui.btnTXTCreate.clicked.connect(self.create_txt_record)
        self.ui.btnSRVCreate.clicked.connect(self.create_srv_record)
        self.ui.btnIMPORTCreate.clicked.connect(self.create_import_record)

        self.ui.btnDeleteRecord.clicked.connect(self.delete_selected_records)
        self.ui.btnEditRecord.clicked.connect(self.edit_selected_record)

        self.ui.tabRecords.currentChanged.connect(self.validations_on_tab_changed)
        self.accepted.connect(lambda: self.name_dialog.set_value(self.get_value()))
        self.ui.comboHostType.currentIndexChanged.connect(self.validate_address_input)

        self.ui.ErrorLabel.setWordWrap(True)
        self.ui.editAHostname.textEdited.connect(self.validate_address_input)
        self.ui.editCNAMEAlias.textEdited.connect(self.validate_CNAME_input)
        self.ui.editNSHosts.textEdited.connect(self.validate_NS_input)
        self.ui.editDSHash.textEdited.connect(self.validate_DS_input)
        self.ui.editDSHashType.textEdited.connect(self.validate_DS_input)
        self.ui.editDSAlgorithm.textEdited.connect(self.validate_DS_input)
        self.ui.editTLSData.textChanged.connect(self.validate_TLS_input)
        self.ui.editIMPORTName.textEdited.connect(self.validate_IMPORT_input)
        self.ui.editSSHFPFingerprint.textEdited.connect(self.validate_SSH_input)
        self.ui.editSSHFPAlgorithm.textEdited.connect(self.validate_SSH_input)
        self.ui.editSSHFPFingerprintType.textEdited.connect(self.validate_SSH_input)
        self.ui.editSRVPriority.textEdited.connect(self.validate_SRV_input)
        self.ui.editSRVWeight.textEdited.connect(self.validate_SRV_input)
        self.ui.editSRVPort.textEdited.connect(self.validate_SRV_input)
        self.ui.editSRVHost.textEdited.connect(self.validate_SRV_input)

    def add_domain(self, domain):
        domain_reverse = domain.split(".")[::-1]
        combo = self.ui.comboDomain
        for index in range(combo.count()):
            domain_at_index = combo.itemText(index)
            if domain == domain_at_index:
                combo.setCurrentIndex(index)
                return
            if domain_at_index == _(self.__class__.TEXT_ADD_SUBDOMAIN):
                combo.insertItem(index, domain)
                combo.setCurrentIndex(index)
                return
            if domain_reverse < domain_at_index.split(".")[::-1]:
                combo.insertItem(index, domain)
                combo.setCurrentIndex(index)
                return

    def domain_changed(self, index):
        if self.ui.comboDomain.itemText(index) == _(self.__class__.TEXT_ADD_SUBDOMAIN):
            d = QDialog(parent=self)
            ui = Ui_DNSSubDomainDialog()
            ui.setupUi(d)
            ui.labelDomainName.setText(self.base_domain)

            def _accept_subdomain():
                sub = ui.editSubDomain.text().strip().rstrip('.')
                if not sub:
                    self.ui.comboDomain.setCurrentIndex(0)
                    return
                self.add_domain(sub + "." + self.base_domain)

            ui.btnAdd.accepted.connect(_accept_subdomain)
            d.finished.connect(lambda _res, dlg=d: dialogs.remove(dlg) if dlg in dialogs else None)
            dialogs.append(d)
            d.show()

    def get_selected_domain(self):
        return self.ui.comboDomain.currentText()

    def create_address_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        domain = self.get_selected_domain()
        address_type_dict = {
            "IPv4": "ip4",
            "IPv6": "ip6",
            "Tor": "tor",
            "I2P": "i2p",
            "Freenet": "freenet",
            "IPFS": "ipfs",
            "IPNS": "ipns",
            "ZeroNet": "zeronet",
        }
        address_type = address_type_dict[self.ui.comboHostType.currentText()]
        if address_type == "freenet" and self.has_freenet_record(domain):
            self.show_error(domain + _(" already has a Freenet record."))
            return
        if address_type in ("ipfs", "ipns") and self.has_dnslink_record(domain):
            self.show_error(domain + _(" already has an IPFS or IPNS record."))
            return
        if address_type == "zeronet" and self.has_zeronet_record(domain):
            self.show_error(domain + _(" already has a ZeroNet record."))
            return
        address = self.ui.editAHostname.text()
        self.insert_record(idx, [domain, "address", [address_type, address]])
        self.ui.editAHostname.setText("")

    def create_cname_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        domain = self.get_selected_domain()
        if self.has_cname_record(domain):
            self.show_error(domain + _(" already has a CNAME record."))
            return
        self.insert_record(idx, [domain, "cname", self.ui.editCNAMEAlias.text()])
        self.ui.editCNAMEAlias.setText("")

    def create_ns_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        self.insert_record(idx, [self.get_selected_domain(), "ns", self.ui.editNSHosts.text()])
        self.ui.editNSHosts.setText("")

    def create_ds_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        try:
            data = [
                int(self.ui.editDSKeyTag.text()),
                int(self.ui.editDSAlgorithm.text()),
                int(self.ui.editDSHashType.text()),
                self.ui.editDSHash.text(),
            ]
        except ValueError:
            self.show_error(_("The Keytag, Algorithm, and Hashtype must be integers."))
            return
        self.insert_record(idx, [self.get_selected_domain(), "ds", data])
        self.ui.editDSKeyTag.setText("")
        self.ui.editDSHash.setText("")

    def create_tls_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        self.insert_record(idx, [self.base_domain, "tls", self.ui.editTLSData.toPlainText()])
        self.ui.editTLSData.setPlainText("")

    def create_sshfp_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        try:
            data = [
                int(self.ui.editSSHFPAlgorithm.text()),
                int(self.ui.editSSHFPFingerprintType.text()),
                self.ui.editSSHFPFingerprint.text(),
            ]
        except ValueError:
            self.show_error(_("The Algorithm and Fingerprint Type must be integers."))
            return
        self.insert_record(idx, [self.get_selected_domain(), "sshfp", data])
        self.ui.editSSHFPFingerprint.setText("")

    def create_txt_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        self.insert_record(idx, [self.get_selected_domain(), "txt", self.ui.editTXTData.text()])
        self.ui.editTXTData.setText("")

    def create_srv_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        try:
            data = [
                int(self.ui.editSRVPriority.text()),
                int(self.ui.editSRVWeight.text()),
                int(self.ui.editSRVPort.text()),
                self.ui.editSRVHost.text(),
            ]
        except ValueError:
            self.show_error(_("The Priority, Weight, and Port must be integers."))
            return
        self.insert_record(idx, [self.get_selected_domain(), "srv", data])
        self.ui.editSRVPriority.setText("")
        self.ui.editSRVWeight.setText("")
        self.ui.editSRVPort.setText("")
        self.ui.editSRVHost.setText("")

    def create_import_record(self):
        idx = self.ui.listDNSRecords.model().rowCount()
        self.insert_record(
            idx,
            [self.get_selected_domain(), "import", [self.ui.editIMPORTName.text(), self.ui.editIMPORTSubdomain.text()]],
        )
        self.ui.editIMPORTName.setText("")
        self.ui.editIMPORTSubdomain.setText("")

    def has_freenet_record(self, domain):
        return any(
            idx != self.editing_row and r[0] == domain and r[1] == "address" and r[2][0] == "freenet"
            for idx, r in enumerate(self.get_records())
        )

    def has_dnslink_record(self, domain):
        return any(
            idx != self.editing_row and r[0] == domain and r[1] == "address" and r[2][0] in ("ipfs", "ipns")
            for idx, r in enumerate(self.get_records())
        )

    def has_zeronet_record(self, domain):
        return any(
            idx != self.editing_row and r[0] == domain and r[1] == "address" and r[2][0] == "zeronet"
            for idx, r in enumerate(self.get_records())
        )

    def has_cname_record(self, domain):
        return any(
            idx != self.editing_row and r[0] == domain and r[1] == "cname"
            for idx, r in enumerate(self.get_records())
        )

    def insert_record(self, idx, record):
        domain, record_type, data = record
        if record_type == "address":
            formatted_record_type = "Address"
            prefixes = {
                "ip4": "IPv4: ",
                "ip6": "IPv6: ",
                "tor": "Tor: ",
                "i2p": "I2P: ",
                "freenet": "Freenet: ",
                "zeronet": "ZeroNet: ",
            }
            if data[0] in prefixes:
                formatted_data = prefixes[data[0]] + data[1]
            elif data[0] == "ipfs":
                if data[1].startswith("dnslink=/ipfs/"):
                    data[1] = data[1][len("dnslink=/ipfs/"):]
                formatted_data = "IPFS: " + data[1]
            elif data[0] == "ipns":
                if data[1].startswith("dnslink=/ipns/"):
                    data[1] = data[1][len("dnslink=/ipns/"):]
                formatted_data = "IPNS: " + data[1]
            else:
                raise Exception("Unknown address type")
        elif record_type == "cname":
            formatted_record_type, formatted_data = "CNAME", data
        elif record_type == "ns":
            formatted_record_type, formatted_data = "NS", data
        elif record_type == "ds":
            formatted_record_type, formatted_data = "DS", json.dumps(data)
        elif record_type == "tls":
            formatted_record_type, formatted_data = "TLS", data
        elif record_type == "sshfp":
            formatted_record_type, formatted_data = "SSH", json.dumps(data)
        elif record_type == "txt":
            formatted_record_type, formatted_data = "TXT", json.dumps(data)
        elif record_type == "srv":
            formatted_record_type, formatted_data = "SRV", json.dumps(data)
        elif record_type == "import":
            formatted_record_type, formatted_data = "IMPORT", json.dumps(data)
        else:
            raise Exception("Unknown record type")

        labels = [domain, formatted_record_type, formatted_data]
        record_item = [QStandardItem(x) for x in labels]
        record_item[self.Columns.DOMAIN].setData(domain, Qt.ItemDataRole.UserRole)
        record_item[self.Columns.TYPE].setData(record_type, Qt.ItemDataRole.UserRole)
        record_item[self.Columns.DATA].setData(data, Qt.ItemDataRole.UserRole)
        for cell in record_item:
            cell.setEditable(False)

        self.ui.listDNSRecords.model().insertRow(idx, record_item)
        if self.editing_row is not None:
            self.ui.listDNSRecords.model().removeRow(self.editing_row)
            self.editing_row = None
        for tab_index in range(self.ui.tabRecords.count()):
            self.ui.tabRecords.setTabEnabled(tab_index, True)
        self.update_byte_usage()

    def edit_selected_record(self):
        table = self.ui.listDNSRecords
        rows = {cell.row() for cell in table.selectionModel().selectedIndexes()}
        if len(rows) != 1:
            return
        row = next(iter(rows))
        model = table.model()
        row_indexes = [model.index(row, col) for col in range(model.columnCount())]
        domain, record_type, record_data = [model.data(idx, Qt.ItemDataRole.UserRole) for idx in row_indexes]
        self.ui.comboDomain.setCurrentText(domain)

        if record_type == "address":
            address_type, address_data = record_data
            mapping = {
                "ip4": "IPv4", "ip6": "IPv6", "tor": "Tor", "i2p": "I2P",
                "freenet": "Freenet", "ipfs": "IPFS", "ipns": "IPNS", "zeronet": "ZeroNet",
            }
            self.ui.comboHostType.setCurrentText(mapping[address_type])
            self.ui.editAHostname.setText(address_data)
            self.force_one_tab(self.ui.tabA)
        elif record_type == "cname":
            self.ui.editCNAMEAlias.setText(record_data)
            self.force_one_tab(self.ui.tabCNAME)
        elif record_type == "ns":
            self.ui.editNSHosts.setText(record_data)
            self.force_one_tab(self.ui.tabNS)
        elif record_type == "ds":
            key_tag, algorithm, hash_type, fingerprint = record_data
            self.ui.editDSKeyTag.setText(str(key_tag))
            self.ui.editDSAlgorithm.setText(str(algorithm))
            self.ui.editDSHashType.setText(str(hash_type))
            self.ui.editDSHash.setText(fingerprint)
            self.force_one_tab(self.ui.tabDS)
        elif record_type == "tls":
            if not isinstance(record_data, str):
                self.show_error(_("Only DANE-TA Public Key TLS records can be edited."))
                return
            self.ui.editTLSData.setPlainText(record_data)
            self.force_one_tab(self.ui.tabTLS)
        elif record_type == "sshfp":
            algorithm, fp_type, fp = record_data
            self.ui.editSSHFPAlgorithm.setText(str(algorithm))
            self.ui.editSSHFPFingerprintType.setText(str(fp_type))
            self.ui.editSSHFPFingerprint.setText(fp)
            self.force_one_tab(self.ui.tabSSHFP)
        elif record_type == "txt":
            self.ui.editTXTData.setText(record_data)
            self.force_one_tab(self.ui.tabTXT)
        elif record_type == "srv":
            prio, weight, port, host = record_data
            self.ui.editSRVPriority.setText(str(prio))
            self.ui.editSRVWeight.setText(str(weight))
            self.ui.editSRVPort.setText(str(port))
            self.ui.editSRVHost.setText(host)
            self.force_one_tab(self.ui.tabSRV)
        elif record_type == "import":
            imported_name, imported_subdomain = record_data
            self.ui.editIMPORTName.setText(imported_name)
            self.ui.editIMPORTSubdomain.setText(imported_subdomain)
            self.force_one_tab(self.ui.tabIMPORT)
        else:
            raise Exception("Unknown record type")
        self.editing_row = row

    def force_one_tab(self, tab):
        for tab_index in range(self.ui.tabRecords.count()):
            is_target = self.ui.tabRecords.widget(tab_index) == tab
            self.ui.tabRecords.setTabEnabled(tab_index, is_target)
            if is_target:
                self.ui.tabRecords.setCurrentIndex(tab_index)

    def delete_selected_records(self):
        table = self.ui.listDNSRecords
        rows = sorted({cell.row() for cell in table.selectionModel().selectedIndexes()}, reverse=True)
        model = table.model()
        for row in rows:
            model.removeRow(row)
        self.editing_row = None
        for tab_index in range(self.ui.tabRecords.count()):
            self.ui.tabRecords.setTabEnabled(tab_index, True)
        self.update_byte_usage()

    def get_records(self):
        model = self.ui.listDNSRecords.model()
        records = []
        for row in range(model.rowCount()):
            row_indexes = [model.index(row, col) for col in range(model.columnCount())]
            records.append([model.data(idx, Qt.ItemDataRole.UserRole) for idx in row_indexes])
        return records

    def get_value(self):
        value = deepcopy(self.extra_records)
        if not isinstance(value, dict):
            value = {}
        for record in self.get_records():
            add_domain_record(self.base_domain, value, record)
        if value == {}:
            return b""
        return json.dumps(value, sort_keys=True, separators=(',', ':')).encode("ascii")

    def update_headers(self, headers: Union[List[str], Dict[int, str]]):
        if not isinstance(headers, dict):
            headers = dict(enumerate(headers))
        col_names = [headers[col_idx] for col_idx in sorted(headers.keys())]
        self.ui.listDNSRecords.model().setHorizontalHeaderLabels(col_names)

    def update_byte_usage(self):
        usage = len(self.get_value())
        usage_text = str(usage)
        if usage > 520:
            usage_text = f"<span style='color: red;'>\u26A0 {usage_text}</span>"
        label = self.ui.labelBytes
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setText(usage_text)

    def validate_address_input(self):
        address_type = self.ui.comboHostType.currentText()
        address = self.ui.editAHostname.text()
        try:
            if address:
                validate_A_record(address, address_type)
            self.ui.ErrorLabel.clear()
        except Exception as e:
            self.ui.ErrorLabel.setText(f"Warning: {e}")

    def validate_CNAME_input(self):
        hostname = self.ui.editCNAMEAlias.text()
        try:
            if hostname:
                validate_domains(hostname)
            self.ui.ErrorLabel.clear()
        except Exception as e:
            self.ui.ErrorLabel.setText(f"Warning: {e}")

    def validate_NS_input(self):
        hostname = self.ui.editNSHosts.text()
        try:
            if hostname:
                validate_domains(hostname)
            self.ui.ErrorLabel.clear()
        except Exception as e:
            self.ui.ErrorLabel.setText(f"Warning: {e}")

    def validate_DS_input(self):
        h = self.ui.editDSHash.text()
        ht = self.ui.editDSHashType.text()
        alg = self.ui.editDSAlgorithm.text()
        try:
            ht_i = int(ht) if ht else None
            alg_i = int(alg) if alg else None
            validate_DNSSEC(h, ht_i, alg_i)
            self.ui.ErrorLabel.clear()
        except ValueError:
            self.ui.ErrorLabel.setText("Hashtype and Algorithms must be integers")
        except Exception as e:
            self.ui.ErrorLabel.setText(f"{e}")

    def validate_TLS_input(self):
        try:
            pk = self.ui.editTLSData.toPlainText()
            if pk:
                validate_TLS(pk)
            self.ui.ErrorLabel.clear()
        except Exception as e:
            self.ui.ErrorLabel.setText(f"{e}")

    def validate_IMPORT_input(self):
        nmc_name = self.ui.editIMPORTName.text()
        if nmc_name:
            try:
                validate_IMPORT(nmc_name)
                self.ui.ErrorLabel.clear()
            except Exception as e:
                self.ui.ErrorLabel.setText(f"Warning: {e}")
        else:
            self.ui.ErrorLabel.clear()

    def validate_SSH_input(self) -> None:
        fp = self.ui.editSSHFPFingerprint.text()
        fp_type = self.ui.editSSHFPFingerprintType.text()
        alg = self.ui.editSSHFPAlgorithm.text()
        try:
            fp_i = int(fp_type) if fp_type else None
            alg_i = int(alg) if alg else None
            validate_SSH(alg_i, fp_i, fp)
            self.ui.ErrorLabel.clear()
        except ValueError:
            self.ui.ErrorLabel.setText("Fingerprint type and Algorithm must be integers")
        except Exception as e:
            self.ui.ErrorLabel.setText(f"{e}")

    def validate_SRV_input(self) -> None:
        prio = self.ui.editSRVPriority.text()
        weight = self.ui.editSRVWeight.text()
        port = self.ui.editSRVPort.text()
        host = self.ui.editSRVHost.text()
        try:
            p_i = int(prio) if prio else None
            w_i = int(weight) if weight else None
            pt_i = int(port) if port else None
            validate_SRV(p_i, w_i, pt_i, host)
            self.ui.ErrorLabel.clear()
        except ValueError:
            self.ui.ErrorLabel.setText("Priority, Weight and Port must be non-negative integers")
        except Exception as e:
            self.ui.ErrorLabel.setText(f"{e}")

    def validations_on_tab_changed(self):
        idx = self.ui.tabRecords.currentIndex()
        handlers = {
            0: self.validate_address_input,
            1: self.validate_CNAME_input,
            2: self.validate_NS_input,
            3: self.validate_DS_input,
            4: self.validate_TLS_input,
            5: self.validate_SRV_input,
            7: self.validate_IMPORT_input,
            8: self.validate_SSH_input,
        }
        fn = handlers.get(idx)
        if fn:
            fn()
        else:
            self.ui.ErrorLabel.clear()
