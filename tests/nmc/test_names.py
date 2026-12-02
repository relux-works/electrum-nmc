"""Unit tests for Namecoin name scripts, encodings, HKDF salts, and DNS validators."""

import unittest

from electrum import bitcoin, constants, transaction
from electrum.nmc import crypto_nmc, names
from electrum.util import BitcoinException


class TestNamecoinNames(unittest.TestCase):

    def test_name_op_script_roundtrip_and_binary_edge_cases(self):
        p2pkh_spk = bitcoin.address_to_script("N123456789012345678901234567890123" if False else bitcoin.hash160_to_p2pkh(b'\x11' * 20))
        segwit_spk = bitcoin.address_to_script(bitcoin.hash_to_segwit_addr(b'\x22' * 20, witver=0))

        commitment = b'\xaa' * 20
        salt = b'\xbb' * 20

        cases = [
            {"op": names.OP_NAME_NEW, "commitment": commitment},
            {"op": names.OP_NAME_FIRSTUPDATE, "name": b"d/example", "salt": salt, "value": b'{"ip":"1.2.3.4"}'},
            {"op": names.OP_NAME_UPDATE, "name": b"d/example", "value": b""},
            {"op": names.OP_NAME_UPDATE, "name": b"d/bin0", "value": b"\x00"},
            {"op": names.OP_NAME_UPDATE, "name": b"d/bin1", "value": b"\x01"},
            {"op": names.OP_NAME_UPDATE, "name": b"x" * 255, "value": b"y" * 520},
        ]
        for addr_spk, expected_type in ((p2pkh_spk, "p2pkh"), (segwit_spk, "p2wpkh")):
            expected_addr = transaction.get_address_from_output_script(addr_spk)
            for op in cases:
                full_spk = names.name_op_to_script(op) + addr_spk
                parsed = names.get_name_op_from_output_script(full_spk)
                self.assertEqual(parsed, op)
                self.assertEqual(transaction.get_address_from_output_script(full_spk), expected_addr)
                self.assertEqual(transaction.get_script_type_from_output_script(full_spk), expected_type)

    def test_length_validation_limits(self):
        with self.assertRaises(BitcoinException):
            names.validate_commitment_length(b'\x00' * 19)
        with self.assertRaises(BitcoinException):
            names.validate_salt_length(b'\x00' * 21)
        with self.assertRaises(BitcoinException):
            names.validate_identifier_length(b'a' * 256)
        with self.assertRaises(BitcoinException):
            names.validate_value_length(b'b' * 521)

    def test_mainnet_scripthash_known_vector(self):
        # Verified directly against live Namecoin ElectrumX for d/nf
        self.assertEqual(
            names.name_identifier_to_scripthash(b"d/nf"),
            "2510f191f33eaf5c298731a8394921bb683c4cf54679765f69f12525c775d53f",
        )

    def test_hkdf_matches_cryptography_backend(self):
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives.hashes import SHA256

        ikm = bytes.fromhex("11" * 32)
        salt = b"d/example"
        info = b"Namecoin Registration Salt"
        expected = HKDF(algorithm=SHA256(), length=32, salt=salt, info=info).derive(ikm)
        self.assertEqual(crypto_nmc.hkdf_sha256_32(ikm, salt, info), expected)
        self.assertEqual(crypto_nmc.hkdf_sha256_32_20(ikm, salt, info), expected[:20])

    def test_encodings_and_formatting(self):
        self.assertEqual(names.name_from_str("d/test", names.Encoding.ASCII), b"d/test")
        self.assertEqual(names.name_to_str(b"d/test", names.Encoding.HEX), "642f74657374")
        self.assertEqual(names.format_name_identifier(b"d/example"), "Domain example.bit")
        self.assertEqual(names.format_name_identifier(b"id/alice"), "Identity alice")
        with self.assertRaises(UnicodeEncodeError):
            names.name_from_str("d/bad\x01name", names.Encoding.ASCII)
        with self.assertRaises(UnicodeDecodeError):
            names.name_to_str(b"d/bad\x01name", names.Encoding.ASCII)

    def test_dns_records_roundtrip_and_validators(self):
        val = {
            "ip": "1.2.3.4",
            "ip6": "2001:db8::1",
            "ns": ["ns1.example.org."],
            "map": {
                "www": {"alias": "example.bit."},
                "_dnslink": {"txt": "dnslink=/ipfs/QmTestHash123"},
            },
        }
        records, extra = names.get_domain_records("example.bit", val)
        self.assertEqual(extra, {})
        self.assertGreaterEqual(len(records), 5)

        rebuilt = {}
        for rec in records:
            # Strip dnslink prefix as DNS editor does before re-adding
            if rec[1] == "address" and rec[2][0] == "ipfs" and rec[2][1].startswith("dnslink=/ipfs/"):
                rec = [rec[0], "address", ["ipfs", rec[2][1][len("dnslink=/ipfs/"):]]]
            names.add_domain_record("example.bit", rebuilt, rec)
        self.assertEqual(rebuilt["ip"], "1.2.3.4")
        self.assertEqual(rebuilt["ip6"], "2001:db8::1")
        self.assertEqual(rebuilt["map"]["www"]["alias"], "example.bit.")
        self.assertEqual(rebuilt["map"]["_dnslink"]["txt"], "dnslink=/ipfs/QmTestHash123")

        names.validate_ipv4_address("192.0.2.1")
        names.validate_ipv6_address("2001:db8::1")
        names.validate_domains("sub")
        names.validate_domains("ns1.example.org.")
        names.validate_SRV(10, 5, 443, "srv.example.org.")
        with self.assertRaises(ValueError):
            names.validate_ipv4_address("999.0.0.1")
        with self.assertRaises(ValueError):
            names.validate_domains("example.com")  # missing trailing dot on recognized TLD


if __name__ == '__main__':
    unittest.main()
