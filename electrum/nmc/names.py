#!/usr/bin/env python
#
# Electrum-NMC - lightweight Namecoin client
# Copyright (C) 2018-2026 Namecoin Developers & Relux Works
#
# Permission is hereby granted, free of charge, to any person
# obtaining a copy of this software and associated documentation files
# (the "Software"), to deal in the Software without restriction,
# including without limitation the rights to use, copy, modify, merge,
# publish, distribute, sublicense, and/or sell copies of the Software,
# and to permit persons to whom the Software is furnished to do so,
# subject to the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.

"""Namecoin name script codec, consensus limits, DNS record parser/validator,
and wallet/expiration helpers."""

import base64
import binascii
from copy import deepcopy
from datetime import datetime, timedelta
from enum import Enum
import hashlib
import ipaddress
import json
import os
import re
from typing import Dict, NamedTuple, Optional, Tuple

from .. import constants
from ..bitcoin import COIN, _op_push, b58_address_to_hash160, opcodes, script_to_scripthash
from ..crypto import hash_160
from ..util import BitcoinException, bfh

OP_NAME_NEW = opcodes.OP_1
OP_NAME_FIRSTUPDATE = opcodes.OP_2
OP_NAME_UPDATE = opcodes.OP_3

# Value in swartz (satoshis) locked inside every name output (0.01 NMC).
NAME_LOCKED_VALUE = COIN // 100

V3_ONION_SERVICE_ID_RAW_SIZE = 35
V3_ONION_SERVICE_ID_VERSION_OFFSET = 34
ED25519_PUBLIC_KEY_SIZE = 32
V3_ONION_SERVICE_ID_CHECKSUM_OFFSET = 32

ZERONET_BASE58_ADDRTYPE = 0
I2P_BASE32_LENGTH = 32

_TLD_SET_CACHE: Optional[set] = None


def _get_tld_set() -> set:
    global _TLD_SET_CACHE
    if _TLD_SET_CACHE is None:
        current_directory = os.path.dirname(os.path.abspath(__file__))
        json_file_path = os.path.join(current_directory, 'tld_list.json')
        with open(json_file_path, 'r', encoding='utf-8') as f:
            _TLD_SET_CACHE = set(json.load(f))
    return _TLD_SET_CACHE


def _push_name_data(data: bytes) -> bytes:
    """Push raw byte vector matching Namecoin Core CScript::operator<<(valtype)."""
    return _op_push(len(data)) + data


def split_name_script(decoded):
    from ..transaction import OPPushDataGeneric, match_script_against_template

    if decoded is None:
        return {"name_op": None, "address_scriptPubKey": decoded}

    # name_new TxOuts:
    # NAME_NEW (commitment) 2DROP (Bitcoin TxOut)
    match = [OP_NAME_NEW, OPPushDataGeneric, opcodes.OP_2DROP]
    if match_script_against_template(decoded[:len(match)], match):
        return {
            "name_op": {"op": OP_NAME_NEW, "commitment": decoded[1][1]},
            "address_scriptPubKey": decoded[len(match):],
        }

    # name_firstupdate TxOuts:
    # NAME_FIRSTUPDATE (name) (salt) (value) 2DROP 2DROP (Bitcoin TxOut)
    match = [
        OP_NAME_FIRSTUPDATE,
        OPPushDataGeneric,
        OPPushDataGeneric,
        OPPushDataGeneric,
        opcodes.OP_2DROP,
        opcodes.OP_2DROP,
    ]
    if match_script_against_template(decoded[:len(match)], match):
        return {
            "name_op": {
                "op": OP_NAME_FIRSTUPDATE,
                "name": decoded[1][1],
                "salt": decoded[2][1],
                "value": decoded[3][1],
            },
            "address_scriptPubKey": decoded[len(match):],
        }

    # name_update TxOuts:
    # NAME_UPDATE (name) (value) 2DROP DROP (Bitcoin TxOut)
    match = [
        OP_NAME_UPDATE,
        OPPushDataGeneric,
        OPPushDataGeneric,
        opcodes.OP_2DROP,
        opcodes.OP_DROP,
    ]
    if match_script_against_template(decoded[:len(match)], match):
        return {
            "name_op": {
                "op": OP_NAME_UPDATE,
                "name": decoded[1][1],
                "value": decoded[2][1],
            },
            "address_scriptPubKey": decoded[len(match):],
        }

    return {"name_op": None, "address_scriptPubKey": decoded}


def get_name_op_from_output_script(_bytes: bytes) -> Optional[dict]:
    from ..transaction import MalformedBitcoinScript, script_GetOp

    try:
        decoded = list(script_GetOp(_bytes))
    except MalformedBitcoinScript:
        decoded = None
    return split_name_script(decoded)["name_op"]


def strip_name_script_bytes(script: bytes) -> bytes:
    """Return the underlying address scriptPubKey with any leading Namecoin op stripped."""
    from ..transaction import MalformedBitcoinScript, script_GetOp

    try:
        decoded = list(script_GetOp(script))
    except MalformedBitcoinScript:
        return script
    parsed = split_name_script(decoded)
    name_op = parsed["name_op"]
    if name_op is None:
        return script
    prefix_ops = len(decoded) - len(parsed["address_scriptPubKey"])
    if prefix_ops <= 0 or prefix_ops > len(decoded):
        return script
    cut = decoded[prefix_ops - 1][2]
    return script[cut:]


