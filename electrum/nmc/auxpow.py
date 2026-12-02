"""AuxPoW (merged mining) deserialization and verification for Namecoin.

Self-contained implementation: parses parent coinbase transactions directly from
bytes without monkey-patching electrum.transaction.
"""

from dataclasses import dataclass
from typing import List, Optional, Tuple

from .. import constants
from ..bitcoin import hash_encode
from ..crypto import sha256d
from ..util import bfh

# Maximum index of the merkle root hash in the coinbase transaction script,
# where no merged mining header is present.
MAX_INDEX_PC_BACKWARDS_COMPATIBILITY = 20

# Header for merge-mining data in the coinbase.
COINBASE_MERGED_MINING_HEADER = bfh('fabe') + b'mm'

BLOCK_VERSION_AUXPOW_BIT = 0x100
HEADER_SIZE = 80


class AuxPowVerifyError(Exception):
    pass


class AuxPoWNotGenerateError(AuxPowVerifyError):
    pass


class AuxPoWOwnChainIDError(AuxPowVerifyError):
    pass


class AuxPoWChainMerkleTooLongError(AuxPowVerifyError):
    pass


class AuxPoWBadCoinbaseMerkleBranchError(AuxPowVerifyError):
    pass


class AuxPoWCoinbaseNoInputsError(AuxPowVerifyError):
    pass


class AuxPoWCoinbaseRootTooLate(AuxPowVerifyError):
    pass


class AuxPoWCoinbaseRootMissingError(AuxPowVerifyError):
    pass


class AuxPoWCoinbaseRootDuplicatedError(AuxPowVerifyError):
    pass


class AuxPoWCoinbaseRootWrongOffset(AuxPowVerifyError):
    pass


@dataclass(frozen=True)
class ParentCoinbaseTx:
    txid: str
    input_count: int
    first_script_sig: bytes


def _read_varint(s: bytes, pos: int) -> Tuple[int, int]:
    if pos >= len(s):
        raise AuxPowVerifyError("unexpected EOF reading varint")
    b = s[pos]
    pos += 1
    if b < 0xFD:
        return b, pos
    if b == 0xFD:
        if pos + 2 > len(s):
            raise AuxPowVerifyError("unexpected EOF reading uint16 varint")
        return int.from_bytes(s[pos:pos + 2], 'little'), pos + 2
    if b == 0xFE:
        if pos + 4 > len(s):
            raise AuxPowVerifyError("unexpected EOF reading uint32 varint")
        return int.from_bytes(s[pos:pos + 4], 'little'), pos + 4
    if pos + 8 > len(s):
        raise AuxPowVerifyError("unexpected EOF reading uint64 varint")
    return int.from_bytes(s[pos:pos + 8], 'little'), pos + 8


def parse_parent_coinbase_tx(s: bytes, start_position: int = 0) -> Tuple[ParentCoinbaseTx, int]:
    """Parse a raw Bitcoin/parent coinbase transaction embedded in an AuxPoW header.

    Supports both legacy and SegWit serialization, allows 0 outputs (as in
    synthetic AuxPoW test vectors), and computes the canonical non-witness txid.
    """
    pos = start_position
    if pos + 4 > len(s):
        raise AuxPowVerifyError("unexpected EOF reading parent coinbase version")
    version_bytes = s[pos:pos + 4]
    pos += 4

    is_segwit = False
    if pos + 2 <= len(s) and s[pos] == 0x00 and s[pos + 1] != 0x00:
        # SegWit marker (0x00) + flag (0x01)
        is_segwit = True
        pos += 2

    vin_vout_start = pos
    vin_count, pos = _read_varint(s, pos)
    first_script_sig = b''
    for i in range(vin_count):
        if pos + 36 > len(s):
            raise AuxPowVerifyError("unexpected EOF reading coinbase txin outpoint")
        pos += 36  # prev_hash (32) + prev_index (4)
        script_len, pos = _read_varint(s, pos)
        if pos + script_len + 4 > len(s):
            raise AuxPowVerifyError("unexpected EOF reading coinbase scriptSig")
        if i == 0:
            first_script_sig = bytes(s[pos:pos + script_len])
        pos += script_len + 4  # scriptSig + sequence (4)

    vout_count, pos = _read_varint(s, pos)
    for _ in range(vout_count):
        if pos + 8 > len(s):
            raise AuxPowVerifyError("unexpected EOF reading coinbase txout value")
        pos += 8  # value (8)
        script_len, pos = _read_varint(s, pos)
        if pos + script_len > len(s):
            raise AuxPowVerifyError("unexpected EOF reading coinbase scriptPubKey")
        pos += script_len
    vin_vout_end = pos

    if is_segwit:
        for _ in range(vin_count):
            n_items, pos = _read_varint(s, pos)
            for _ in range(n_items):
                item_len, pos = _read_varint(s, pos)
                if pos + item_len > len(s):
                    raise AuxPowVerifyError("unexpected EOF reading witness item")
                pos += item_len

    if pos + 4 > len(s):
        raise AuxPowVerifyError("unexpected EOF reading coinbase locktime")
    locktime_bytes = s[pos:pos + 4]
    pos += 4

    if is_segwit:
        raw_for_txid = version_bytes + s[vin_vout_start:vin_vout_end] + locktime_bytes
    else:
        raw_for_txid = s[start_position:pos]
    txid = sha256d(raw_for_txid)[::-1].hex()
    return ParentCoinbaseTx(txid=txid, input_count=vin_count, first_script_sig=first_script_sig), pos


