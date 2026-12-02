"""Namecoin network definitions and chain data loaders."""

import copy
import json
import os
from typing import Mapping, Optional, Sequence, Tuple

from ..util import classproperty, inv_dict


def read_nmc_json(relpath: str, default=None):
    path = os.path.join(os.path.dirname(__file__), relpath)
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.loads(f.read())
    except Exception:
        if default is None:
            raise
        return default


GIT_REPO_URL = "https://github.com/relux-works/electrum-nmc"
GIT_REPO_ISSUES_URL = "https://github.com/relux-works/electrum-nmc/issues"
RELEASE_NOTES_URL = "https://raw.githubusercontent.com/relux-works/electrum-nmc/main/RELEASE-NOTES"

NMC_DEFAULT_BLOCK_EXPLORER = 'Cyphrs.com'
NMC_MAINNET_BLOCK_EXPLORERS = {
    'Cyphrs.com': ('https://namecoin.cyphrs.com/',
                   {'tx': 'tx/', 'addr': 'address/'}),
    'Namebrow.se (non-libre)': ('https://www.namebrow.se/',
                                {'tx': 'tx/', 'addr': 'address/'}),
    'Namecha.in': ('https://namecha.in/',
                   {'tx': 'tx/', 'addr': 'address/'}),
    'BitInfoCharts.com (no name support)': ('https://bitinfocharts.com/namecoin/',
                                            {'tx': 'tx/', 'addr': 'address/'}),
    'system default': ('blockchain:/',
                       {'tx': 'tx/', 'addr': 'address/'}),
}
NMC_TESTNET_BLOCK_EXPLORERS = {
    'system default': ('blockchain://00000007199508e34a9ff81e6ec0c477a4cccff2a4767a8eee39c11db367b008/',
                       {'tx': 'tx/', 'addr': 'address/'}),
}


class NamecoinNetMixin:
    """Mixin overriding AbstractNet chain-data loaders and Namecoin parameters."""

    AUXPOW_CHAIN_ID: int = 0x0001
    AUXPOW_START_HEIGHT: int = 19200
    NAME_EXPIRATION: int = 36000
    NAME_SEMI_EXPIRATION: int = NAME_EXPIRATION - 2 * 2016
    BIP44_COIN_TYPE: int = 7

    @classmethod
    def max_checkpoint(cls) -> int:
        # Namecoin timewarp hardfork: verifying the chunk after the last checkpoint
        # requires headers from the previous chunk, so expose one fewer checkpoint.
        return max(0, (len(cls.CHECKPOINTS) - 1) * 2016 - 1)

    _cached_default_servers = None

    @classproperty
    def DEFAULT_SERVERS(cls) -> Mapping[str, Mapping[str, str]]:
        if cls._cached_default_servers is None:
            default_file = {} if cls.TESTNET else None
            d = read_nmc_json(os.path.join('chains', cls.NET_NAME, 'servers.json'), default_file)
            for k, v in d.items():
                assert isinstance(v, dict), f'value for {k} not a dict in servers.json'
                assert all(isinstance(v2, str) for v2 in v.values()), f'non-str values for key {k} in servers.json'
            cls._cached_default_servers = d
        return copy.deepcopy(cls._cached_default_servers)

    _cached_fallback_lnnodes = None

    @classproperty
    def FALLBACK_LN_NODES(cls):
        if cls._cached_fallback_lnnodes is None:
            cls._cached_fallback_lnnodes = []
        return cls._cached_fallback_lnnodes

    _cached_checkpoints = None

    @classproperty
    def CHECKPOINTS(cls) -> Sequence[Tuple[str, int]]:
        if cls._cached_checkpoints is None:
            default_file = [] if cls.TESTNET else None
            cls._cached_checkpoints = read_nmc_json(
                os.path.join('chains', cls.NET_NAME, 'checkpoints.json'),
                default_file,
            )
        return cls._cached_checkpoints


