"""Unit and safety tests for Namecoin transactions, wallet UTXO protection, sweep, and legacy DB migration."""

import asyncio
import json
import os
import tempfile
import unittest

from electrum import bitcoin, constants, keystore, util
from electrum.commands import Commands
from electrum.fee_policy import FeePolicy
from electrum.nmc.names import (
    NAME_LOCKED_VALUE,
    OP_NAME_FIRSTUPDATE,
    OP_NAME_NEW,
    OP_NAME_UPDATE,
    build_name_commitment,
    name_op_to_script,
)
from electrum.nmc.tx_hooks import NAMECOIN_VERSION
from electrum.nmc.wallet_hooks import nmc_build_sweep_outputs, nmc_create_name_transaction
from electrum.simple_config import SimpleConfig
from electrum.transaction import PartialTransaction, PartialTxInput, PartialTxOutput, Transaction, TxOutpoint
from electrum.wallet import Standard_Wallet
from electrum.wallet_db import WalletDB


def _make_wallet(seed_type: str = 'standard', tmpdir: str = None) -> Standard_Wallet:
    seed_phrase = (
        "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
    )
    rootseed = keystore.bip39_to_seed(seed_phrase, passphrase='')
    if seed_type == 'segwit':
        ks = keystore.from_bip43_rootseed(rootseed, derivation="m/84'/7'/0'", xtype='p2wpkh')
    else:
        ks = keystore.from_bip43_rootseed(rootseed, derivation="m/44'/7'/0'", xtype='standard')
    db = WalletDB('', storage=None, upgrade=True)
    db.put('wallet_type', 'standard')
    db.put('keystore', ks.dump())
    cfg = SimpleConfig({'electrum_path': tmpdir} if tmpdir else {})
    w = Standard_Wallet(db, config=cfg)
    w.synchronize()
    return w


def _fund_tx(outputs, prev_txid_hex: str = '11' * 32) -> Transaction:
    dummy_in = PartialTxInput(prevout=TxOutpoint(txid=bytes.fromhex(prev_txid_hex), out_idx=0))
    dummy_in.script_sig = b'\x00'
    tx = PartialTransaction.from_io([dummy_in], outputs, BIP69_sort=False)
    return Transaction(tx.serialize_to_network(include_sigs=True))