def name_op_to_script(name_op: Optional[dict]) -> bytes:
    """Serialize a name_op dict into its consensus script prefix (bytes)."""
    if name_op is None:
        return b''
    if name_op["op"] == OP_NAME_NEW:
        validate_new_length(name_op)
        return (
            bytes([OP_NAME_NEW])
            + _push_name_data(name_op["commitment"])
            + bytes([opcodes.OP_2DROP])
        )
    if name_op["op"] == OP_NAME_FIRSTUPDATE:
        validate_firstupdate_length(name_op)
        return (
            bytes([OP_NAME_FIRSTUPDATE])
            + _push_name_data(name_op["name"])
            + _push_name_data(name_op["salt"])
            + _push_name_data(name_op["value"])
            + bytes([opcodes.OP_2DROP, opcodes.OP_2DROP])
        )
    if name_op["op"] == OP_NAME_UPDATE:
        validate_update_length(name_op)
        return (
            bytes([OP_NAME_UPDATE])
            + _push_name_data(name_op["name"])
            + _push_name_data(name_op["value"])
            + bytes([opcodes.OP_2DROP, opcodes.OP_DROP])
        )
    raise BitcoinException(f'unknown name op: {name_op}')


def validate_new_length(name_op):
    validate_commitment_length(name_op["commitment"])


def validate_firstupdate_length(name_op):
    validate_salt_length(name_op["salt"])
    validate_anyupdate_length(name_op)


def validate_update_length(name_op):
    validate_anyupdate_length(name_op)


def validate_anyupdate_length(name_op):
    validate_identifier_length(name_op["name"])
    validate_value_length(name_op["value"])


def validate_commitment_length(commitment: bytes):
    commitment_length_requirement = 20
    commitment_length = len(commitment)
    if commitment_length != commitment_length_requirement:
        raise BitcoinException(
            f'commitment length {commitment_length} is not equal to requirement of {commitment_length_requirement}'
        )


def validate_salt_length(salt: bytes, *, strict: bool = False):
    """Validate Namecoin NAME_FIRSTUPDATE salt length.

    Namecoin Core consensus permits 0 <= len(salt) <= 20 (legacy clients often used
    8-byte salts). Pass strict=True only when enforcing 20-byte salts on new creations.
    """
    salt_length = len(salt)
    if strict:
        if salt_length != 20:
            raise BitcoinException(
                f'salt length {salt_length} is not equal to requirement of 20'
            )
    elif salt_length > 20:
        raise BitcoinException(
            f'salt length {salt_length} exceeds limit of 20'
        )


def validate_identifier_length(identifier: bytes):
    identifier_length_limit = 255
    identifier_length = len(identifier)
    if identifier_length > identifier_length_limit:
        raise BitcoinException(
            f'identifier length {identifier_length} exceeds limit of {identifier_length_limit}'
        )


def validate_value_length(value: bytes):
    value_length_limit = 520
    value_length = len(value)
    if value_length > value_length_limit:
        raise BitcoinException(
            f'value length {value_length} exceeds limit of {value_length_limit}'
        )


def validate_A_record(address: str, address_type: str) -> None:
    if address_type == 'IPv4':
        return validate_ipv4_address(address)
    if address_type == 'IPv6':
        return validate_ipv6_address(address)
    if address_type == 'Tor':
        return validate_onion_address(address)
    if address_type == 'I2P':
        return validate_i2p_address(address)
    if address_type == 'ZeroNet':
        return validate_zeronet_address(address)
    if address_type == 'Freenet':
        return validate_freenet_address(address)


def validate_onion_address(address: str) -> None:
    if address != address.lower():
        raise ValueError("Invalid onion address: must be in lowercase")
    if not address.endswith(".onion"):
        raise ValueError("Invalid onion address: missing .onion suffix")
    address = address[:-len('.onion')]
    try:
        decoded_service_id = base64.b32decode(address.encode(), casefold=True)
        if len(decoded_service_id) != V3_ONION_SERVICE_ID_RAW_SIZE:
            raise ValueError("Invalid service ID length")
        version_byte = decoded_service_id[V3_ONION_SERVICE_ID_VERSION_OFFSET]
        if version_byte > 0x03:
            raise ValueError(
                f"This is a v{version_byte} onion service, which is newer than the v3 onion services "
                "that Electrum-NMC knows how to validate. Please verify that this is what you really meant to enter."
            )
        if version_byte < 0x03:
            raise ValueError(f"Obsolete v{version_byte} onion service")
        public_key = bytearray(decoded_service_id[:ED25519_PUBLIC_KEY_SIZE])
        truncated_checksum = calc_onion_truncated_checksum(public_key)
        if (
            truncated_checksum[0] != decoded_service_id[V3_ONION_SERVICE_ID_CHECKSUM_OFFSET]
            or truncated_checksum[1] != decoded_service_id[V3_ONION_SERVICE_ID_CHECKSUM_OFFSET + 1]
        ):
            raise ValueError("Invalid checksum")
    except Exception as e:
        raise ValueError(f"Invalid onion address: {e}")


def calc_onion_truncated_checksum(public_key: bytearray) -> bytearray:
    hasher = hashlib.sha3_256()
    hasher.update(b".onion checksum")
    hasher.update(public_key)
    hasher.update(bytes([0x03]))
    return bytearray(hasher.digest())[:2]


def validate_ipv4_address(address: str) -> None:
    try:
        ipaddress.IPv4Address(address)
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError) as e:
        raise ValueError(f"Invalid IPv4 address: {e}")


def validate_ipv6_address(address: str) -> None:
    try:
        ip = ipaddress.IPv6Address(address)
        if address != ip.compressed:
            raise ValueError("IPv6 address should be in compressed form")
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError) as e:
        raise ValueError(f"Invalid IPv6 address: {e}")


