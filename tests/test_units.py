"""Offline unit tests: checks, encryption, vault files, addresses, parsing. No node, no ord, no PQSB.

python3 -m unittest tests.test_units
"""
import json
import os
import tempfile
import unittest
from unittest import mock

from reliq import addr, checks, ordx, pqsb, vault
from reliq.checks import Refusal

# BIP 173 test vector: P2WSH of <pubkey> OP_CHECKSIG
VEC_SCRIPT = "210279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798ac"
VEC_TB = "tb1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3q0sl5k7"
VEC_BC = "bc1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3qccfmv3"


class TestFees(unittest.TestCase):
    def test_spend_fee_rounds_up(self):
        self.assertEqual(checks.spend_fee(1), 1089)
        self.assertEqual(checks.spend_fee(1.5), 1634)          # 1633.5 -> 1634
        self.assertEqual(checks.spend_fee(2), 2178)

    def test_reserve(self):
        checks.check_reserve(1089 + 330, 1)
        with self.assertRaises(Refusal):
            checks.check_reserve(1089 + 329, 1)
        checks.check_reserve(10_000, 2)

    def test_usable_reserve_and_hops(self):
        self.assertEqual(checks.usable_reserve(10_000, 0), 9_999)
        self.assertEqual(checks.usable_reserve(14_800, 5_000), 9_799)
        # 10,000 sat at 1 sat/vB: min(9,999, 9,670) // 1,089 = 8
        self.assertEqual(checks.hops_left(10_000, 0, 1), 8)
        # 10,000 sat at 2 sat/vB: 9,670 // 2,178 = 4 (the "about four hops" of DECISIONS.md)
        self.assertEqual(checks.hops_left(10_000, 0, 2), 4)
        # offset 5,000 of 14,800: usable 9,799, 9,799 // 1,089 = 8
        self.assertEqual(checks.hops_left(14_800, 5_000, 1), 8)
        # offset close to the end: usable 99 < one fee
        self.assertEqual(checks.hops_left(10_000, 9_900, 1), 0)
        self.assertEqual(checks.hops_left(1_000, 0, 1), 0)

    def test_hops_agree_with_asset_survives(self):
        for value, offset, rate in [(10_000, 0, 1), (10_000, 0, 2), (14_800, 5_000, 1), (5_000, 4_000, 1)]:
            n = checks.hops_left(value, offset, rate)
            fee = checks.spend_fee(rate)
            v = value
            for _ in range(n):
                checks.check_asset_survives(v, offset, fee)
                v -= fee
            with self.assertRaises(Refusal):
                checks.check_asset_survives(v, offset, fee)

    def test_asset_survives(self):
        checks.check_asset_survives(10_000, 0, 1089)
        with self.assertRaises(Refusal):                       # output under 330
            checks.check_asset_survives(1_500, 0, 1_200)
        with self.assertRaises(Refusal):                       # E5.4: burns at offset >= value - fee
            checks.check_asset_survives(14_800, 5_000, 9_800)
        checks.check_asset_survives(14_800, 5_000, 9_799)

    def test_fee_rate(self):
        checks.check_fee_rate(2, 2, False)
        checks.check_fee_rate(3, None, False)
        with self.assertRaises(Refusal):
            checks.check_fee_rate(0.5, None, True)            # under 1 sat/vB, even with --allow-slow
        with self.assertRaises(Refusal) as e:
            checks.check_fee_rate(1.5, 2, False)
        self.assertIn("forgery window", str(e.exception))
        checks.check_fee_rate(1.5, 2, True)


