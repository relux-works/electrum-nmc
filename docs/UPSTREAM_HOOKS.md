# Upstream Electrum Hook Registry

Base upstream Electrum ref: `upstream-electrum` (`spesmilo/electrum 4.8.4`).

- **Isolated overlay files** (`electrum/nmc/`, `electrum/gui/qt/nmc/`, `tests/`, `infra/`, `scripts/`, `docs/`, `.github/`, `contrib/osx/`): **66**
- **Modified upstream files:** **23** (CI budget ≤ 25)
- **Changed upstream code lines (excluding hook markers):** **+340 / -123 (463 lines)** (CI budget ≤ 550)

| Upstream File | Diff (+/- code lines) | Hook IDs |
| :--- | :---: | :--- |
| `electrum/wallet.py` | `+54/-22` | `sweep_scripthash_match`, `sweep_preserve_names`, `wallet_delta_display_in`, `wallet_delta_display_out`, `get_addr_balance_kwargs`, `spendable_coins_protect_names`, `default_name_tx_label`, `avoid_queued_change_reuse`, `validate_nmc_outputs_and_base_tx`, `segwit_name_witness_utxo`, `wallet_name_salt` |
| `electrum/transaction.py` | `+65/-3` | `txout_name_op_cache`, `txout_name_methods`, `txout_to_json_name_op`, `txin_name_methods`, `strip_name_script_type`, `strip_name_script_addr`, `tx_display_totals`, `partial_txin_to_json`, `partial_txin_scriptpubkey`, `nmc_sighash_scriptcode`, `partial_txin_to_json`, `nmc_tx_version` |
| `electrum/interface.py` | `+41/-17` | `auxpow_get_header_cache`, `auxpow_get_header_rpc`, `auxpow_get_headers_rpc`, `auxpow_tip_header`, `client_name`, `interface_name_value_proof`, `nmc_broadcast_errors` |
| `electrum/address_synchronizer.py` | `+44/-13` | `txin_value_display`, `queue_transaction`, `history_name_delta`, `addr_outputs_scriptpubkey`, `balance_hide_name_locked`, `balance_utxo_v`, `utxos_cache_key`, `filter_nmc_utxo` |
| `electrum/blockchain.py` | `+36/-21` | `auxpow_header_hooks`, `auxpow_pow_hash`, `auxpow_disk_check`, `auxpow_fork_disk_check`, `auxpow_init_headers_len`, `auxpow_verify_header`, `auxpow_verify_chunk`, `nmc_timewarp_target`, `auxpow_can_connect`, `auxpow_connect_chunk`, `nmc_checkpoint_margin` |
| `electrum/util.py` | `+10/-13` | `base_units`, `user_dir`, `block_explorers` |
| `electrum/exchange_rate.py` | `+6/-14` | `coingecko_nmc_spot`, `coingecko_nmc_history`, `filter_nmc_exchanges` |
| `electrum/commands.py` | `+16/-1` | `commands_mixin` |
| `electrum/gui/qt/main_window.py` | `+11/-3` | `main_window_mixin`, `main_window_nmc_tabs`, `main_window_icon`, `update_queued_on_block`, `app_name_title`, `status_bar_name_count`, `update_tabs_uno_list`, `freeze_update_uno_list` |
| `electrum/gui/qt/transaction_dialog.py` | `+12/-2` | `tx_dialog_input_display_val`, `tx_dialog_output_name_op`, `tx_dialog_name_fee`, `tx_dialog_name_fee_widget` |
| `electrum/keystore.py` | `+9/-0` | `keystore_name_salt`, `software_keystore_name_salt` |
| `electrum/daemon.py` | `+6/-1` | `daemon_import_nmc_err`, `rpc_name_not_resolvable` |
| `electrum/network.py` | `+7/-0` | `network_name_value_proof` |
| `electrum/gui/qt/__init__.py` | `+3/-3` | `qt_app_icon`, `qt_tray_tooltip`, `qt_tray_exit` |
| `electrum/gui/qt/utxo_list.py` | `+3/-3` | `utxo_list_display_value`, `utxo_list_coincontrol_display` |
| `electrum/fee_policy.py` | `+3/-2` | `nmc_relay_feerates` |
| `electrum/simple_config.py` | `+2/-2` | `auxpow_msg_size`, `default_block_explorer` |
| `electrum/constants.py` | `+3/-0` | `constants_configure` |
| `electrum/gui/qt/util.py` | `+3/-0` | `nmc_icon_path` |
| `electrum/wallet_db.py` | `+3/-0` | `legacy_338_name_value_migration`, `queued_transactions_db` |
| `electrum/bip21.py` | `+1/-1` | `uri_scheme` |
| `electrum/gui/qt/address_list.py` | `+1/-1` | `address_list_hide_expired` |
| `electrum/gui/qt/confirm_tx_dialog.py` | `+1/-1` | `confirm_tx_output_value_display` |
