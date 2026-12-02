"""Namecoin-specific cryptographic helpers (RFC 5869 HKDF-SHA256 for deterministic name salts)."""

import hashlib
import hmac


def hkdf_sha256_32(ikm: bytes, salt: bytes, info: bytes) -> bytes:
    """Derive 32 bytes via RFC 5869 HKDF-SHA256.

    Produces byte-identical output to Cryptodome.Protocol.KDF.HKDF and
    cryptography.hazmat.primitives.kdf.hkdf.HKDF with SHA-256 and length=32,
    using only Python stdlib hmac/hashlib for zero-dependency reliability.
    """
    if not salt:
        salt = b'\x00' * 32
    # HKDF-Extract(salt, IKM) -> PRK
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    # HKDF-Expand(PRK, info, L=32): single block T(1) = HMAC(PRK, info || 0x01)
    return hmac.new(prk, info + b'\x01', hashlib.sha256).digest()


def hkdf_sha256_32_20(ikm: bytes, salt: bytes, info: bytes) -> bytes:
    """20-byte truncated HKDF-SHA256 used for Namecoin deterministic registration salts."""
    return hkdf_sha256_32(ikm, salt, info)[:20]