class TestRules(unittest.TestCase):
    def test_network(self):
        checks.check_network("regtest", False)
        with self.assertRaises(Refusal) as e:
            checks.check_network("mainnet", False)
        self.assertIn("unaudited", str(e.exception))
        checks.check_network("mainnet", True)
        with self.assertRaises(Refusal):
            checks.check_network("main", True)

    def test_level(self):
        for lv in (64, 72, 80, 87, 88, 95):
            checks.check_level(lv)
        with self.assertRaises(Refusal):
            checks.check_level(81)

    def test_can_build_spend(self):
        checks.check_can_build_spend({"id": "v", "state": "funded"})
        for m in ({"id": "v", "state": "spent", "spend_txid": "aa"},
                  {"id": "v", "state": "spent-pending", "spend_txid": "aa"},
                  {"id": "v", "state": "funded", "spend_txid": "aa"},     # meta is the guard whatever the state
                  {"id": "v", "state": "backed-up"},
                  {"id": "v", "state": "funding"}):
            with self.assertRaises(Refusal):
                checks.check_can_build_spend(m)

    def test_lock_file_unspent(self):
        checks.check_lock_file_unspent(None, {"id": "v"})
        with self.assertRaises(Refusal):
            checks.check_lock_file_unspent("ab" * 32, {"id": "v"})
        checks.check_lock_file_unspent("ab" * 32, {"id": "v", "spend_txid": "ab" * 32})

    def test_resume_matches(self):
        m = {"id": "v", "spend_txid": "aa", "spend_to": "bcrt1qx"}
        checks.check_resume_matches(m, "aa")
        checks.check_resume_matches(m, "aa", "bcrt1qx")
        with self.assertRaises(Refusal):
            checks.check_resume_matches(m, "bb")
        with self.assertRaises(Refusal):
            checks.check_resume_matches(m, "aa", "bcrt1qother")

    def test_address_unused_and_extras(self):
        checks.check_address_unused("a", [])
        with self.assertRaises(Refusal):
            checks.check_address_unused("a", [{"txid": "t", "vout": 0, "sats": 1}])
        u = [{"txid": "t", "vout": 0, "sats": 10_000}, {"txid": "u", "vout": 0, "sats": 5_000}]
        self.assertEqual(checks.extra_utxos(u, "t:0"), [u[1]])

    def test_no_force(self):
        checks.check_no_force(["p2wsh", "spend", "f"])
        with self.assertRaises(Refusal):
            checks.check_no_force(["p2wsh", "spend", "f", "--force"])

    def test_spend_tx(self):
        d = {"vin": [{"txid": "aa" * 32, "vout": 2}],
             "vout": [{"value": 0.00008911, "scriptPubKey": {"address": "bcrt1qdest"}}]}
        checks.check_spend_tx(d, "aa" * 32 + ":2", "bcrt1qdest", 8911)
        for bad in (("aa" * 32 + ":1", "bcrt1qdest", 8911), ("aa" * 32 + ":2", "bcrt1qelse", 8911),
                    ("aa" * 32 + ":2", "bcrt1qdest", 8910)):
            with self.assertRaises(Refusal):
                checks.check_spend_tx(d, *bad)
        d2 = dict(d, vout=d["vout"] * 2)
        with self.assertRaises(Refusal):
            checks.check_spend_tx(d2, "aa" * 32 + ":2", "bcrt1qdest", 8911)

    def test_destination_not_our_lock(self):
        with self.assertRaises(Refusal):
            checks.check_destination_not_a_used_lock("x", [{"id": "v", "address": "x", "state": "spent"}])
        checks.check_destination_not_a_used_lock("y", [{"id": "v", "address": "x", "state": "spent"}])


class TestAddr(unittest.TestCase):
    def test_bip173_vector(self):
        self.assertEqual(addr.p2wsh_address(VEC_SCRIPT, "testnet"), VEC_TB)
        self.assertEqual(addr.p2wsh_address(VEC_SCRIPT, "mainnet"), VEC_BC)
        self.assertTrue(addr.p2wsh_address(VEC_SCRIPT, "regtest").startswith("bcrt1q"))

    def test_decode(self):
        hrp, ver, prog = addr.decode_segwit(VEC_TB)
        self.assertEqual((hrp, ver, len(prog)), ("tb", 0, 32))
        addr.check_network_address(VEC_BC, "mainnet")
        with self.assertRaises(addr.AddressError):
            addr.check_network_address(VEC_BC, "regtest")
        with self.assertRaises(addr.AddressError):
            addr.decode_segwit(VEC_TB[:-1] + ("q" if VEC_TB[-1] != "q" else "p"))
        # BIP 350 vector (bech32m, v1)
        hrp, ver, prog = addr.decode_segwit("bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7vqzk5jj0")
        self.assertEqual((ver, len(prog)), (1, 32))

    def test_roundtrip(self):
        prog = bytes(range(32))
        for net in ("mainnet", "testnet", "regtest"):
            a = addr.encode_segwit(addr.HRP[net], 1, prog)
            self.assertEqual(addr.check_network_address(a, net)[2], prog)


class TestAsset(unittest.TestCase):
    def test_parse(self):
        i = "7ca5014f0a3baf0df841634d081423f8384c4f12543345e1dbd92f3a23d0a4abi0"
        self.assertEqual(ordx.parse_asset(i), {"kind": "inscription", "id": i})
        self.assertEqual(ordx.parse_asset("400:RELIQUARY•STAGE•ZERO"),
                         {"kind": "rune", "rune": "RELIQUARYSTAGEZERO", "amount": "400"})
        for bad in ("hello", "0:RUNE", "400:rune", i.upper()):
            with self.assertRaises(Refusal):
                ordx.parse_asset(bad)