def auxpow_active(base_header: dict) -> bool:
    height = base_header.get('block_height')
    if height is None:
        return False
    height_allows_auxpow = height >= constants.net.AUXPOW_START_HEIGHT
    version_allows_auxpow = bool(base_header['version'] & BLOCK_VERSION_AUXPOW_BIT)
    return height_allows_auxpow and version_allows_auxpow


def get_chain_id(base_header: dict) -> int:
    return base_header['version'] >> 16


def deserialize_merkle_branch(s: bytes, start_position: int = 0) -> Tuple[List[str], int, int]:
    n_hashes, pos = _read_varint(s, start_position)
    if pos + n_hashes * 32 + 4 > len(s):
        raise AuxPowVerifyError("unexpected EOF reading merkle branch")
    hashes = []
    for _ in range(n_hashes):
        hashes.append(hash_encode(s[pos:pos + 32]))
        pos += 32
    index = int.from_bytes(s[pos:pos + 4], 'little', signed=True)
    pos += 4
    return hashes, index, pos


def deserialize_auxpow_header(base_header: dict, s: bytes, start_position: int = 0) -> Tuple[dict, int]:
    """Deserialize an AuxPoW section immediately following an 80-byte base header."""
    from .. import blockchain

    auxpow_header = {'chain_id': get_chain_id(base_header)}

    parent_coinbase_tx, start_position = parse_parent_coinbase_tx(s, start_position=start_position)
    auxpow_header['parent_coinbase_tx'] = parent_coinbase_tx

    # Parent block hash (32 bytes, non-consensus-critical)
    if start_position + 32 > len(s):
        raise AuxPowVerifyError("unexpected EOF reading parent block hash")
    start_position += 32

    auxpow_header['coinbase_merkle_branch'], auxpow_header['coinbase_merkle_index'], start_position = (
        deserialize_merkle_branch(s, start_position=start_position)
    )
    auxpow_header['chain_merkle_branch'], auxpow_header['chain_merkle_index'], start_position = (
        deserialize_merkle_branch(s, start_position=start_position)
    )

    if start_position + HEADER_SIZE > len(s):
        raise AuxPowVerifyError("unexpected EOF reading parent block header")
    parent_header_bytes = s[start_position:start_position + HEADER_SIZE]
    parent_header = blockchain.deserialize_pure_header(parent_header_bytes, 0)
    del parent_header['block_height']
    auxpow_header['parent_header'] = parent_header
    start_position += HEADER_SIZE

    return auxpow_header, start_position


