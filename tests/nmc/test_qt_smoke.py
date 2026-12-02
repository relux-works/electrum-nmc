"""Offscreen PyQt6 GUI smoke tests for all Namecoin tabs, dialogs, icons, and tx views."""

import cbor2
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QWidget

from electrum import bitcoin, keystore, util
from electrum.gui.qt.nmc.configure_dns_dialog import ConfigureDNSDialog
from electrum.gui.qt.nmc.configure_name_dialog import ConfigureNameDialog
from electrum.gui.qt.nmc.forms.buynamespage import Ui_BuyNamesPage
from electrum.gui.qt.nmc.forms.managenamespage import Ui_ManageNamesPage
from electrum.gui.qt.nmc.tx_views import format_tx_name_fee_str
from electrum.gui.qt.nmc.uno_list import UNOList
from electrum.gui.qt.util import icon_path, read_QIcon
from electrum.nmc.names import NAME_LOCKED_VALUE, OP_NAME_NEW, OP_NAME_UPDATE
from electrum.simple_config import SimpleConfig
from electrum.transaction import PartialTransaction, PartialTxInput, PartialTxOutput, Transaction, TxOutpoint
from electrum.wallet import Standard_Wallet
from electrum.wallet_db import WalletDB


class _StubMainWindow(QWidget):
    """Minimal ElectrumWindow stub for offscreen widget instantiation."""

    def __init__(self, wallet, config, app):
        super().__init__()
        self.wallet = wallet
        self.config = config
        self.network = None
        self.app = app
        self.contacts = {}
        self.errors = []
        self.messages = []

    def show_error(self, msg, *args, **kwargs):
        self.errors.append(msg)

    def show_message(self, msg, *args, **kwargs):
        self.messages.append(msg)


class TestNamecoinQt6Smoke(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if util._asyncio_event_loop is None:
            cls._loop, cls._stop_event, cls._loop_thread = util.create_and_start_event_loop()
            cls._owns_loop = True
        else:
            cls._owns_loop = False

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, '_owns_loop', False):
            cls._loop.call_soon_threadsafe(cls._stop_event.set_result, 1)
            cls._loop_thread.join(timeout=5)
            util._asyncio_event_loop = None

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        rootseed = keystore.bip39_to_seed(
            "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about",
            passphrase='',
        )
        ks = keystore.from_bip43_rootseed(rootseed, derivation="m/44'/7'/0'", xtype='standard')
        db = WalletDB('', storage=None, upgrade=True)
        db.put('wallet_type', 'standard')
        db.put('keystore', ks.dump())
        self.config = SimpleConfig({'electrum_path': self._tmpdir.name})
        self.wallet = Standard_Wallet(db, config=self.config)
        self.wallet.synchronize()
        self.win = _StubMainWindow(self.wallet, self.config, self.app)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_nmc_icons_resolve_non_null(self):
        for fname in ("electrum_nmc.png", "namecoin-logo.png", "expired.png"):
            p = icon_path(fname)
            self.assertTrue(os.path.exists(p), f"Missing icon: {p}")
            self.assertIn(os.path.join('nmc', 'icons'), p)
            self.assertFalse(read_QIcon(fname).isNull())

    def test_uno_list_populates_name_utxo(self):
        addr = self.wallet.get_receiving_addresses()[0]
        name_out = PartialTxOutput.from_address_and_value(addr, 0)
        name_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/qt-smoke", "value": b'{"ip":"1.2.3.4"}'})
        dummy_in = PartialTxInput(prevout=TxOutpoint(txid=bytes.fromhex('33' * 32), out_idx=0))
        dummy_in.script_sig = b'\x00'
        tx = Transaction(PartialTransaction.from_io([dummy_in], [name_out], BIP69_sort=False).serialize_to_network())
        self.wallet.adb.add_transaction(tx)
        self.wallet.adb.db.set_addr_history(addr, [(tx.txid(), 5000)])
        self.wallet.adb.invalidate_cache()

        uno = UNOList(self.win)
        uno.update()
        self.assertEqual(uno.std_model.rowCount(), 1)
        self.assertIn("qt-smoke.bit", uno.std_model.item(0, UNOList.Columns.NAME).text())
        self.assertIn("1.2.3.4", uno.std_model.item(0, UNOList.Columns.VALUE).text())
        uno.close()

    def test_configure_name_and_dns_dialogs(self):
        dlg = ConfigureNameDialog(b"d/example", b'{"ip":"1.2.3.4"}', self.win, is_new=False)
        self.assertIn("16 / 520 bytes", dlg.labelValueSize.text())
        self.assertIn("compact", dlg.LabelValidJSON.text().lower())

        # Non-compact JSON warning
        dlg.ui.dataEdit.setText('{ "ip" : "1.2.3.4" }')
        dlg.update_value_from_ascii()
        self.assertIn("not compact", dlg.LabelValidJSON.text().lower())

        # CBOR validation on Hex tab
        cbor_bytes = cbor2.dumps({"ip": "1.2.3.4"})
        dlg.ui.tabWidget.setCurrentIndex(1)
        dlg.ui.dataEditHex.setText(cbor_bytes.hex())
        dlg.update_value_from_hex()
        self.assertIn("Valid CBOR", dlg.LabelValidJSON.text())

        # Transfer address validation via QPayToEdit
        valid_addr = self.wallet.get_receiving_addresses()[0]
        dlg.ui.transferTo.setText(valid_addr)
        self.assertEqual(dlg.get_transfer_address(dlg.ui.transferTo), valid_addr)
        dlg.ui.transferTo.setText("")
        self.assertIsNone(dlg.get_transfer_address(dlg.ui.transferTo))

        # DNS Editor dialog round-trip
        dns_dlg = ConfigureDNSDialog(b'{"ip":"1.2.3.4"}', dlg)
        self.assertEqual(dns_dlg.ui.listDNSRecords.model().rowCount(), 1)
        dns_dlg.ui.editNSHosts.setText("ns1.example.org.")
        dns_dlg.create_ns_record()
        self.assertEqual(dns_dlg.ui.listDNSRecords.model().rowCount(), 2)
        out_bytes = dns_dlg.get_value()
        self.assertIn(b'"ip":"1.2.3.4"', out_bytes)
        self.assertIn(b'"ns":"ns1.example.org."', out_bytes)
        dns_dlg.close()
        dlg.close()

    def test_tx_view_name_registration_fee(self):
        addr = self.wallet.get_receiving_addresses()[0]
        o = PartialTxOutput.from_address_and_value(addr, 0)
        o.add_name_op({"op": OP_NAME_NEW, "commitment": b'\xaa' * 20})
        dummy_in = PartialTxInput(prevout=TxOutpoint(txid=bytes.fromhex('44' * 32), out_idx=0))
        tx = PartialTransaction.from_io([dummy_in], [o], BIP69_sort=False)
        fee_str = format_tx_name_fee_str(tx, lambda s: f"{s / 1e8:.2f}", "NMC")
        self.assertIn("0.01 NMC", fee_str)


if __name__ == '__main__':
    unittest.main()