class TestPqsbParsing(unittest.TestCase):
    def test_spend_output(self):
        out = ("  found by search: 65,536 tries in 0 s\n"
               "model: accepted; consensus library: accepted; relay rules: all hold; vsize 1,073\n"
               "<tmp>/lock.spend.hex: spend " + "ab" * 32 + ". Broadcast it from your own node.\n")
        self.assertEqual(pqsb.SPEND_RE.findall(out), ["ab" * 32])
        c = pqsb.CHECKS_RE.search(out).groupdict()
        self.assertEqual((c["model"], c["cons"], c["relay"], c["vsize"]), ("accepted", "accepted", "all hold", "1,073"))
        # without --funding PQSB says something else: we must not accept that
        self.assertEqual(pqsb.SPEND_RE.findall("x: spend " + "ab" * 32 + ". Run it again with --funding"), [])

    def test_new_output(self):
        out = "/x/lock.json: 79 commitments, ...\nfund once: bcrt1qabc\n"
        self.assertEqual(pqsb.FUND_RE.findall(out), ["bcrt1qabc"])

    def test_scrub(self):
        self.assertEqual(pqsb._scrub("/home/u/.reliquary/tmp/abc/lock.json bad", ["/home/u/.reliquary/tmp/abc"]),
                         "<tmp>/lock.json bad")


class TestVault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = vault.Home(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_encrypt_roundtrip_and_aad(self):
        data = b'{"lock": "p2wsh-pins", "spent_by": null}\n'
        blob = vault.encrypt(data, "correct horse", "v1", "regtest")
        self.assertNotIn(b"p2wsh-pins", blob)
        doc = json.loads(blob)
        self.assertEqual(doc["kdf"], {"name": "scrypt", "n": 131072, "r": 8, "p": 1, "dklen": 32})
        self.assertEqual(vault.decrypt(blob, "correct horse", "v1", "regtest"), data)
        with self.assertRaises(vault.WrongPassphrase):
            vault.decrypt(blob, "wrong horse", "v1", "regtest")
        with self.assertRaises(vault.WrongPassphrase):          # AAD binds the vault id
            vault.decrypt(blob, "correct horse", "v2", "regtest")
        with self.assertRaises(vault.WrongPassphrase):          # and the network
            vault.decrypt(blob, "correct horse", "v1", "mainnet")
        with self.assertRaises(Refusal):
            vault.decrypt(b"not json", "x", "v1", "regtest")

    def test_vault_files(self):
        self.home.ensure()
        v = self.home.new_vault("regtest", {"asset": {"kind": "rune", "rune": "R", "amount": "1"}})
        self.assertEqual(v.meta["state"], "created")
        self.assertEqual(oct(os.stat(v.dir).st_mode & 0o777), "0o700")
        v.store_lock(b"secret", "passphrase1")
        self.assertEqual(oct(os.stat(v.path("lock.enc")).st_mode & 0o777), "0o600")
        v.save(state="backed-up", address="bcrt1qx")
        again = self.home.find(v.id)
        self.assertEqual(again.meta["state"], "backed-up")
        self.assertEqual(again.decrypt_lock("passphrase1"), b"secret")
        with self.assertRaises(ValueError):
            v.save(state="nonsense")
        self.assertEqual(self.home.find(v.id).meta["state"], "backed-up")
        with self.assertRaises(Refusal):
            self.home.find("nope")
        self.assertFalse([n for n in os.listdir(v.dir) if n.startswith(".tmp-")])

    def test_store_lock_verifies(self):
        self.home.ensure()
        v = self.home.new_vault("regtest", {"asset": {}})
        real = vault.decrypt
        with mock.patch.object(vault, "decrypt", lambda *a: real(*a) + b"x"):
            with self.assertRaises(Refusal):
                v.store_lock(b"secret", "passphrase1")

    def test_plaintext_dir_is_wiped(self):
        self.home.ensure()
        with self.home.plaintext_dir() as d:
            self.assertEqual(oct(os.stat(d).st_mode & 0o777), "0o700")
            with open(os.path.join(d, "lock.json"), "w") as f:
                f.write("secret")
        self.assertEqual(self.home.tmp_leftovers(), [])
        with self.assertRaises(RuntimeError):
            with self.home.plaintext_dir() as d:
                open(os.path.join(d, "lock.json"), "w").close()
                raise RuntimeError("boom")
        self.assertEqual(self.home.tmp_leftovers(), [])

    def test_acquire_wipes_leftovers_and_excludes(self):
        self.home.ensure()
        os.makedirs(os.path.join(self.home.tmp, "killed"), mode=0o700)
        with open(os.path.join(self.home.tmp, "killed", "lock.json"), "w") as f:
            f.write("secret")
        self.home.acquire()
        self.assertEqual(self.home.tmp_leftovers(), [])
        other = vault.Home(self.tmp.name)
        with self.assertRaises(Refusal):
            other.acquire()


if __name__ == "__main__":
    unittest.main()