def validate_i2p_address(address: str) -> None:
    try:
        if address.startswith('.') or address.startswith('-'):
            raise ValueError("Address cannot start with '.' or '-'")
        elif '..' in address:
            raise ValueError("Address must not contain '..'")
        elif '.-' in address or '-.' in address:
            raise ValueError("Sequence '.-' or '-.' is not allowed")
        elif re.search(r'(?<!xn)--(?!-)', address):
            raise ValueError("Sequence '--' is not allowed except in 'xn--'")
        elif not address.endswith('.b32.i2p'):
            raise ValueError("Address doesn't end with '.b32.i2p'")
        if len(address) > 67:
            raise ValueError("Address length exceeds 67 characters")
        address = address[:-len('.b32.i2p')]
        if address.startswith('xn--'):
            address = address[4:]
        if not re.match(r'^[a-z0-9.-]+$', address.lower()):
            raise ValueError("Invalid characters in the address")
        padding_needed = (8 - len(address) % 8) % 8
        decoded = base64.b32decode(address + '=' * padding_needed, casefold=True)
        if len(decoded) != I2P_BASE32_LENGTH:
            raise ValueError("Invalid length for base32 hash")
    except Exception as e:
        raise ValueError(f"Invalid I2P address: {e}")


def validate_freenet_address(address: str) -> None:
    try:
        freenet_parts = address.split('@')
        if len(freenet_parts) != 2:
            raise ValueError("Invalid Freenet address format")
        freenet_key = freenet_parts[0]
        if freenet_key not in ('USK', 'SSK', 'KSK', 'CHK'):
            raise ValueError(f"Freenet Key: {freenet_key} is not valid three-letter word")
        data_parts = freenet_parts[1].split(',')
        if len(data_parts) != 3:
            raise ValueError("Invalid Freenet address format")
        public_key_hash, _, _ = data_parts
        padding = '=' * ((4 - (len(public_key_hash) % 4)) % 4)
        base64.b64decode(public_key_hash + padding)
    except Exception as e:
        raise ValueError(f"{e}")


def validate_zeronet_address(address: str) -> None:
    try:
        addrtype, _ = b58_address_to_hash160(address)
    except Exception as e:
        raise ValueError(f"Invalid zeronet address: {e}")
    if addrtype != ZERONET_BASE58_ADDRTYPE:
        raise ValueError("Invalid address type.")


def validate_relative_domain(value: str, /, *, rfc_1034: bool = False, rfc_2782: bool = False):
    if not value:
        return False
    try:
        return not re.search(r"\s", value) and re.match(
            rf"^(?:[a-zA-Z0-9{'_' if rfc_2782 else ''}]"
            + r"(?:[a-zA-Z0-9-_]{0,61}[A-Za-z0-9])?\.)"
            + r"+[A-Za-z0-9](?:[A-Za-z0-9-_]{0,61}[A-Za-z0-9])?"
            + (r"\.$" if rfc_1034 else r"$"),
            value.encode("idna").decode("utf-8"),
            re.IGNORECASE,
        )
    except UnicodeError:
        return False