class TestNamecoinWalletSafetyAndTx(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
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

    def tearDown(self):
        self._tmpdir.cleanup()

    def _run_wallet_scenario(self, seed_type: str):
        w = _make_wallet(seed_type, self._tmpdir.name)
        addr_coin = w.get_receiving_addresses()[0]
        addr_name = w.get_receiving_addresses()[1]
        addr_ext = bitcoin.hash160_to_p2pkh(b'\x99' * 20)

        # 1. Fund wallet with 1.0 NMC regular UTXO + 0.01 NMC active name_update UTXO
        coin_out = PartialTxOutput.from_address_and_value(addr_coin, 100_000_000)
        name_out = PartialTxOutput.from_address_and_value(addr_name, 0)
        name_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/safety", "value": b'{"ip":"1.2.3.4"}'})
        self.assertEqual(name_out.value, NAME_LOCKED_VALUE)
        self.assertEqual(name_out.value_display, 0)

        fund_coin_tx = _fund_tx([coin_out], '11' * 32)
        fund_name_tx = _fund_tx([name_out], '22' * 32)
        self.assertEqual(fund_name_tx.version, NAMECOIN_VERSION)

        w.adb.add_transaction(fund_coin_tx)
        w.adb.add_transaction(fund_name_tx)
        # Mark both confirmed at height 1000
        w.adb.db.set_addr_history(addr_coin, [(fund_coin_tx.txid(), 1000)])
        w.adb.db.set_addr_history(addr_name, [(fund_name_tx.txid(), 1000)])
        w.adb.db.add_verified_tx(fund_coin_tx.txid(), util.TxMinedInfo(_height=1000, timestamp=1700000000, txpos=1, header_hash='00' * 32))
        w.adb.db.add_verified_tx(fund_name_tx.txid(), util.TxMinedInfo(_height=1000, timestamp=1700000000, txpos=2, header_hash='00' * 32))
        w.adb.db.put('stored_height', 1020)
        w.adb.invalidate_cache()

        # SAFETY INVARIANT 1: get_spendable_coins MUST EXCLUDE name UTXOs by default
        spendable = w.get_spendable_coins()
        self.assertEqual(len(spendable), 1)
        self.assertIsNone(spendable[0].name_op)
        self.assertEqual(spendable[0].value_sats(), 100_000_000)

        # SAFETY INVARIANT 2: get_balance hides 0.01 NMC locked inside name output AND matches get_history()
        c, u, x = w.get_balance()
        self.assertEqual((c, u, x), (100_000_000, 0, 0))
        hist = w.adb.get_history(w.get_addresses())
        self.assertEqual(hist[-1].balance, 100_000_000)

        # SAFETY INVARIANT 3: Spend-max ('!') regular payment MUST NOT touch name UTXO!
        max_tx = w.make_unsigned_transaction(
            outputs=[PartialTxOutput.from_address_and_value(addr_ext, '!')],
            fee_policy=FeePolicy('feerate:1000'),
        )
        for txin in max_tx.inputs():
            self.assertIsNone(txin.name_op, "Spend-max MUST NEVER select a name UTXO!")
        self.assertEqual(max_tx.version, 2)

        # 4. Name update: spend name UTXO explicitly, sign, and verify scriptCode rule!
        upd_out = PartialTxOutput.from_address_and_value(addr_name, 0)
        upd_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/safety", "value": b'{"ip":"5.6.7.8"}'})
        upd_tx = nmc_create_name_transaction(
            w,
            [upd_out],
            fee_policy=FeePolicy('feerate:1000'),
            name_input_identifiers=[b"d/safety"],
        )
        self.assertEqual(upd_tx.version, NAMECOIN_VERSION)
        self.assertTrue(upd_tx.is_complete())

        # Check consensus sighash scriptCode rule:
        # P2PKH name input MUST include name_op prefix in scriptCode; SegWit MUST NOT!
        name_txins = [ti for ti in upd_tx.inputs() if ti.name_op is not None]
        self.assertEqual(len(name_txins), 1)
        name_txin = name_txins[0]
        # Construct unsigned copy to test PartialTxInput.get_scriptcode_for_sighash()
        name_txin_unsigned = nmc_create_name_transaction(
            w,
            [upd_out],
            fee_policy=FeePolicy('feerate:1000'),
            name_input_identifiers=[b"d/safety"],
            unsigned=True,
        )
        ti_u = [ti for ti in name_txin_unsigned.inputs() if ti.name_op is not None][0]
        sc = ti_u.get_scriptcode_for_sighash()
        prefix = name_op_to_script(ti_u.name_op)
        if seed_type == 'standard':
            self.assertTrue(sc.startswith(prefix), "P2PKH name input scriptCode MUST start with name_op prefix")
        else:
            self.assertFalse(sc.startswith(prefix), "SegWit name input scriptCode MUST NOT start with name_op prefix")

        # 5. Deterministic HKDF salt + name_new + name_firstupdate flow
        s1 = w.name_salt(b"d/newdomain", addr_coin, None)
        s2 = w.name_salt(b"d/newdomain", addr_coin, None)
        self.assertEqual(len(s1), 20)
        self.assertEqual(s1, s2)
        self.assertNotEqual(s1, w.name_salt(b"d/other", addr_coin, None))

        # 6. Disallow >1 name output in a single tx
        bad_out1 = PartialTxOutput.from_address_and_value(addr_name, 0)
        bad_out1.add_name_op({"op": OP_NAME_NEW, "commitment": b'\x01' * 20})
        bad_out2 = PartialTxOutput.from_address_and_value(addr_name, 0)
        bad_out2.add_name_op({"op": OP_NAME_NEW, "commitment": b'\x02' * 20})
        with self.assertRaises(Exception):
            w.make_unsigned_transaction(outputs=[bad_out1, bad_out2], fee_policy=FeePolicy('feerate:1000'))

        # 7. Queued transaction change-address reuse protection (PR #401)
        chg1 = w.get_change_addresses_for_new_transaction()[0]
        queued_tx = _fund_tx([PartialTxOutput.from_address_and_value(chg1, 50_000)])
        w.adb.queue_transaction(queued_tx.txid(), {"tx": queued_tx.serialize(), "sendWhen": {"txid": fund_coin_tx.txid(), "confirmations": 12}})
        chg2 = w.get_change_addresses_for_new_transaction()[0]
        self.assertNotEqual(chg1, chg2, "Queued transaction change address must not be reused")

    def test_p2pkh_wallet_safety_and_signing(self):
        self._run_wallet_scenario('standard')

    def test_segwit_wallet_safety_and_signing(self):
        self._run_wallet_scenario('segwit')

    def test_sweep_preserves_name_with_exact_locked_value(self):
        dest_addr = bitcoin.hash160_to_p2pkh(b'\x77' * 20)
        src_addr = bitcoin.hash160_to_p2pkh(b'\x88' * 20)

        name_out = PartialTxOutput.from_address_and_value(src_addr, 0)
        name_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/swept", "value": b'{"ip":"9.9.9.9"}'})
        coin_out = PartialTxOutput.from_address_and_value(src_addr, 5_000_000)
        prev_tx = _fund_tx([name_out, coin_out])

        in0 = PartialTxInput(prevout=TxOutpoint(txid=bytes.fromhex(prev_tx.txid()), out_idx=0))
        in0.utxo = prev_tx
        in1 = PartialTxInput(prevout=TxOutpoint(txid=bytes.fromhex(prev_tx.txid()), out_idx=1))
        in1.utxo = prev_tx

        outputs = nmc_build_sweep_outputs(
            [in0, in1],
            to_address=dest_addr,
            fee_policy=FeePolicy('fixed:10000'),
            network=None,
            dust_threshold_sat=546,
        )
        self.assertEqual(len(outputs), 2)
        self.assertEqual(outputs[0].name_op["op"], OP_NAME_UPDATE)
        self.assertEqual(outputs[0].name_op["name"], b"d/swept")
        self.assertEqual(outputs[0].name_op["value"], b'{"ip":"9.9.9.9"}')
        self.assertEqual(outputs[0].value, NAME_LOCKED_VALUE)
        self.assertEqual(outputs[0].value_display, 0)
        self.assertEqual(outputs[1].value, 5_000_000 - 10_000)

    def test_legacy_410_wallet_migration_preserves_queued_transactions(self):
        legacy_wallet_json = {
            "seed_version": 37,
            "wallet_type": "standard",
            "use_encryption": False,
            "keystore": {
                "type": "bip32",
                "xpub": "xpub661MyMwAqRbcFtXgS5sYJABqqG9YLmC4Q1Rdap9gSE8NqtwybGhePY2gZ29ESFjqJoCu1Rupje8YtGqsefD265TMg7usUDFdp6W1EGMcet8",
                "xprv": None,
                "derivation": "m/44'/7'/0'",
            },
            "addresses": {"receiving": [], "change": []},
            "queued_transactions": {
                "aa" * 32: {"tx": "01000000", "sendWhen": {"txid": "bb" * 32, "confirmations": 12}}
            },
        }
        db = WalletDB(json.dumps(legacy_wallet_json), storage=None, upgrade=True)
        self.assertIn("aa" * 32, db.queued_transactions)
        self.assertEqual(db.queued_transactions["aa" * 32]["sendWhen"]["confirmations"], 12)


if __name__ == '__main__':
    unittest.main()