def deserialize_full_header(
    s: bytes,
    height: int,
    *,
    expect_trailing_data: bool = False,
    start_position: int = 0,
    has_auxpow: Optional[bool] = None,
):
    """Deserialize a Namecoin block header which may include trailing AuxPoW data."""
    from .. import blockchain

    original_start = start_position
    pure_header_bytes = s[start_position:start_position + HEADER_SIZE]
    h = blockchain.deserialize_pure_header(pure_header_bytes, height)
    start_position += HEADER_SIZE

    if has_auxpow is None:
        # Parse AuxPoW if active AND either above max_checkpoint or extra bytes remain in a single header
        has_auxpow_bytes = (
            auxpow_active(h)
            and (
                height > constants.net.max_checkpoint()
                or (not expect_trailing_data and start_position < len(s))
            )
        )
    else:
        has_auxpow_bytes = bool(has_auxpow) and auxpow_active(h)

    if has_auxpow_bytes:
        h['auxpow'], start_position = deserialize_auxpow_header(h, s, start_position=start_position)

    if expect_trailing_data:
        return h, start_position

    if start_position != len(s):
        raise blockchain.InvalidHeader(f'Invalid header length: {len(s) - original_start}')
    return h


def split_raw_headers(data: bytes, start_height: int, expected_count: int) -> List[bytes]:
    """Split a concatenated protocol-1.4 hex chunk (possibly variable-length AuxPoW) into raw headers."""
    from ..interface import RequestCorrupted

    if len(data) == HEADER_SIZE * expected_count:
        return [data[i * HEADER_SIZE:(i + 1) * HEADER_SIZE] for i in range(expected_count)]
    headers: List[bytes] = []
    pos = 0
    i = 0
    while pos < len(data):
        next_start = pos
        try:
            _, pos = deserialize_full_header(
                data,
                start_height + i,
                expect_trailing_data=True,
                start_position=pos,
                has_auxpow=True,
            )
        except Exception as e:
            raise RequestCorrupted(f"split_raw_headers failed at height {start_height + i}: {e}") from e
        if pos <= next_start:
            raise RequestCorrupted(f"split_raw_headers made no progress at height {start_height + i}")
        headers.append(data[next_start:pos])
        i += 1
    if len(headers) != expected_count:
        raise RequestCorrupted(f"split_raw_headers count mismatch: parsed {len(headers)} != expected {expected_count}")
    return headers


def decode_protocol16_headers(
    hex_headers_list: List[str],
    start_height: int,
    expected_count: int,
    cp_height: int,
) -> List[bytes]:
    """Decode protocol 1.6 `headers` list, tolerating untruncated AuxPoW and ElectrumX 2.0.1 slicing bug.

    Upstream spesmilo/electrumx 2.0.1's `block_headers_array` slices `read_headers(start_height, count)`
    using `header_offset(0..k)` instead of `header_len(start_height + i)`, and also returns full
    untruncated AuxPoW headers even when `cp_height != 0`. For `cp_height != 0`, recovered headers
    are truncated to their pure 80-byte representation so `blockchain.verify_chunk()` verifies them
    against the hardcoded checkpoint hash chain.
    """
    from ..interface import RequestCorrupted, assert_hex_str

    for item in hex_headers_list:
        assert_hex_str(item)

    if cp_height != 0 and len(hex_headers_list) == expected_count:
        if all(len(item) == HEADER_SIZE * 2 for item in hex_headers_list):
            return [bfh(item) for item in hex_headers_list]

    if len(hex_headers_list) == expected_count:
        raw_headers = [bfh(item) for item in hex_headers_list]
        if all(len(raw) >= HEADER_SIZE for raw in raw_headers):
            # Verify each item ends on an exact header boundary (catches mis-sliced same-count arrays)
            boundaries_ok = True
            for idx, raw in enumerate(raw_headers):
                try:
                    deserialize_full_header(raw, start_height + idx)
                except Exception:
                    boundaries_ok = False
                    break
            if boundaries_ok:
                return [raw[:HEADER_SIZE] for raw in raw_headers] if cp_height != 0 else raw_headers

    joined = b"".join(bfh(item) for item in hex_headers_list)
    if len(joined) < HEADER_SIZE * expected_count:
        raise RequestCorrupted(f"protocol 1.6 headers too short: {len(joined)} bytes for {expected_count} headers")
    headers = split_raw_headers(joined, start_height, expected_count)
    return [h[:HEADER_SIZE] for h in headers] if cp_height != 0 else headers