def validate_domains(domain: str) -> None:
    if domain.endswith('.'):
        relative_domain = domain[:-1]
        if not validate_relative_domain(relative_domain):
            raise ValueError(f'Invalid domain: {domain}')
    else:
        labels = domain.split('.')
        if len(labels) == 1:
            subdomain = labels[0]
            if len(subdomain) > 63:
                raise ValueError(f'Subdomain exceeds 63 characters: {subdomain}')
            if not re.match(r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$', subdomain):
                raise ValueError(f'Subdomain contains invalid characters: {subdomain}')
        else:
            if not validate_relative_domain(domain):
                raise ValueError(f'Invalid domain: {domain}')
            try:
                tld_set = _get_tld_set()
            except Exception as e:
                raise ValueError(f"Unable to read the TLD list: {e}")
            tld = labels[-1].lower()
            if tld_set and (tld.upper() in tld_set or tld == "bit"):
                raise ValueError(f'Recognized TLD which might indicate an invalid domain: {domain}')


def _validate_base64(value: str) -> None:
    binascii.a2b_base64(value, strict_mode=True)


def validate_DNSSEC(Hash: str, HashType: int, Algorithm: int) -> None:
    try:
        if Hash:
            _validate_base64(Hash)
        if HashType is not None:
            if HashType == 1:
                raise Exception("Warning: Insecure hash algorithm SHA-1 (HashType 1)")
            elif HashType == 2:
                pass
            else:
                raise Exception(f"Warning: Unknown hash algorithm {HashType}")
        if Algorithm is not None:
            if Algorithm in (15, 16):
                pass
            elif Algorithm in (1, 3, 5, 6, 7, 8, 10, 13, 14):
                raise Exception(f"Warning: Insecure signature algorithm {Algorithm}.")
            else:
                raise Exception(f"Warning: Algorithm {Algorithm} is unsupported.")
    except Exception as e:
        raise SyntaxError(f"{e}")


def validate_TLS(Public_Key: str) -> None:
    _validate_base64(Public_Key)


def validate_IMPORT(namecoin_name: str) -> None:
    if namecoin_name:
        if namecoin_name.startswith("dd/"):
            namecoin_name = namecoin_name.replace("dd/", "d/", 1)
        identifier = name_from_str(namecoin_name, Encoding.ASCII)
        name_identifier = format_name_identifier_split(identifier)
        if name_identifier.category == 'Domain':
            return
        raise ValueError("Invalid Namecoin Name")


def validate_SSH(Algorithm: int, FingerprintType: int, Fingerprint: str) -> None:
    try:
        if Fingerprint:
            _validate_base64(Fingerprint)
        if FingerprintType is not None:
            if FingerprintType == 1:
                raise Exception("Warning: Insecure hash algorithm SHA-1 (HashType 1)")
            elif FingerprintType == 2:
                pass
            else:
                raise Exception(f"Warning: Unknown hash algorithm {FingerprintType}")
        if Algorithm is not None:
            if Algorithm in (4, 6):
                pass
            elif Algorithm in (1, 2, 3):
                raise Exception(f"Warning: Insecure signature algorithm {Algorithm}.")
            else:
                raise Exception(f"Warning: Algorithm {Algorithm} is unsupported.")
    except Exception as e:
        raise SyntaxError(f"{e}")


def validate_SRV(Priority: int, Weight: int, Port: int, Host: str) -> None:
    try:
        if Priority is not None:
            if Priority < 0:
                raise Exception("Priority must be a non-negative integer.")
            if Priority > 0xFFFF:
                raise Exception("Priority must be less than or equal to 65535.")
        if Weight is not None:
            if Weight < 0:
                raise Exception("Weight must be a non-negative integer.")
            if Weight > 0xFFFF:
                raise Exception("Weight must be less than or equal to 65535.")
        if Port is not None:
            if Port < 0:
                raise Exception("Port must be a non-negative integer.")
            if Port >= 0x10000:
                raise Exception("Port must be less than 65536.")
        if Host:
            validate_domains(Host)
    except Exception as e:
        raise SyntaxError(f"{e}")


def build_name_new(
    identifier: bytes,
    salt: Optional[bytes] = None,
    address: Optional[str] = None,
    password: Optional[str] = None,
    wallet=None,
) -> Tuple[dict, bytes]:
    validate_identifier_length(identifier)
    if address is not None and wallet is not None:
        salt = wallet.name_salt(identifier, address, password)
    if salt is None:
        salt = os.urandom(20)
    commitment = build_name_commitment(identifier, salt)
    return {"op": OP_NAME_NEW, "commitment": commitment}, salt


def build_name_commitment(identifier: bytes, salt: bytes) -> bytes:
    return hash_160(salt + identifier)


def name_identifier_to_scripthash(identifier: bytes) -> str:
    name_op = {"op": OP_NAME_UPDATE, "name": identifier, "value": b''}
    script = name_op_to_script(name_op) + bytes([opcodes.OP_RETURN])
    return script_to_scripthash(script)


class Encoding(Enum):
    ASCII = "ascii"
    UTF8 = "utf8"
    HEX = "hex"


def name_to_str(data: bytes, enc: Encoding) -> str:
    if enc == Encoding.ASCII:
        result = data.decode("ascii")
        for c in result:
            if ord(c) < 0x20:
                raise UnicodeDecodeError(
                    'ascii', data, result.index(c), result.rindex(c) + 1, 'Control characters forbidden'
                )
        return result
    if enc == Encoding.UTF8:
        return data.decode("utf-8")
    if enc == Encoding.HEX:
        return data.hex()
    raise ValueError(f"Unsupported encoding: {enc}")


def name_from_str(data_str: str, enc: Encoding) -> bytes:
    if enc == Encoding.ASCII:
        for c in data_str:
            if ord(c) < 0x20:
                raise UnicodeEncodeError(
                    'ascii', data_str, data_str.index(c), data_str.rindex(c) + 1, 'Control characters forbidden'
                )
        return data_str.encode("ascii")
    if enc == Encoding.UTF8:
        return data_str.encode("utf-8")
    if enc == Encoding.HEX:
        try:
            return bfh(data_str)
        except ValueError as e:
            raise UnicodeEncodeError('hex', data_str, 0, len(data_str), str(e))
    raise ValueError(f"Unsupported encoding: {enc}")


def identifier_to_namespace(identifier_bytes: bytes) -> Optional[str]:
    try:
        identifier = identifier_bytes.decode("ascii")
    except UnicodeDecodeError:
        return None
    try:
        namespace, label = identifier.split("/", 1)
    except ValueError:
        return None

    if namespace == "d":
        if len(label) < 1 or len(label) > 63:
            return None
        if re.match(r"^(xn--)?[a-z0-9]+(-[a-z0-9]+)*$", label) is None:
            return None
        if re.match(r"^[0-9]+$", label) is not None:
            return None
        return namespace

    if namespace == "id":
        if len(label) < 1:
            return None
        if re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", label) is None:
            return None
        return namespace

    return namespace


class FormattedNameIdentifier(NamedTuple):
    category: str
    specifics: str


def format_name_identifier(identifier_bytes: bytes) -> str:
    split = format_name_identifier_split(identifier_bytes)
    return split.category + " " + split.specifics


def format_name_identifier_split(identifier_bytes: bytes) -> FormattedNameIdentifier:
    try:
        identifier = identifier_bytes.decode("ascii")
    except UnicodeDecodeError:
        return format_name_identifier_unknown_hex(identifier_bytes)

    namespace = identifier_to_namespace(identifier_bytes)
    if namespace == "d":
        return format_name_identifier_domain(identifier)
    if namespace == "id":
        return format_name_identifier_identity(identifier)
    return format_name_identifier_unknown(identifier)


def format_name_identifier_domain(identifier: str) -> FormattedNameIdentifier:
    return FormattedNameIdentifier("Domain", identifier[len("d/"):] + ".bit")


def format_name_identifier_identity(identifier: str) -> FormattedNameIdentifier:
    return FormattedNameIdentifier("Identity", identifier[len("id/"):])


def format_name_identifier_unknown(identifier: str) -> FormattedNameIdentifier:
    if identifier.isprintable():
        return FormattedNameIdentifier("Non-standard name", f"'{identifier}'")
    return format_name_identifier_unknown_hex(identifier.encode("ascii"))


def format_name_identifier_unknown_hex(identifier_bytes: bytes) -> FormattedNameIdentifier:
    return FormattedNameIdentifier("Non-standard name", "0x" + identifier_bytes.hex())


def format_name_value(value_bytes: bytes) -> str:
    try:
        value = value_bytes.decode("ascii")
    except UnicodeDecodeError:
        return format_name_value_hex(value_bytes)
    if not value.isprintable():
        return format_name_value_hex(value_bytes)
    return f"'{value}'"


def format_name_value_hex(value_bytes: bytes) -> str:
    return "0x" + value_bytes.hex()


def format_name_op(name_op: Optional[dict]) -> str:
    if name_op is None:
        return ''
    formatted_commitment = ("Commitment = " + name_op["commitment"].hex()) if "commitment" in name_op else ""
    formatted_salt = ("Salt = " + name_op["salt"].hex()) if "salt" in name_op else ""
    formatted_name = ("Name = " + format_name_identifier(name_op["name"])) if "name" in name_op else ""
    formatted_value = ("Data = " + format_name_value(name_op["value"])) if "value" in name_op else ""

    if name_op["op"] == OP_NAME_NEW:
        return "\tPre-Registration\n\t\t" + formatted_commitment
    if name_op["op"] == OP_NAME_FIRSTUPDATE:
        return "\tRegistration\n\t\t" + formatted_name + "\n\t\t" + formatted_salt + "\n\t\t" + formatted_value
    if name_op["op"] == OP_NAME_UPDATE:
        return "\tUpdate\n\t\t" + formatted_name + "\n\t\t" + formatted_value
    return ''


def name_op_to_json(name_op: Dict) -> Dict[str, str]:
    result = deepcopy(name_op)
    op_str = {
        OP_NAME_NEW: "name_new",
        OP_NAME_FIRSTUPDATE: "name_firstupdate",
        OP_NAME_UPDATE: "name_update",
    }
    result["op"] = op_str[result["op"]]
    if "commitment" in result:
        result["commitment"] = result["commitment"].hex()
    if "salt" in result:
        result["salt"] = result["salt"].hex()
    if "name" in result:
        result["name"] = result["name"].hex()
        result["name_encoding"] = "hex"
    if "value" in result:
        result["value"] = result["value"].hex()
        result["value_encoding"] = "hex"
    return result


def get_default_name_tx_label(wallet, tx) -> Optional[str]:
    if tx is None:
        return None
    adb = getattr(wallet, 'adb', wallet)
    for idx, o in enumerate(tx.outputs()):
        name_op = o.name_op
        if name_op is not None:
            name_input_is_mine, name_output_is_mine, name_value_is_unchanged = get_wallet_name_delta(wallet, tx)
            if not name_input_is_mine and not name_output_is_mine:
                return None
            if name_input_is_mine and not name_output_is_mine:
                if "name" in name_op:
                    return "Transfer (Outgoing): " + format_name_identifier(name_op["name"])
                return "Pre-Registration (Outgoing)"
            if not name_input_is_mine and name_output_is_mine:
                if name_op["op"] != OP_NAME_NEW and "name" in name_op:
                    return "Transfer (Incoming): " + format_name_identifier(name_op["name"])
            if name_op["op"] == OP_NAME_NEW:
                addr = o.address
                if addr is not None:
                    addr_history = adb.get_address_history(addr)
                    hist_items = addr_history.items() if isinstance(addr_history, dict) else addr_history
                    for addr_txid, _addr_height in hist_items:
                        addr_tx = wallet.db.get_transaction(addr_txid)
                        if addr_tx is None:
                            continue
                        for addr_tx_input in addr_tx.inputs():
                            if addr_tx_input.prevout.txid.hex() == tx.txid() and addr_tx_input.prevout.out_idx == idx:
                                for addr_tx_output in addr_tx.outputs():
                                    if addr_tx_output.name_op is not None and 'name' in addr_tx_output.name_op:
                                        return "Pre-Registration: " + format_name_identifier(addr_tx_output.name_op['name'])
                _, addr_tx_output = get_queued_firstupdate_from_new(wallet, tx.txid(), idx)
                if addr_tx_output is not None:
                    return "Pre-Registration: " + format_name_identifier(addr_tx_output.name_op['name'])
                return "Pre-Registration"
            if name_op["op"] == OP_NAME_FIRSTUPDATE:
                return "Registration: " + format_name_identifier(name_op["name"])
            if name_op["op"] == OP_NAME_UPDATE:
                if name_value_is_unchanged:
                    return "Renew: " + format_name_identifier(name_op["name"])
                return "Update: " + format_name_identifier(name_op["name"])
    return None


def get_queued_firstupdate_from_new(wallet, txid: str, idx: int):
    from ..transaction import Transaction

    queued = getattr(wallet.db, 'queued_transactions', None) or {}
    for addr_tx_queue_item in queued.values():
        if addr_tx_queue_item.get('sendWhen', {}).get('txid') == txid:
            addr_tx = Transaction(addr_tx_queue_item['tx'])
            for addr_tx_input in addr_tx.inputs():
                if addr_tx_input.prevout.txid.hex() == txid and addr_tx_input.prevout.out_idx == idx:
                    for addr_tx_output in addr_tx.outputs():
                        if addr_tx_output.name_op is not None and 'name' in addr_tx_output.name_op:
                            return addr_tx_queue_item, addr_tx_output
    return None, None


def get_wallet_name_delta(wallet_or_adb, tx, domain=None) -> Tuple[bool, bool, bool]:
    """Return (name_input_is_mine, name_output_is_mine, name_value_is_unchanged).

    Works with both Abstract_Wallet and AddressSynchronizer without copying transactions.
    """
    if domain is None:
        if hasattr(wallet_or_adb, 'get_addresses'):
            domain = set(wallet_or_adb.get_addresses())
        else:
            domain = None
    else:
        domain = set(domain)

    db = wallet_or_adb.db
    name_input_is_mine = False
    name_output_is_mine = False
    name_input_value = None
    name_output_value = None

    def _addr_in_scope(addr: Optional[str]) -> bool:
        if addr is None:
            return False
        if not wallet_or_adb.is_mine(addr):
            return False
        if domain is not None and addr not in domain:
            return False
        return True

    for txin in tx.inputs():
        prev_tx = db.get_transaction(txin.prevout.txid.hex())
        if prev_tx is not None and txin.prevout.out_idx < len(prev_tx.outputs()):
            prev_out = prev_tx.outputs()[txin.prevout.out_idx]
            in_addr = prev_out.address
            in_name_op = prev_out.name_op
        else:
            in_addr = getattr(txin, 'address', None)
            in_name_op = getattr(txin, 'name_op', None)
        if in_name_op is not None and _addr_in_scope(in_addr):
            name_input_is_mine = True
            if 'value' in in_name_op:
                name_input_value = in_name_op['value']

    for o in tx.outputs():
        out_name_op = o.name_op
        if out_name_op is not None and _addr_in_scope(o.address):
            name_output_is_mine = True
            if 'value' in out_name_op:
                name_output_value = out_name_op['value']

    return name_input_is_mine, name_output_is_mine, (name_input_value == name_output_value)


def get_wallet_name_count(wallet, network) -> Tuple[int, int]:
    confirmed_count = 0
    pending_count = 0
    chain_height = network.blockchain().height() if network else wallet.adb.get_local_height()

    for x in wallet.get_utxos():
        name_op = x.name_op
        if name_op is None:
            continue
        height = x.block_height
        expires_in = name_expires_in(height, chain_height)
        if expires_in is None:
            if name_op['op'] in (OP_NAME_NEW, OP_NAME_FIRSTUPDATE):
                pending_count += 1
            else:
                confirmed_count += 1
            continue
        if expires_in <= 0:
            continue
        if 'name' in name_op:
            confirmed_count += 1
        else:
            pending_count += 1
    return confirmed_count, pending_count


def blocks_remaining_until_confirmations(
    name_height: Optional[int], chain_height: int, confirmations: int
) -> Optional[int]:
    if name_height is None or name_height <= 0:
        return None
    return name_height - chain_height + confirmations - 1


def name_new_mature_in(name_height: Optional[int], chain_height: int) -> Optional[int]:
    return blocks_remaining_until_confirmations(name_height, chain_height, 12)


def name_expires_in(name_height: Optional[int], chain_height: int) -> Optional[int]:
    return blocks_remaining_until_confirmations(name_height, chain_height, constants.net.NAME_EXPIRATION + 1)


def name_semi_expires_in(name_height: Optional[int], chain_height: int) -> Optional[int]:
    return blocks_remaining_until_confirmations(name_height, chain_height, constants.net.NAME_SEMI_EXPIRATION + 1)


def name_expiration_datetime_estimate(name_height: Optional[int], chain, blocks_func=name_expires_in):
    if chain is None:
        return None, None
    tip = chain.header_at_tip()
    if tip is None:
        return None, None
    chain_height = tip['block_height']
    expiration_blocks = blocks_func(name_height, chain_height)
    if expiration_blocks is None:
        return None, None
    expiration_height = chain_height + expiration_blocks
    expiration_header = chain.read_header(expiration_height)
    if expiration_header is not None:
        return expiration_blocks, datetime.fromtimestamp(expiration_header['timestamp'])
    expiration_timedelta = expiration_blocks * timedelta(minutes=10)
    chain_datetime = datetime.fromtimestamp(tip['timestamp'])
    return expiration_blocks, chain_datetime + expiration_timedelta


# ---------------------------------------------------------------------------
# DNS / .bit JSON record parser and serializer (Namecoin IFA-0001)
# ---------------------------------------------------------------------------

def get_domain_records(domain, value):
    if isinstance(value, bytes):
        try:
            value = value.decode("ascii")
        except UnicodeDecodeError:
            return [], value

    if isinstance(value, str):
        if value == "":
            value = "{}"
        try:
            value = json.loads(value)
        except json.decoder.JSONDecodeError:
            return [], value

    if not isinstance(value, dict):
        return [], value

    value = deepcopy(value)
    records = []

    new_records, value = get_domain_records_address(domain, value)
    records.extend(new_records)

    if "alias" in value:
        new_records, value["alias"] = get_domain_records_cname(domain, value["alias"])
        records.extend(new_records)
        if value["alias"] is None:
            del value["alias"]

    if "ns" in value:
        new_records, value["ns"] = get_domain_records_ns(domain, value["ns"])
        records.extend(new_records)
        if value["ns"] == []:
            del value["ns"]

    if "ds" in value:
        new_records, value["ds"] = get_domain_records_ds(domain, value["ds"])
        records.extend(new_records)
        if value["ds"] == []:
            del value["ds"]

    if "tls" in value:
        new_records, value["tls"] = get_domain_records_tls(domain, value["tls"])
        records.extend(new_records)
        if value["tls"] == []:
            del value["tls"]

    if "sshfp" in value:
        new_records, value["sshfp"] = get_domain_records_sshfp(domain, value["sshfp"])
        records.extend(new_records)
        if value["sshfp"] == []:
            del value["sshfp"]

    if "txt" in value:
        new_records, value["txt"] = get_domain_records_txt(domain, value["txt"])
        records.extend(new_records)
        if value["txt"] == []:
            del value["txt"]

    if "srv" in value:
        new_records, value["srv"] = get_domain_records_srv(domain, value["srv"])
        records.extend(new_records)
        if value["srv"] == []:
            del value["srv"]

    if "import" in value:
        new_records, value["import"] = get_domain_records_import(domain, value["import"])
        records.extend(new_records)
        if value["import"] == []:
            del value["import"]

    if "map" in value:
        new_records, value["map"] = get_domain_records_map(domain, value["map"])
        records.extend(new_records)
        if value["map"] == {}:
            del value["map"]

    return records, value


def get_domain_records_address(domain, value):
    records = []
    for key, fn, empty in (
        ("ip", get_domain_records_address_ip4, []),
        ("ip6", get_domain_records_address_ip6, []),
        ("tor", get_domain_records_address_tor, []),
        ("i2p", get_domain_records_address_i2p, []),
        ("freenet", get_domain_records_address_freenet, None),
        ("zeronet", get_domain_records_address_zeronet, None),
    ):
        if key in value:
            new_records, value[key] = fn(domain, value[key])
            records.extend(new_records)
            if value[key] == empty:
                del value[key]
    return records, value


def _parse_str_or_list(domain, value, single_fn):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return [], value
    records, remaining = [], []
    for item in value:
        rec, rem = single_fn(domain, item)
        if rec is not None:
            records.append(rec)
        if rem is not None:
            remaining.append(rem)
    return records, remaining


def get_domain_records_address_ip4(domain, value):
    return _parse_str_or_list(domain, value, get_domain_records_address_ip4_single)


def get_domain_records_address_ip4_single(domain, value):
    if not isinstance(value, str):
        return None, value
    return [domain, "address", ["ip4", value]], None


def get_domain_records_address_ip6(domain, value):
    return _parse_str_or_list(domain, value, get_domain_records_address_ip6_single)


def get_domain_records_address_ip6_single(domain, value):
    if not isinstance(value, str):
        return None, value
    return [domain, "address", ["ip6", value]], None


def get_domain_records_address_tor(domain, value):
    return _parse_str_or_list(domain, value, get_domain_records_address_tor_single)


def get_domain_records_address_tor_single(domain, value):
    if not isinstance(value, str):
        return None, value
    return [domain, "address", ["tor", value]], None


def get_domain_records_address_i2p(domain, value):
    return _parse_str_or_list(domain, value, get_domain_records_address_i2p_single)


def get_domain_records_address_i2p_single(domain, value):
    if not isinstance(value, str):
        return None, value
    return [domain, "address", ["i2p", value]], None


def get_domain_records_address_freenet(domain, value):
    if not isinstance(value, str):
        return [], value
    return [[domain, "address", ["freenet", value]]], None


def get_domain_records_address_dnslink(domain, value):
    if not isinstance(value, str):
        return [], value
    if value.startswith("dnslink=/ipfs/"):
        return [[domain, "address", ["ipfs", value]]], []
    if value.startswith("dnslink=/ipns/"):
        return [[domain, "address", ["ipns", value]]], []
    return [], value


def get_domain_records_address_zeronet(domain, value):
    records = []
    if isinstance(value, str):
        records.append([domain, "address", ["zeronet", value]])
        return records, None
    if isinstance(value, dict):
        for label, target in value.items():
            if not isinstance(target, str):
                return [], value
            single_domain = domain if label == "" else f"{label}.{domain}"
            records.append([single_domain, "address", ["zeronet", target]])
        return records, None
    return [], value


def get_domain_records_cname(domain, value):
    if not isinstance(value, str):
        return [], value
    return [[domain, "cname", value]], None


def get_domain_records_ns(domain, value):
    return _parse_str_or_list(domain, value, get_domain_records_ns_single)


def get_domain_records_ns_single(domain, value):
    if not isinstance(value, str):
        return None, value
    return [domain, "ns", value], None


def get_domain_records_ds(domain, value):
    if not isinstance(value, list):
        return [], value
    records, remaining = [], []
    for item in value:
        rec, rem = get_domain_records_ds_single(domain, item)
        if rec is not None:
            records.append(rec)
        if rem is not None:
            remaining.append(rem)
    return records, remaining


def get_domain_records_ds_single(domain, value):
    if not isinstance(value, list) or len(value) != 4:
        return None, value
    if not (isinstance(value[0], int) and isinstance(value[1], int) and isinstance(value[2], int) and isinstance(value[3], str)):
        return None, value
    return [domain, "ds", value], None


def get_domain_records_tls(domain, value):
    try:
        wildcard, sld, tld = domain.split(".")
        domain = f"{sld}.{tld}"
    except ValueError:
        return [], value
    if wildcard != "*" or not isinstance(value, list):
        return [], value
    records, remaining = [], []
    for item in value:
        rec, rem = get_domain_records_tls_single(domain, item)
        if rec is not None:
            records.append(rec)
        if rem is not None:
            remaining.append(rem)
    return records, remaining


def get_domain_records_tls_single(domain, value):
    if isinstance(value, list):
        value = {"dane": value}
    if not isinstance(value, dict) or len(value) != 1 or "dane" not in value:
        return None, value
    cert = value["dane"]
    if not isinstance(cert, list) or len(cert) != 4 or cert[:3] != [2, 1, 0] or not isinstance(cert[3], str):
        return None, value
    return [domain, "tls", cert[3]], None


def get_domain_records_sshfp(domain, value):
    if not isinstance(value, list):
        return [], value
    records, remaining = [], []
    for item in value:
        rec, rem = get_domain_records_sshfp_single(domain, item)
        if rec is not None:
            records.append(rec)
        if rem is not None:
            remaining.append(rem)
    return records, remaining


def get_domain_records_sshfp_single(domain, value):
    if not isinstance(value, list) or len(value) != 3:
        return None, value
    if not (isinstance(value[0], int) and isinstance(value[1], int) and isinstance(value[2], str)):
        return None, value
    return [domain, "sshfp", value], None


def get_domain_records_txt(domain, value):
    if domain.startswith("_tor."):
        return get_domain_records_address_tor(domain[len("_tor."):], value)
    if domain.startswith("_dnslink."):
        return get_domain_records_address_dnslink(domain[len("_dnslink."):], value)
    return _parse_str_or_list(domain, value, get_domain_records_txt_single)


def get_domain_records_txt_single(domain, value):
    if not isinstance(value, str):
        return None, value
    return [domain, "txt", value], None


def get_domain_records_srv(domain, value):
    if not isinstance(value, list):
        return [], value
    records, remaining = [], []
    for item in value:
        rec, rem = get_domain_records_srv_single(domain, item)
        if rec is not None:
            records.append(rec)
        if rem is not None:
            remaining.append(rem)
    return records, remaining


def get_domain_records_srv_single(domain, value):
    if not isinstance(value, list) or len(value) != 4:
        return None, value
    if not (isinstance(value[0], int) and isinstance(value[1], int) and isinstance(value[2], int) and isinstance(value[3], str)):
        return None, value
    return [domain, "srv", value], None


def get_domain_records_import(domain, value):
    return _parse_str_or_list(domain, value, get_domain_records_import_single)


def get_domain_records_import_single(domain, value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or len(value) < 1 or len(value) > 2 or not isinstance(value[0], str):
        return None, value
    if len(value) < 2:
        value = list(value) + [""]
    return [domain, "import", value], None


def get_domain_records_map(domain, value):
    if not isinstance(value, dict):
        return [], value
    records = []
    remaining = {}
    for subdomain, single_value in value.items():
        if subdomain == "":
            continue
        single_domain = f"{subdomain}.{domain}"
        if isinstance(single_value, str):
            single_value = {"ip": single_value}
        new_records, rem = get_domain_records(single_domain, single_value)
        records.extend(new_records)
        if rem != {}:
            remaining[subdomain] = rem
    return records, remaining


def add_domain_record(base_domain, value, record):
    domain, record_type, data = record
    if record_type == "address":
        if data[0] == "tor":
            domain = "_tor." + domain
            record_type = "txt"
            data = data[1]
        elif data[0] in ("ipfs", "ipns"):
            domain = "_dnslink." + domain
            record_type = "txt"
            data = f"dnslink=/{data[0]}/{data[1]}"

    if record_type == "tls":
        domain = "*." + domain

    if not domain.endswith(base_domain):
        raise Exception("Base domain mismatch")

    if domain == base_domain:
        map_labels = []
    else:
        subdomain = domain[:-len("." + base_domain)]
        map_labels = subdomain.split(".")[::-1]

    add_domain_record_map(value, map_labels)

    subdomain_value = value
    for label in map_labels:
        subdomain_value = subdomain_value["map"][label]

    if record_type == "address":
        add_domain_record_address(subdomain_value, data)
    elif record_type == "cname":
        add_domain_record_cname(subdomain_value, data)
    elif record_type == "ns":
        add_domain_record_ns(subdomain_value, data)
    elif record_type == "ds":
        add_domain_record_ds(subdomain_value, data)
    elif record_type == "tls":
        add_domain_record_tls(subdomain_value, data)
    elif record_type == "sshfp":
        add_domain_record_sshfp(subdomain_value, data)
    elif record_type == "txt":
        add_domain_record_txt(subdomain_value, data)
    elif record_type == "srv":
        add_domain_record_srv(subdomain_value, data)
    elif record_type == "import":
        add_domain_record_import(subdomain_value, data)


def add_domain_record_map(value, map_labels):
    if not map_labels:
        return
    if "map" not in value:
        value["map"] = {}
    if map_labels[0] not in value["map"]:
        value["map"][map_labels[0]] = {}
    add_domain_record_map(value["map"][map_labels[0]], map_labels[1:])


def _append_compact_str_list(value: dict, key: str, data):
    if key not in value:
        value[key] = []
    if isinstance(value[key], str):
        value[key] = [value[key]]
    value[key].append(data)
    if len(value[key]) == 1 and isinstance(value[key][0], str):
        value[key] = value[key][0]


def add_domain_record_address(value, data):
    address_type, address_data = data
    if address_type == "ip4":
        _append_compact_str_list(value, "ip", address_data)
    elif address_type == "ip6":
        _append_compact_str_list(value, "ip6", address_data)
    elif address_type == "i2p":
        _append_compact_str_list(value, "i2p", address_data)
    elif address_type == "freenet":
        if "freenet" in value:
            raise Exception("Multiple Freenet records for one domain")
        value["freenet"] = address_data
    elif address_type == "zeronet":
        if "zeronet" in value:
            raise Exception("Multiple ZeroNet records for one domain")
        value["zeronet"] = address_data
    else:
        raise Exception("Unknown address type")


def add_domain_record_cname(value, data):
    if "alias" in value:
        raise Exception("Multiple CNAME records for one domain")
    value["alias"] = data


def add_domain_record_ns(value, data):
    _append_compact_str_list(value, "ns", data)


def add_domain_record_ds(value, data):
    value.setdefault("ds", []).append(data)


def add_domain_record_tls(value, data):
    value.setdefault("tls", []).append([2, 1, 0, data])


def add_domain_record_sshfp(value, data):
    value.setdefault("sshfp", []).append(data)


def add_domain_record_txt(value, data):
    _append_compact_str_list(value, "txt", data)


def add_domain_record_srv(value, data):
    value.setdefault("srv", []).append(data)


def add_domain_record_import(value, data):
    if isinstance(data, list) and len(data) == 2 and data[1] == "":
        data = data[0]
    elif isinstance(data, list) and len(data) == 1:
        data = data[0]
    _append_compact_str_list(value, "import", data)