def configure_namecoin_networks(constants_mod) -> None:
    """Patch constants module's network classes in-place for Namecoin.

    Keeping the class names BitcoinMainnet/BitcoinTestnet/BitcoinRegtest intact
    preserves 100% compatibility with upstream Electrum imports and tests.
    """
    constants_mod.GIT_REPO_URL = GIT_REPO_URL
    constants_mod.GIT_REPO_ISSUES_URL = GIT_REPO_ISSUES_URL
    constants_mod.RELEASE_NOTES_URL = RELEASE_NOTES_URL
    constants_mod.BIP39_WALLET_FORMATS = read_nmc_json('bip39_wallet_formats.json')

    # Override AbstractNet defaults cleanly
    constants_mod.AbstractNet.AUXPOW_CHAIN_ID = 0x0001
    constants_mod.AbstractNet.AUXPOW_START_HEIGHT = 19200
    constants_mod.AbstractNet.NAME_EXPIRATION = 36000
    constants_mod.AbstractNet.NAME_SEMI_EXPIRATION = 36000 - 2 * 2016
    constants_mod.AbstractNet.max_checkpoint = NamecoinNetMixin.__dict__['max_checkpoint']
    constants_mod.AbstractNet.DEFAULT_SERVERS = NamecoinNetMixin.__dict__['DEFAULT_SERVERS']
    constants_mod.AbstractNet.FALLBACK_LN_NODES = NamecoinNetMixin.__dict__['FALLBACK_LN_NODES']
    constants_mod.AbstractNet.CHECKPOINTS = NamecoinNetMixin.__dict__['CHECKPOINTS']

    # Mainnet (Namecoin)
    m = constants_mod.BitcoinMainnet
    m.TESTNET = False
    m.WIF_PREFIX = 180
    m.ADDRTYPE_P2PKH = 52
    m.ADDRTYPE_P2SH = 13
    m.SEGWIT_HRP = "nc"
    m.BOLT11_HRP = "nc"
    m.GENESIS = "000000000062b72c5e2ceb45fbc8587e807c155b0da735e6483dfba2f0a9c770"
    m.DEFAULT_PORTS = {'t': '50001', 's': '50002'}
    m.BIP44_COIN_TYPE = 7
    m.LN_REALM_BYTE = 0
    m.LN_DNS_SEEDS = []
    m.AUXPOW_CHAIN_ID = 0x0001
    m.AUXPOW_START_HEIGHT = 19200
    m.NAME_EXPIRATION = 36000
    m.NAME_SEMI_EXPIRATION = m.NAME_EXPIRATION - 2 * 2016
    m._cached_default_servers = None
    m._cached_fallback_lnnodes = None
    m._cached_checkpoints = None

    # Testnet (Namecoin)
    t = constants_mod.BitcoinTestnet
    t.TESTNET = True
    t.WIF_PREFIX = 239
    t.ADDRTYPE_P2PKH = 111
    t.ADDRTYPE_P2SH = 196
    t.SEGWIT_HRP = "tn"
    t.BOLT11_HRP = "tn"
    t.GENESIS = "00000007199508e34a9ff81e6ec0c477a4cccff2a4767a8eee39c11db367b008"
    t.DEFAULT_PORTS = {'t': '51001', 's': '51002'}
    t.BIP44_COIN_TYPE = 1
    t.LN_DNS_SEEDS = []
    t.AUXPOW_CHAIN_ID = 0x0001
    t.AUXPOW_START_HEIGHT = 0
    t.NAME_EXPIRATION = 36000
    t.NAME_SEMI_EXPIRATION = t.NAME_EXPIRATION - 2 * 2016
    t._cached_default_servers = None
    t._cached_fallback_lnnodes = None
    t._cached_checkpoints = None

    # Regtest (Namecoin)
    r = constants_mod.BitcoinRegtest
    r.SEGWIT_HRP = "ncrt"
    r.BOLT11_HRP = "ncrt"
    r.GENESIS = "0f9188f13cb7b2c71f2a335e3a4fc328bf5beb436012afca590b1a11466e2206"
    r.DEFAULT_PORTS = {'t': '51001', 's': '51002'}
    r.AUXPOW_CHAIN_ID = 0x0001
    r.AUXPOW_START_HEIGHT = 0
    r.NAME_EXPIRATION = 30
    r.NAME_SEMI_EXPIRATION = r.NAME_EXPIRATION - 2 * 2
    r._cached_default_servers = None
    r._cached_fallback_lnnodes = None
    r._cached_checkpoints = None

    # Clear cached properties on secondary subclasses if present
    for cls_name in ('BitcoinTestnet4', 'BitcoinSimnet', 'BitcoinSignet', 'BitcoinMutinynet'):
        sub = getattr(constants_mod, cls_name, None)
        if sub is not None:
            sub._cached_default_servers = None
            sub._cached_fallback_lnnodes = None
            sub._cached_checkpoints = None