def decode_block_headers_response(
    res: dict,
    *,
    is_proto16: bool,
    start_height: int,
    cp_height: int,
) -> List[bytes]:
    """Decode `blockchain.block.headers` response for protocol 1.4.x or 1.6 with AuxPoW support."""
    from .. import util
    from ..interface import (
        RequestCorrupted,
        assert_dict_contains_field,
        assert_hex_str,
        assert_list_or_tuple,
    )

    if is_proto16:
        hex_headers_list = assert_dict_contains_field(res, field_name='headers')
        assert_list_or_tuple(hex_headers_list)
        return decode_protocol16_headers(hex_headers_list, start_height, res['count'], cp_height)

    hex_headers_concat = assert_dict_contains_field(res, field_name='hex')
    assert_hex_str(hex_headers_concat)
    expected_hex_size = HEADER_SIZE * 2 * res['count']
    if len(hex_headers_concat) < expected_hex_size:
        raise RequestCorrupted('inconsistent chunk hex and count (AuxPoW)')
    raw_bytes = bfh(hex_headers_concat)
    if len(raw_bytes) == HEADER_SIZE * res['count']:
        return list(util.chunks(raw_bytes, size=HEADER_SIZE))
    headers = split_raw_headers(raw_bytes, start_height, res['count'])
    return [h[:HEADER_SIZE] for h in headers] if cp_height != 0 else headers


def verify_nmc_chunk(chain, index: int, data: bytes) -> bytes:
    """Verify a Namecoin header chunk (pure 80-byte or variable-length AuxPoW) and return stripped 80-byte headers."""
    from .. import blockchain

    stripped = bytearray()
    start_position = 0
    start_height = index * blockchain.CHUNK_SIZE
    prev_hash = chain.get_hash(start_height - 1)
    target = chain.get_target(index - 1)
    i = 0
    while start_position < len(data):
        height = start_height + i
        try:
            expected_header_hash = chain.get_hash(height)
        except blockchain.MissingHeader:
            expected_header_hash = None
        stripped.extend(data[start_position:start_position + HEADER_SIZE])
        header, start_position = deserialize_full_header(
            data, height, expect_trailing_data=True, start_position=start_position
        )
        chain.verify_header(header, prev_hash, target, expected_header_hash)
        prev_hash = blockchain.hash_header(header)
        i += 1
    return bytes(stripped)


def hash_parent_header(header: dict) -> str:
    """Return the PoW hash for a Namecoin header (parent block hash if AuxPoW is active)."""
    from .. import blockchain

    height = header.get('block_height', 0)
    if height >= constants.net.AUXPOW_START_HEIGHT and get_chain_id(header) != constants.net.AUXPOW_CHAIN_ID:
        raise AuxPowVerifyError(
            f"Header at height {height} has wrong chain ID: {get_chain_id(header)} != {constants.net.AUXPOW_CHAIN_ID}"
        )
    if not auxpow_active(header):
        return blockchain.hash_header(header)

    verify_auxpow(header)
    return blockchain.hash_header(header['auxpow']['parent_header'])


def calc_merkle_index(chain_id: int, nonce: int, merkle_size: int) -> int:
    rand = nonce
    rand = (rand * 1103515245 + 12345) & 0xFFFFFFFF
    rand += chain_id
    rand = (rand * 1103515245 + 12345) & 0xFFFFFFFF
    return rand % merkle_size


def _hash_merkle_root_auxpow(merkle_branch: List[str], target_hash: str, index: int) -> str:
    """Compute AuxPoW merkle root matching Namecoin Core's CAuxPow::CheckMerkleBranch.

    Unlike Bitcoin transaction merkle proofs (SPV.hash_merkle_root), AuxPoW
    chain merkle trees may legitimately duplicate slots across merged-mined
    chains, so CVE-2012-2459 LeftSiblingDuplicate rejection must NOT apply here.
    """
    h = bfh(target_hash)[::-1]
    idx = index
    for item in merkle_branch:
        sibling = bfh(item)[::-1]
        if idx & 1:
            h = sha256d(sibling + h)
        else:
            h = sha256d(h + sibling)
        idx >>= 1
    return h[::-1].hex()


