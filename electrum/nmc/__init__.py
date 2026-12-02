"""Isolated Namecoin extension package for Electrum-NMC.

All Namecoin-specific logic (AuxPoW, name operations, RPC commands, coin selection
guards, network protocol 1.4.3/1.6 hooks, network constants, and chains data) lives
under `electrum/nmc/` so upstream `spesmilo/electrum` merges stay minimal and clean.
"""

NMC_FORK_NAME = "Electrum-NMC"
NAME_LOCKED_VALUE = 1_000_000  # 0.01 NMC locked in every name UTXO
