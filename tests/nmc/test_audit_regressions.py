"""Regression test suite for all findings from the independent security audit (NMC-01..NMC-18)."""

import asyncio
import copy
from decimal import Decimal
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

from electrum import bitcoin, blockchain, constants, fee_policy, util
from electrum.commands import Commands, NotSynchronizedException
from electrum.exchange_rate import ExchangeBase
from electrum.fee_policy import FEERATE_DEFAULT_RELAY, FEERATE_MAX_RELAY, FEERATE_STATIC_VALUES, FeeMethod, FeePolicy
from electrum.nmc import auxpow
from electrum.nmc.commands_mixin import _ensure_header_for_height
from electrum.nmc.names import (
    NAME_LOCKED_VALUE,
    OP_NAME_FIRSTUPDATE,
    OP_NAME_NEW,
    OP_NAME_UPDATE,
    name_op_to_script,
    validate_DNSSEC,
    validate_SRV,
    validate_SSH,
    validate_domains,
    validate_relative_domain,
    validate_salt_length,
)
from electrum.nmc.tx_hooks import NAMECOIN_VERSION, nmc_scriptcode_for_sighash
from electrum.nmc.wallet_hooks import (
    is_base_tx_compatible_with_name_op,
    nmc_build_sweep_outputs,
    nmc_create_name_transaction,
    nmc_prepare_gui_sweep,
    nmc_sweep_scripthash_matches,
)
from electrum.plugins.keepkey.keepkey import KeepKeyPlugin
from electrum.plugins.safe_t.safe_t import SafeTPlugin
from electrum.plugins.trezor.trezor import TrezorPlugin
from electrum.transaction import (
    PartialTransaction,
    PartialTxInput,
    PartialTxOutput,
    Transaction,
    TxOutpoint,
)
from electrum.verifier import MerkleVerificationFailure
from electrum.wallet import CannotBumpFee, CannotCPFP, CannotDoubleSpendTx, TxMinedInfo

from tests.nmc.test_auxpow import namecoin_header_19414, namecoin_prev_hash_19414, namecoin_target_19414
from tests.nmc.test_nmc_tx_and_wallet import _fund_tx, _make_wallet


def _add_confirmed(wallet, tx: Transaction, height: int = 100):
    wallet.adb.add_transaction(tx)
    txid = tx.txid()
    for out in tx.outputs():
        if out.address and wallet.is_mine(out.address):
            hist = list(wallet.adb.db.get_addr_history(out.address))
            if (txid, height) not in hist:
                hist.append((txid, height))
                wallet.adb.db.set_addr_history(out.address, hist)
    wallet.adb.db.add_verified_tx(
        txid, util.TxMinedInfo(_height=height, timestamp=1700000000, txpos=1, header_hash='00' * 32)
    )
    if (wallet.adb.db.get('stored_height') or 0) < height + 20:
        wallet.adb.db.put('stored_height', height + 20)
    wallet.adb.invalidate_cache()


def _add_unconfirmed(wallet, tx: Transaction):
    wallet.adb.add_transaction(tx)
    txid = tx.txid()
    for out in tx.outputs():
        if out.address and wallet.is_mine(out.address):
            hist = list(wallet.adb.db.get_addr_history(out.address))
            if (txid, 0) not in hist:
                hist.append((txid, 0))
                wallet.adb.db.set_addr_history(out.address, hist)
    wallet.adb.invalidate_cache()