def verify_auxpow(header: dict) -> None:
    """Verify Namecoin AuxPoW proof attached to `header`."""
    from .. import blockchain, verifier

    auxhash = blockchain.hash_header(header)
    if 'auxpow' not in header:
        raise AuxPowVerifyError("AuxPoW header missing for AuxPoW-active block")
    if get_chain_id(header) != constants.net.AUXPOW_CHAIN_ID:
        raise AuxPowVerifyError(
            f"Aux POW header has wrong chain ID: {get_chain_id(header)} != {constants.net.AUXPOW_CHAIN_ID}"
        )
    auxpow = header['auxpow']

    parent_block = auxpow['parent_header']
    coinbase: ParentCoinbaseTx = auxpow['parent_coinbase_tx']
    coinbase_hash = coinbase.txid

    chain_merkle_branch = auxpow['chain_merkle_branch']
    chain_index = auxpow['chain_merkle_index']

    coinbase_merkle_branch = auxpow['coinbase_merkle_branch']
    coinbase_index = auxpow['coinbase_merkle_index']

    if coinbase_index != 0:
        raise AuxPoWNotGenerateError("AuxPow is not a generate")

    if get_chain_id(parent_block) == constants.net.AUXPOW_CHAIN_ID:
        raise AuxPoWOwnChainIDError("Aux POW parent has our chain ID")

    if len(chain_merkle_branch) > 30:
        raise AuxPoWChainMerkleTooLongError("Aux POW chain merkle branch too long")

    root_hash_bytes = bfh(_hash_merkle_root_auxpow(chain_merkle_branch, auxhash, chain_index))

    if verifier.SPV.hash_merkle_root(coinbase_merkle_branch, coinbase_hash, coinbase_index) != parent_block['merkle_root']:
        raise AuxPoWBadCoinbaseMerkleBranchError("Aux POW merkle root incorrect")

    if coinbase.input_count == 0:
        raise AuxPoWCoinbaseNoInputsError("Aux POW coinbase has no inputs")

    script_bytes = coinbase.first_script_sig
    pos_header = script_bytes.find(COINBASE_MERGED_MINING_HEADER)
    pos = script_bytes.find(root_hash_bytes)

    if pos == -1:
        raise AuxPoWCoinbaseRootMissingError("Aux POW missing chain merkle root in parent coinbase")

    if pos_header != -1:
        if script_bytes.find(COINBASE_MERGED_MINING_HEADER, pos_header + 1) != -1:
            raise AuxPoWCoinbaseRootDuplicatedError("Multiple merged mining headers in coinbase")
        if pos_header + len(COINBASE_MERGED_MINING_HEADER) != pos:
            raise AuxPoWCoinbaseRootWrongOffset("Merged mining header is not just before chain merkle root")
    else:
        if pos > MAX_INDEX_PC_BACKWARDS_COMPATIBILITY:
            raise AuxPoWCoinbaseRootTooLate(
                "Aux POW chain merkle root must start in the first 20 bytes of the parent coinbase"
            )

    pos = pos + len(root_hash_bytes)
    if len(script_bytes) - pos < 8:
        raise AuxPowVerifyError("Aux POW missing chain merkle tree size and nonce in parent coinbase")

    size = int.from_bytes(script_bytes[pos:pos + 4], byteorder='little')
    nonce = int.from_bytes(script_bytes[pos + 4:pos + 8], byteorder='little')

    if size != (1 << len(chain_merkle_branch)):
        raise AuxPowVerifyError("Aux POW merkle branch size does not match parent coinbase")

    index = calc_merkle_index(constants.net.AUXPOW_CHAIN_ID, nonce, size)
    if chain_index != index:
        raise AuxPowVerifyError("Aux POW wrong index")


def nmc_get_target_first_height(index: int, chunk_size: int = 2016) -> int:
    """Return the height of the first header used in Namecoin's difficulty retargeting.

    After AuxPoW activation (height 19200), Namecoin applies the timewarp fix
    by reading the last header of the previous chunk (index * 2016 - 1).
    """
    if (index * chunk_size + (chunk_size - 1) > constants.net.AUXPOW_START_HEIGHT) and (
        index * chunk_size + chunk_size > chunk_size
    ):
        return index * chunk_size - 1
    return index * chunk_size
