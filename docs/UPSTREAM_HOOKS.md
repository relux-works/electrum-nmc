# Upstream Electrum Hook Registry

Base upstream Electrum ref: `upstream-electrum` (`spesmilo/electrum 4.8.4`).

- **Isolated overlay files** (`electrum/nmc/`, `electrum/gui/qt/nmc/`, `tests/`, `infra/`, `scripts/`, `docs/`, `.github/`, `contrib/osx/`): **71**
- **Modified upstream files:** **27** (CI budget ≤ 28)
- **Changed upstream code lines (excluding hook markers):** **+345 / -194 (539 lines)** (CI budget ≤ 550)

| Upstream File | Diff (+/- code lines) | Hook IDs |
| :--- | :---: | :--- |
| `electrum/wallet.py` | `+86/-48` | `sweep_scripthash_match`, `sweep_preserve_names`, `disable_lightning`, `wallet_delta_display_in`, `wallet_delta_display_out`, `get_addr_balance_kwargs`, `spendable_coins_protect_names`, `hide_expired_balance`, `hide_expired_piechart`, `default_name_tx_label`, `no_batch_name_tx`, `avoid_queued_change_reuse`, `validate_nmc_outputs_and_base_tx`, `sweep_drop_dust_remainder`, `enforce_nmc_tx_version_and_lock`, `rbf_check_before_strip`, `rbf_coinchooser_preserve_names`, `rbf_dec_change_protect_names`, `rbf_protect_name_output`, `nmc_can_rbf_tx`, `cpfp_skip_names`, `dscancel_check_before_strip`, `segwit_name_witness_utxo`, `wallet_name_salt`, `disable_lnworker_init` |
| `electrum/blockchain.py` | `+29/-32` | `auxpow_header_hooks`, `auxpow_pow_hash`, `auxpow_disk_check`, `auxpow_fork_disk_check`, `auxpow_init_headers_len`, `auxpow_verify_header`, `auxpow_verify_chunk`, `auxpow_save_chunk_cp`, `nmc_timewarp_target`, `auxpow_can_connect`, `auxpow_connect_chunk`, `nmc_checkpoint_margin` |
| `electrum/address_synchronizer.py` | `+44/-13` | `txin_value_display`, `queue_transaction`, `history_name_delta`, `addr_outputs_scriptpubkey`, `balance_hide_name_locked`, `balance_utxo_v`, `utxos_cache_key`, `filter_nmc_utxo` |
| `electrum/interface.py` | `+31/-24` | `auxpow_get_header_cache`, `auxpow_get_header_rpc`, `auxpow_get_headers_rpc`, `cap_protocol_for_auxpow_electrumx`, `auxpow_tip_header`, `client_name`, `interface_name_value_proof`, `donation_namecoin_prefix`, `nmc_broadcast_errors` |
| `electrum/transaction.py` | `+25/-6` | `tx_mixins`, `txout_to_json_name_op`, `txin_mixin`, `strip_name_script_type`, `strip_name_script_addr`, `tx_mixin`, `partial_txin_to_json`, `partial_txin_scriptpubkey`, `nmc_sighash_scriptcode`, `partial_txin_to_json`, `nmc_tx_version` |
| `electrum/gui/qt/main_window.py` | `+16/-13` | `main_window_mixin`, `main_window_nmc_tabs`, `main_window_icon`, `disable_btc_auto_update_check`, `disable_btc_auto_update_check`, `app_name_title`, `official_website_nmc`, `donate_namecoin_uri`, `nmc_update_check`, `status_bar_name_count`, `update_tabs_uno_list`, `freeze_update_uno_list`, `gui_sweep_preserve_names` |
| `electrum/util.py` | `+13/-16` | `base_units`, `user_dir`, `nmc_ui_unit_names`, `block_explorers` |
| `electrum/exchange_rate.py` | `+7/-15` | `nmc_spot_identity`, `coingecko_nmc_spot`, `coingecko_nmc_history`, `filter_nmc_exchanges` |
| `electrum/commands.py` | `+16/-1` | `commands_mixin` |
| `electrum/gui/qt/transaction_dialog.py` | `+12/-2` | `tx_dialog_input_display_val`, `tx_dialog_output_name_op`, `tx_dialog_name_fee`, `tx_dialog_name_fee_widget` |
| `electrum/daemon.py` | `+10/-1` | `daemon_import_nmc_err`, `rpc_name_not_resolvable`, `daemon_queued_tx_callback`, `daemon_unregister_callbacks` |
| `electrum/fee_policy.py` | `+6/-5` | `nmc_static_feerates`, `nmc_relay_feerates`, `nmc_default_feerate` |
| `electrum/keystore.py` | `+10/-0` | `keystore_name_salt`, `software_keystore_name_salt`, `disable_lightning_xprv` |
| `electrum/gui/qt/confirm_tx_dialog.py` | `+6/-2` | `confirm_tx_output_value_display`, `confirm_tx_nmc_text`, `confirm_tx_name_reg_fee` |
| `electrum/gui/qt/utxo_list.py` | `+4/-4` | `utxo_list_exclude_names`, `utxo_list_display_value`, `utxo_list_coincontrol_display` |
| `electrum/network.py` | `+8/-0` | `disable_ln_gossip`, `network_name_value_proof` |
| `electrum/gui/qt/__init__.py` | `+3/-3` | `qt_app_icon`, `qt_tray_tooltip`, `qt_tray_exit` |
| `electrum/gui/qt/address_list.py` | `+2/-2` | `address_list_hide_expired`, `address_list_refresh_hide_expired` |
| `electrum/simple_config.py` | `+2/-2` | `auxpow_msg_size`, `default_block_explorer` |
| `electrum/constants.py` | `+3/-0` | `constants_configure` |
| `electrum/gui/qml/qetxfinalizer.py` | `+2/-1` | `qml_sweep_preserve_names` |
| `electrum/gui/qt/util.py` | `+3/-0` | `nmc_icon_path` |
| `electrum/wallet_db.py` | `+3/-0` | `legacy_338_name_value_migration`, `queued_transactions_db` |
| `electrum/bip21.py` | `+1/-1` | `uri_scheme` |
| `electrum/plugins/keepkey/keepkey.py` | `+1/-1` | `hw_coin_name` |
| `electrum/plugins/safe_t/safe_t.py` | `+1/-1` | `hw_coin_name` |
| `electrum/plugins/trezor/trezor.py` | `+1/-1` | `hw_coin_name` |