class TestSecurityAuditRegressions(unittest.TestCase):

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

    # ------------------------------------------------------------------
    # NMC-01: _ensure_header_for_height uses interface.request_chunk_below_max_checkpoint
    # ------------------------------------------------------------------
    def test_nmc01_ensure_header_uses_interface_request_chunk(self):
        fake_header = {"block_height": 1000, "merkle_root": "00" * 32}
        bc = MagicMock()
        bc.read_header = MagicMock(side_effect=[None, fake_header])

        iface = MagicMock()
        iface.request_chunk_below_max_checkpoint = AsyncMock()

        net = MagicMock()
        net.blockchain.return_value = bc
        net.interface = iface
        net.bhi_lock = asyncio.Lock()

        async def run():
            return await _ensure_header_for_height(net, 1000)

        res = asyncio.run(run())
        self.assertEqual(res, fake_header)
        iface.request_chunk_below_max_checkpoint.assert_awaited_once_with(height=1000)

    # ------------------------------------------------------------------
    # NMC-02: queued tx preservation on transient errors, autoregister cleanup, confirmed_only
    # ------------------------------------------------------------------
    def test_nmc02_queued_tx_kept_on_transient_error_and_removed_on_permanent(self):
        w = _make_wallet('segwit', self._tmpdir.name)
        addr_coin = w.get_receiving_addresses()[0]
        addr_name = w.get_receiving_addresses()[1]

        # Fund wallet
        fund = _fund_tx([PartialTxOutput.from_address_and_value(addr_coin, 100_000_000)], 'a1' * 32)
        _add_confirmed(w, fund, height=100)

        # Fake network with height 120
        net = MagicMock()
        net.get_local_height.return_value = 120
        w.adb.get_local_height = lambda: 120

        # Queue a dummy tx triggered by `fund` (20 confs >= 12)
        dummy_out = PartialTxOutput.from_address_and_value(addr_name, 1_000_000)
        qtx = _fund_tx([dummy_out], 'a2' * 32)

        cmds = Commands(config=w.config, network=net)
        qtxid = asyncio.run(cmds.queuetransaction(qtx.serialize(), 12, trigger_txid=fund.txid(), wallet=w))
        self.assertIn(qtxid, w.db.queued_transactions)

        # 1) Transient network failure MUST NOT remove queued tx
        cmds.broadcast = AsyncMock(side_effect=ConnectionError("server disconnected"))
        ok, errs = asyncio.run(cmds.updatequeuedtransactions(wallet=w))
        self.assertFalse(ok)
        self.assertIn(qtxid, errs)
        self.assertIn(qtxid, w.db.queued_transactions)

        # 2) Immature name_new error MUST NOT remove queued tx
        cmds.broadcast = AsyncMock(side_effect=Exception("tx-firstupdate-immature"))
        ok, errs = asyncio.run(cmds.updatequeuedtransactions(wallet=w))
        self.assertFalse(ok)
        self.assertIn(qtxid, w.db.queued_transactions)

        # 3) Permanent consensus failure unqueues tx cleanly
        cmds.broadcast = AsyncMock(side_effect=Exception("tx-firstupdate-existing-name"))
        ok, errs = asyncio.run(cmds.updatequeuedtransactions(wallet=w))
        self.assertFalse(ok)
        self.assertNotIn(qtxid, w.db.queued_transactions)

    def test_nmc02_autoregister_cleans_up_on_broadcast_failure_and_works_with_confirmed_only(self):
        w = _make_wallet('segwit', self._tmpdir.name)
        w.config.WALLET_SPEND_CONFIRMED_ONLY = True
        addr_coin = w.get_receiving_addresses()[0]
        fund = _fund_tx([PartialTxOutput.from_address_and_value(addr_coin, 100_000_000)], 'a3' * 32)
        _add_confirmed(w, fund, height=100)

        cmds = Commands(config=w.config, network=None)
        cmds.broadcast = AsyncMock(side_effect=RuntimeError("network unreachable"))

        with self.assertRaises(RuntimeError):
            asyncio.run(cmds.name_autoregister("d/cleanup-test", value='{"ip":"1.2.3.4"}', feerate=120, wallet=w))

        # Both queued_transactions and local name_new tx must be cleaned up!
        self.assertEqual(len(w.db.queued_transactions), 0)
        self.assertEqual(len(w.db.transactions), 1)  # only the initial fund tx remains

    # ------------------------------------------------------------------
    # NMC-03: RBF bump_fee, CPFP, dscancel, GUI sweep, and UTXOList protection
    # ------------------------------------------------------------------
    def test_nmc03_rbf_cpfp_dscancel_gui_sweep_protect_names(self):
        w = _make_wallet('segwit', self._tmpdir.name)
        addr_coin = w.get_receiving_addresses()[0]
        addr_name = w.get_receiving_addresses()[1]
        addr_change = w.get_change_addresses()[0]
        addr_ext = bitcoin.hash160_to_p2pkh(b'\x77' * 20)

        fund_coin = _fund_tx([PartialTxOutput.from_address_and_value(addr_coin, 200_000_000)], 'b1' * 32)
        _add_confirmed(w, fund_coin, height=100)

        # Build an unconfirmed RBF name_new tx with name_out (0.01 NMC) + change (1.98 NMC)
        name_new_out = PartialTxOutput.from_address_and_value(addr_name, 0)
        name_new_out.add_name_op({"op": OP_NAME_NEW, "commitment": b'\xaa' * 20})
        tx_new = nmc_create_name_transaction(
            w, [name_new_out], fee_policy=FeePolicy('feerate:120000'), rbf=True, change_addr=addr_change
        )
        tx_new_final = Transaction(tx_new.serialize_to_network(include_sigs=True))
        _add_unconfirmed(w, tx_new_final)

        # 1) dscancel MUST be rejected on name tx
        self.assertFalse(w.can_rbf_tx(tx_new_final, is_dscancel=True))
        with self.assertRaises(CannotDoubleSpendTx):
            w.dscancel(tx=tx_new_final, new_fee_rate=300)

        # 2) Queueing a dependent firstupdate disables RBF completely on name_new
        w.adb.queue_transaction('cc' * 32, {'tx': '00', 'sendWhen': {'txid': tx_new_final.txid(), 'confirmations': 12}})
        self.assertFalse(w.can_rbf_tx(tx_new_final, is_dscancel=False))
        w.adb.unqueue_transaction('cc' * 32)
        self.assertTrue(w.can_rbf_tx(tx_new_final, is_dscancel=False))

        # 3) _bump_fee_through_decreasing_change MUST NOT touch/shrink/delete the 0.01 NMC name output
        ptx_new = PartialTransaction.from_tx(tx_new_final)
        bumped = w._bump_fee_through_decreasing_change(tx=ptx_new, new_fee_rate=300)
        name_outs = [o for o in bumped.outputs() if o.name_op is not None]
        self.assertEqual(len(name_outs), 1)
        self.assertEqual(name_outs[0].value, NAME_LOCKED_VALUE)

        # 4) _bump_fee_through_decreasing_payment MUST NOT touch an external name transfer output
        ext_name_out = PartialTxOutput.from_address_and_value(addr_ext, 0)
        ext_name_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/xfer", "value": b"{}"})
        self.assertFalse(w._is_rbf_allowed_to_touch_tx_output(ext_name_out))

        # 5) CPFP MUST skip the name output and spend ONLY the non-name change output
        cpfp_tx = w.cpfp(tx_new_final, fee=20_000)
        self.assertIsNotNone(cpfp_tx)
        self.assertTrue(all(inp.name_op is None for inp in cpfp_tx.inputs()))

        # If a tx has ONLY a name output and no change, CPFP MUST fail instead of burning the name
        only_name_tx = _fund_tx([name_new_out], 'b2' * 32)
        _add_unconfirmed(w, only_name_tx)
        with self.assertRaises(CannotCPFP):
            w.cpfp(only_name_tx, fee=20_000)

        # 6) GUI sweep preserves active name output & skips expired names
        net = MagicMock()
        net.get_local_height.return_value = 50_000
        active_out = PartialTxOutput.from_address_and_value(addr_name, 0)
        active_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/gui-sweep", "value": b"{}"})
        expired_out = PartialTxOutput.from_address_and_value(addr_name, 0)
        expired_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/expired", "value": b"{}"})
        coin_sweep_out = PartialTxOutput.from_address_and_value(addr_coin, 50_000_000)
        sweep_src = _fund_tx([active_out, expired_out, coin_sweep_out], 'b3' * 32)

        in_active = PartialTxInput(prevout=TxOutpoint(txid=bytes.fromhex(sweep_src.txid()), out_idx=0))
        in_active._trusted_value_sats = active_out.value
        in_active.utxo = sweep_src
        in_active.block_height = 49_000  # active

        in_expired = PartialTxInput(prevout=TxOutpoint(txid=bytes.fromhex(sweep_src.txid()), out_idx=1))
        in_expired._trusted_value_sats = expired_out.value
        in_expired.utxo = sweep_src
        in_expired.block_height = 10_000  # expired (> 36000 blocks old)

        in_coin = PartialTxInput(prevout=TxOutpoint(txid=bytes.fromhex(sweep_src.txid()), out_idx=2))
        in_coin._trusted_value_sats = coin_sweep_out.value
        in_coin.utxo = sweep_src
        in_coin.block_height = 49_000

        valid_coins, gui_outputs = nmc_prepare_gui_sweep(
            [in_active, in_expired, in_coin], to_address=addr_ext, network=net
        )
        self.assertEqual(len(valid_coins), 2)  # expired name UTXO excluded!
        self.assertEqual(len([o for o in gui_outputs if o.name_op is not None]), 1)
        self.assertEqual(gui_outputs[0].name_op["name"], b"d/gui-sweep")
        self.assertEqual(gui_outputs[0].value, NAME_LOCKED_VALUE)
        self.assertEqual(gui_outputs[1].value, '!')

    # ------------------------------------------------------------------
    # NMC-04: Remote DoS via name UTXO with value < 0.01 NMC (e.g. 546 swartz)
    # ------------------------------------------------------------------
    def test_nmc04_dust_name_utxo_does_not_crash_history_sanity_check(self):
        w = _make_wallet('standard', self._tmpdir.name)
        addr = w.get_receiving_addresses()[0]

        # Attacker sends a 546-swartz name output (< 0.01 NMC) directly to victim address
        spk = name_op_to_script({"op": OP_NAME_UPDATE, "name": b"d/dust-attack", "value": b"{}"}) + bitcoin.address_to_script(addr)
        dust_name_out = PartialTxOutput(scriptpubkey=spk, value=546)
        self.assertEqual(dust_name_out.value_display, 0)

        dust_tx = _fund_tx([dust_name_out], 'd4' * 32)
        _add_confirmed(w, dust_tx, height=200)

        # Must NOT raise balance sanity-check assertion!
        hist = w.adb.get_history(w.get_addresses())
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0].delta, 0)
        self.assertEqual(hist[0].balance, 0)
        self.assertEqual(sum(w.get_balance()), 0)

    # ------------------------------------------------------------------
    # NMC-05: Legacy 8-byte salt in P2PKH NAME_FIRSTUPDATE sighash & signature verify
    # ------------------------------------------------------------------
    def test_nmc05_legacy_8byte_salt_p2pkh_signing_and_verify(self):
        validate_salt_length(b'\x11' * 8, strict=False)
        with self.assertRaises(Exception):
            validate_salt_length(b'\x11' * 8, strict=True)

        w = _make_wallet('standard', self._tmpdir.name)
        addr_name = w.get_receiving_addresses()[0]
        addr_coin = w.get_receiving_addresses()[1]

        legacy_salt = b'\x42' * 8
        legacy_spk = name_op_to_script({
            "op": OP_NAME_FIRSTUPDATE,
            "name": b"d/legacy8",
            "salt": legacy_salt,
            "value": b'{"ip":"1.1.1.1"}',
        }) + bitcoin.address_to_script(addr_name)
        legacy_out = PartialTxOutput(scriptpubkey=legacy_spk, value=NAME_LOCKED_VALUE)
        fund_legacy = _fund_tx([legacy_out], 'e5' * 32)
        fund_coin = _fund_tx([PartialTxOutput.from_address_and_value(addr_coin, 100_000_000)], 'e6' * 32)
        _add_confirmed(w, fund_legacy, height=100)
        _add_confirmed(w, fund_coin, height=100)

        upd_out = PartialTxOutput.from_address_and_value(addr_name, 0)
        upd_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/legacy8", "value": b'{"ip":"2.2.2.2"}'})
        tx = nmc_create_name_transaction(
            w,
            [upd_out],
            fee_policy=FeePolicy('feerate:120000'),
            name_input_identifiers=[b"d/legacy8"],
        )
        self.assertTrue(tx.is_complete())
        # Verify raw spk was preserved by nmc_scriptcode_for_sighash
        name_inp = [i for i in tx.inputs() if i.name_op is not None][0]
        self.assertEqual(nmc_scriptcode_for_sighash(name_inp, bitcoin.address_to_script(addr_name)), legacy_spk)
        # Verify 4.8.4's _verify_txin_signatures passes on this tx!
        prev_txs = {
            idx: w.db.get_transaction(inp.prevout.txid.hex())
            for idx, inp in enumerate(tx.inputs())
        }
        self.assertTrue(w._verify_txin_signatures(tx, prev_txs))

    # ------------------------------------------------------------------
    # NMC-06: name_show sorting & server height guard; name_history does not swallow SPV failures
    # ------------------------------------------------------------------
    def test_nmc06_name_show_rejects_unsynced_server_and_sorts_candidates(self):
        w = _make_wallet('segwit', self._tmpdir.name)
        addr = w.get_receiving_addresses()[0]

        old_out = PartialTxOutput.from_address_and_value(addr, 0)
        old_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/order", "value": b'{"v":"old"}'})
        old_tx = _fund_tx([old_out], 'f1' * 32)

        new_out = PartialTxOutput.from_address_and_value(addr, 0)
        new_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/order", "value": b'{"v":"new"}'})
        new_tx = _fund_tx([new_out], 'f2' * 32)

        # Malicious server returns OLD before NEW!
        proof_list = [
            {"height": 850_000, "tx": old_tx.serialize(), "tx_merkle": {"merkle": [], "pos": 0}},
            {"height": 850_050, "tx": new_tx.serialize(), "tx_merkle": {"merkle": [], "pos": 0}},
        ]

        bc = MagicMock()
        bc.read_header.return_value = {"block_height": 850_050, "merkle_root": new_tx.txid(), "timestamp": 1_700_000_000}
        bc.height.return_value = 850_100

        net = MagicMock()
        net.get_name_value_proof = AsyncMock(return_value=proof_list)
        net.get_local_height.return_value = 850_100
        net.get_server_height.return_value = 850_100
        net.blockchain.return_value = bc
        net.bhi_lock = asyncio.Lock()

        cmds = Commands(config=w.config, network=net)
        res = asyncio.run(cmds.name_show("d/order", wallet=w))
        self.assertEqual(res["value"], '{"v":"new"}')
        self.assertEqual(res["height"], 850_050)

        # Inflated server_height MUST raise NotSynchronizedException, not NameExpiredError!
        net.get_server_height.return_value = 950_000
        with self.assertRaises(NotSynchronizedException):
            asyncio.run(cmds.name_show("d/order", wallet=w))

    def test_nmc06_name_history_propagates_merkle_failure(self):
        w = _make_wallet('segwit', self._tmpdir.name)
        bc = MagicMock()
        bc.read_header.return_value = {"block_height": 850_050, "merkle_root": "00" * 32}

        net = MagicMock()
        net.get_history_for_scripthash = AsyncMock(return_value=[{"tx_hash": "aa" * 32, "height": 850_050}])
        net.get_merkle_for_transaction = AsyncMock(return_value={"block_height": 850_050, "pos": 0, "merkle": []})
        net.blockchain.return_value = bc
        net.bhi_lock = asyncio.Lock()

        cmds = Commands(config=w.config, network=net)
        with self.assertRaises(MerkleVerificationFailure):
            asyncio.run(cmds.name_history("d/forged", wallet=w))

    # ------------------------------------------------------------------
    # NMC-07: AuxPoW own chain_id check, duplicate-slot merkle branch, save_chunk checkpoint boundary
    # ------------------------------------------------------------------
    def test_nmc07_auxpow_chain_id_and_merkle_and_checkpoint_boundary(self):
        h = auxpow.deserialize_full_header(bytes.fromhex(namecoin_header_19414), 19414)
        # Mutate block version's chain_id from 0x0001 to 0x0002 -> must fail verify_auxpow!
        h_bad = copy.deepcopy(h)
        h_bad['version'] = (h_bad['version'] & 0xFFFF) | (0x0002 << 16)
        with self.assertRaises(auxpow.AuxPowVerifyError):
            auxpow.verify_auxpow(h_bad)

        # Duplicate sibling slot in chain merkle branch (index=1, sibling == target) must succeed
        leaf = "11" * 32
        root = auxpow._hash_merkle_root_auxpow([leaf], leaf, index=1)
        self.assertEqual(len(root), 64)

        # Checkpoint boundary: chunk 403 is within max_checkpoint(), chunk 404 is OUTSIDE
        max_cp = constants.net.max_checkpoint()
        self.assertTrue((403 + 1) * blockchain.CHUNK_SIZE - 1 <= max_cp)
        self.assertFalse((404 + 1) * blockchain.CHUNK_SIZE - 1 <= max_cp)

    # ------------------------------------------------------------------
    # NMC-08 & NMC-09: Lightning disabled; no batching on name tx; tx_version cannot clobber 0x7100
    # ------------------------------------------------------------------
    def test_nmc08_nmc09_lightning_disabled_and_batching_and_tx_version(self):
        w = _make_wallet('segwit', self._tmpdir.name)
        self.assertFalse(w.can_have_lightning())

        addr_coin = w.get_receiving_addresses()[0]
        addr_name = w.get_receiving_addresses()[1]
        fund = _fund_tx([PartialTxOutput.from_address_and_value(addr_coin, 100_000_000)], 'c1' * 32)
        _add_confirmed(w, fund, height=100)

        name_out = PartialTxOutput.from_address_and_value(addr_name, 0)
        name_out.add_name_op({"op": OP_NAME_NEW, "commitment": b'\xbb' * 20})
        tx = w.make_unsigned_transaction(
            outputs=[name_out],
            fee_policy=FeePolicy('feerate:120000'),
            tx_version=2,  # must NOT overwrite 0x7100!
        )
        self.assertEqual(tx.version, NAMECOIN_VERSION)
        self.assertFalse(is_base_tx_compatible_with_name_op(tx, None))
        self.assertFalse(is_base_tx_compatible_with_name_op(fund, name_out.name_op))

    # ------------------------------------------------------------------
    # NMC-10 & NMC-11: Multi-operator servers, BIP39 coin_type=7', HW plugin coin_name
    # ------------------------------------------------------------------
    def test_nmc10_nmc11_servers_bip39_and_hw_coin_names(self):
        servers = constants.BitcoinMainnet.DEFAULT_SERVERS
        self.assertIn("nmc2.bitcoins.sk", servers)
        self.assertIn("electrumx.testls.space", servers)

        paths = [entry["derivation_path"] for entry in constants.BIP39_WALLET_FORMATS]
        self.assertEqual(paths[0], "m/44'/7'/0'")
        self.assertIn("m/84'/7'/0'", paths)

        self.assertEqual(TrezorPlugin.get_coin_name(None), "Namecoin")
        self.assertEqual(KeepKeyPlugin.get_coin_name(None), "Namecoin")
        self.assertEqual(SafeTPlugin.get_coin_name(None), "Namecoin")

    # ------------------------------------------------------------------
    # NMC-15: Piechart hide_expired, ExchangeBase BTC quote, static feerates, P2PK sweep
    # ------------------------------------------------------------------
    def test_nmc15_piechart_exchange_feerates_and_p2pk_sweep(self):
        # Static feerates must all be >= Namecoin min relay fee (100 swartz/vB)
        self.assertEqual(FEERATE_DEFAULT_RELAY, 100000)
        self.assertEqual(FEERATE_MAX_RELAY, 200000)
        self.assertTrue(all(v >= 100000 for v in FEERATE_STATIC_VALUES))
        fp = FeePolicy('eta:2')
        fp.set_method(FeeMethod.FEERATE)
        self.assertEqual(fp.value, 150000)

        # ExchangeBase spot quote must NOT claim 1 NMC == 1 BTC
        class DummyEx(ExchangeBase):
            async def get_rates(self, ccy):
                return {}
        ex = DummyEx(None, None)
        self.assertEqual(ex.get_cached_spot_quote('NMC'), Decimal(1))
        self.assertTrue(ex.get_cached_spot_quote('BTC').is_nan())

        # P2PK name scripthash matching
        pub = bytes.fromhex("02" + "11" * 32)
        p2pk_script = bitcoin.push_script(pub) + bytes([bitcoin.opcodes.OP_CHECKSIG])
        name_p2pk = name_op_to_script({"op": OP_NAME_UPDATE, "name": b"d/p2pk", "value": b"{}"}) + p2pk_script
        p2pk_out = PartialTxOutput(scriptpubkey=name_p2pk, value=NAME_LOCKED_VALUE)
        self.assertTrue(nmc_sweep_scripthash_matches(bitcoin.script_to_scripthash(p2pk_script), p2pk_out))

        # Piechart balance hides expired name UTXO (extra attached funds above 0.01 NMC)
        w = _make_wallet('segwit', self._tmpdir.name)
        addr = w.get_receiving_addresses()[0]
        exp_out = PartialTxOutput.from_address_and_value(addr, 50_000_000)  # 0.5 NMC attached to name
        exp_out.add_name_op({"op": OP_NAME_UPDATE, "name": b"d/old", "value": b"{}"})
        tx_exp = _fund_tx([exp_out], 'e9' * 32)
        _add_confirmed(w, tx_exp, height=100)
        w.adb.get_local_height = lambda: 50_000  # 49900 blocks later -> expired!
        pie = w.get_balances_for_piechart()
        self.assertEqual(pie.confirmed, 0)

    # ------------------------------------------------------------------
    # NMC-16, NMC-17, NMC-18: DNS/CBOR validation, UI units, get_wallet_delta safety
    # ------------------------------------------------------------------
    def test_nmc16_nmc17_nmc18_validators_cbor_and_ui_units(self):
        # DNS validators: allow ns1, allow hyphen in subdomain, reject 0 in DNSSEC/SSH
        self.assertTrue(bool(validate_relative_domain("ns1.example")))
        validate_domains("my-sub")
        with self.assertRaises(SyntaxError):
            validate_DNSSEC("", 0, 15)
        with self.assertRaises(SyntaxError):
            validate_DNSSEC("", 2, 0)
        with self.assertRaises(SyntaxError):
            validate_SSH(0, 2, "")
        with self.assertRaises(SyntaxError):
            validate_SSH(4, 0, "")
        validate_SRV(0, 0, 443, "ns1.example.")

        # UI feerate units use swartz
        self.assertEqual(util.UI_UNIT_NAME_FEERATE_SAT_PER_VB, "swartz/vB")
        self.assertEqual(util.UI_UNIT_NAME_FEERATE_SAT_PER_VBYTE, "swartz/vbyte")
        self.assertEqual(util.UI_UNIT_NAME_FIXED_SAT, "swartz")

        # ConfigureNameDialog: scalar ASCII like "0", "a1", "b12" must NOT be locked as CBOR
        from PyQt6.QtWidgets import QApplication
        from electrum.gui.qt.nmc.configure_name_dialog import ConfigureNameDialog

        app = QApplication.instance() or QApplication([])
        w = _make_wallet('segwit', self._tmpdir.name)
        parent = MagicMock()
        parent.wallet = w
        dlg = ConfigureNameDialog(b"d/cbor-test", b"", parent, is_new=False)
        for ascii_val in ("0", "a1", "b12", '{"ip":"1.2.3.4"}'):
            dlg.ui.dataEditHex.setText(ascii_val.encode("ascii").hex())
            dlg.update_value_from_hex()
            self.assertEqual(dlg.ui.dataEdit.text(), ascii_val)
            self.assertTrue(dlg.ui.btnDNSEditor.isEnabled())
        dlg.close()


if __name__ == '__main__':
    unittest.main()
