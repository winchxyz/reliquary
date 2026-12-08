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
             "vout": [{"n": 0, "sats": 8911, "address": "bcrt1qdest"}]}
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
        for bad in ("hello", "0:RUNE", "400:rune", i.upper(), "0sat", "1.5sat", "0.000000001btc"):
            with self.assertRaises(Refusal):
                ordx.parse_asset(bad)
        self.assertEqual(ordx.parse_asset("50000sat"), {"kind": "btc", "sats": 50_000})
        self.assertEqual(ordx.parse_asset("0.0005BTC"), {"kind": "btc", "sats": 50_000})
        self.assertEqual(ordx.asset_label({"kind": "btc", "sats": 50_000}), "50000sat")

    def test_brc20_transfer_refused(self):
        from reliq import brc20
        transfer = b'{"p":"brc-20","op":"transfer","tick":"ordi","amt":"10"}'
        self.assertEqual(brc20.brc20_op(transfer), {"op": "transfer", "tick": "ordi", "amt": "10"})
        self.assertIsNone(brc20.brc20_op(b"hello"))
        self.assertIsNone(brc20.brc20_op(b"\x89PNG"))
        warned = []
        cfg = {"ord_url": "http://127.0.0.1:1"}
        with self.assertRaises(Refusal) as e:
            brc20.check_not_brc20_transfer(cfg, "regtest", "ab" * 32 + "i0", warned.append, fetch=lambda u: transfer)
        self.assertIn("BRC-20 transfer", str(e.exception))
        mint = b'{"p":"brc-20","op":"mint","tick":"ordi","amt":"10"}'
        brc20.check_not_brc20_transfer(cfg, "regtest", "ab" * 32 + "i0", warned.append, fetch=lambda u: mint)
        def down(url):
            raise OSError("unreachable")
        brc20.check_not_brc20_transfer(cfg, "regtest", "ab" * 32 + "i0", warned.append, fetch=down)
        self.assertEqual(len(warned), 1)
        self.assertEqual(brc20.content_url({}, "mainnet"), "https://ord.xverse.app/content/")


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


# ---------------------------------------------------------------- the market (offline)
import secrets  # noqa: E402
from reliq import market, nostr, rawtx, secp  # noqa: E402

REGTEST_LOCK = "bcrt1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3qzf4jry"   # any P2WSH


def _p2tr(seckey):
    return b"\x51\x20" + secp.xonly_pub(seckey)


class TestMarketConstants(unittest.TestCase):
    def test_fee_constants_match_the_page(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "src", "market.js"),
                  encoding="utf-8") as f:
            js = f.read()
        import re
        num = lambda name: int(re.search(rf"export const {name} = ([\d_]+);", js).group(1).replace("_", ""))
        self.assertEqual((num("FEE_BPS"), num("FEE_MIN")), (market.FEE_BPS, market.FEE_MIN))
        self.assertEqual((num("LISTING_KIND"), num("OFFER_KIND")), (market.LISTING_KIND, market.OFFER_KIND))
        self.assertIn(f'export const FEE_ADDRESS = {{ mainnet: "{market.FEE_ADDRESS["mainnet"]}",', js)
        self.assertEqual(market.fee_address({"network": "mainnet"}), market.FEE_ADDRESS["mainnet"])

    def test_fee(self):
        self.assertEqual(market.market_fee(20_000), 1_000)
        self.assertEqual(market.market_fee(500_000), 5_000)
        self.assertEqual(market.market_fee(123_456), 1_234)

    def test_listing_tags_round_trip(self):
        from reliq.ordx import parse_asset
        meta = {"address": "bcrt1qlock", "outpoint": "aa" * 32 + ":0", "value": 10_000, "offset": 0, "level": 80}
        for asset in (parse_asset("bb" * 32 + "i3"), parse_asset("100:SOME•RUNE"), parse_asset("1000@2:0")):
            tags = market.listing_tags("regtest", dict(meta, asset=asset), 20_000, "bcrt1qpayout")
            t = {x[0]: x[1] for x in tags}
            self.assertEqual(market.asset_of_listing(t.get), asset)
        t = {"asset": "bb" * 32 + "i3"}                       # a listing from before kind tags
        self.assertEqual(market.asset_of_listing(t.get), {"kind": "inscription", "id": "bb" * 32 + "i3"})
        bad = {"kind": "rune", "asset": "100:SOMERUNE", "rune": "OTHERRUNE", "amount": "100"}
        with self.assertRaises(Refusal):
            market.asset_of_listing(bad.get)
        with self.assertRaises(Refusal):
            market.listing_tags("regtest", dict(meta, asset={"kind": "btc"}), 20_000, "bcrt1qpayout")

    def test_no_fee_address_refuses(self):
        with self.assertRaises(Refusal):
            market.fee_address({"network": "signet"})
        # the config cannot change it off regtest
        self.assertEqual(market.fee_address({"network": "mainnet", "market_fee_address": "bc1q..."}),
                         market.FEE_ADDRESS["mainnet"])


class TestAlkanes(unittest.TestCase):
    # a real answer: sandshrew protorunesbyoutpoint for ba095c...db6db:1 on 7 December 2026, which UniSat's alkanes
    # API also gave as 400000000000 of 2:0 (4000 DIESEL)
    REAL = bytes.fromhex(
        "0a270a250a1a0a060a0208021200120644494553454c18012a0644494553454c12070880c0ee8ed20b12240a20dbb6fd9d7a87f5f36d71"
        "72516210f429b979b59960e7d081603c87d4ea5c09ba10011a270a2251209aebd0072ae09f1ab5359d3939e74e370937aa02d29aa1b3ad"
        "4d2e1ab312496210a2042002")

    def test_parse_a_real_answer(self):
        from reliq.alkanes import parse_balances
        self.assertEqual(parse_balances(self.REAL), {"2:0": 400_000_000_000})

    def test_parse_alkane(self):
        from reliq.alkanes import parse_alkane
        self.assertEqual(parse_alkane("1000@2:0"), {"kind": "alkane", "id": "2:0", "amount": "1000"})
        self.assertEqual(parse_alkane("007@02:05"), {"kind": "alkane", "id": "2:5", "amount": "7"})
        self.assertIsNone(parse_alkane("1000:2:0"))
        self.assertIsNone(parse_alkane("1.5@2:0"))
        with self.assertRaises(Refusal):
            parse_alkane("0@2:0")

    def test_outpoint_request_reverses_the_txid(self):
        from reliq.alkanes import outpoint_request
        req = outpoint_request("00" * 31 + "ff", 3)
        self.assertEqual(req.hex(), "0a20ff" + "00" * 31 + "1003" + "1a020801")

    def test_parse_balances(self):
        from reliq.alkanes import parse_balances, _ld, _key, _varint
        def u128(n):
            return _key(1, 0) + _varint(n & (2**64 - 1)) + (_key(2, 0) + _varint(n >> 64) if n >> 64 else b"")
        def item(block, tx, amount):
            rid = _ld(1, u128(block)) + _ld(2, u128(tx))
            return _ld(1, _ld(1, _ld(1, rid)) + _ld(2, u128(amount)))
        buf = _ld(1, item(2, 0, 400_000_000_000) + item(2, 77623, 2**70 + 5))
        self.assertEqual(parse_balances(buf), {"2:0": 400_000_000_000, "2:77623": 2**70 + 5})
        self.assertEqual(parse_balances(b""), {})
        with self.assertRaises(Refusal):
            parse_balances(buf[:-3])

    def test_wait_alkanes(self):
        from reliq.alkanes import wait_alkanes, AlkanesError
        class Idx:
            def __init__(self, h, sheet):
                self.h, self.sheet = h, sheet
            def height(self):
                return self.h
            def at(self, _):
                return self.sheet
        said = []
        self.assertEqual(wait_alkanes(Idx(10, {"2:0": 5}), 10, "x:0", "2:0", "5", 1, said.append), {"2:0": 5})
        with self.assertRaises(AlkanesError):
            wait_alkanes(Idx(10, {"2:0": 4}), 10, "x:0", "2:0", "5", 1, said.append)
        wait_alkanes(Idx(10, {"2:0": 5, "2:9": 1}), 10, "x:0", "2:0", "5", 1, said.append)
        self.assertIn("2:9", said[-1])
        with self.assertRaises(AlkanesError):
            wait_alkanes(Idx(9, {}), 10, "x:0", "2:0", "5", 0, said.append, poll=0)


class TestSecpNostr(unittest.TestCase):
    def test_bip340_vector_0(self):
        sk = (3).to_bytes(32, "big")
        self.assertEqual(secp.xonly_pub(sk).hex().upper(),
                         "F9308A019258C31049344F85F89D5229B531C845836F99B08601F113BCE036F9")
        sig = secp.schnorr_sign(b"\0" * 32, sk, aux=b"\0" * 32)
        self.assertEqual(sig.hex().upper(),
                         "E907831F80848D1069A5371B402410364BDF1C5F8307B0084C55F1CE2DCA8215"
                         "25F66A4A85EA8B71E482A74F382D2CE5EBEEE8FDB2172F477DF4900D310536C0")
        self.assertTrue(secp.schnorr_verify(b"\0" * 32, secp.xonly_pub(sk), sig))

    def test_event_sign_and_tamper(self):
        ev = nostr.sign_event(secrets.token_bytes(32), market.OFFER_KIND, [["a", "x"]], "{}")
        self.assertTrue(nostr.valid_event(ev))
        self.assertFalse(nostr.valid_event(dict(ev, content="{ }")))
        self.assertFalse(nostr.valid_event(dict(ev, tags=[["a", "y"]])))


class TestCheckDeal(unittest.TestCase):
    """A synthetic deal: taproot buyer keys signing SIGHASH_SINGLE, a fake chain answering lookups."""

    def setUp(self):
        self.pad_sk, self.pay_sk = secrets.token_bytes(32), secrets.token_bytes(32)
        self.fee_addr = "bcrt1qft5p2uhsdcdc3l2ua4ap5qqfg4pjaqlp250x7us7a8qqhrxrxfsqseac85"
        self.payout = "bcrt1qw508d6qejxtdg4y5r3zarvary0c5xw7kygt080"
        self.meta = {"outpoint": "aa" * 32 + ":0", "value": 10_000, "offset": 0, "address": REGTEST_LOCK,
                     "asset": {"kind": "inscription", "id": "bb" * 32 + "i0"}}
        self.prev = {("11" * 32, 0): (600, _p2tr(self.pad_sk)), ("22" * 32, 1): (60_000, _p2tr(self.pay_sk))}
        self.spent, self.unconfirmed = set(), set()

    def deal(self, price=20_000, fee=1_000, change=36_000, hashtype=rawtx.SIGHASH_SINGLE, locktime=0, sign=True):
        t = rawtx.Tx(2, [rawtx.TxIn("11" * 32, 0, sequence=0xFFFFFFFD), rawtx.TxIn("aa" * 32, 0, sequence=0xFFFFFFFD),
                         rawtx.TxIn("22" * 32, 1, sequence=0xFFFFFFFD)],
                     [(10_600, market.spk_of(REGTEST_LOCK)), (price, market.spk_of(self.payout)), (change, _p2tr(self.pay_sk)),
                      (fee, market.spk_of(self.fee_addr)), (0, b"\x6a\x08" + b"\0" * 8)], locktime)
        if sign:
            self.sign(t, hashtype)
        return t

    def sign(self, t, hashtype=rawtx.SIGHASH_SINGLE):
        prevouts = [self.prev[("11" * 32, 0)], (10_000, market.spk_of(REGTEST_LOCK)), self.prev[("22" * 32, 1)]]
        for k, sk in ((0, self.pad_sk), (2, self.pay_sk)):
            msg = t.sighash_taproot(k, prevouts, hashtype)
            t.inputs[k].witness = [secp.schnorr_sign(msg, sk) + bytes([hashtype])]

    def check(self, t, price=20_000):
        return market.check_deal(t, network="regtest", meta=self.meta, price=price, payout=self.payout,
                                 fee_addr=self.fee_addr, prevout_of=lambda a, b: self.prev.get((a, b)),
                                 unspent=lambda a, b: (a, b) not in self.spent, confirmed=lambda a: a not in self.unconfirmed)

    def refused(self, t, words):
        with self.assertRaises(market.DealRefused) as cm:
            self.check(t)
        self.assertIn(words, str(cm.exception))

    def test_good_deal(self):
        s = self.check(self.deal())
        self.assertEqual((s["padding"], s["offset_after"], s["fee"]), (600, 600, 1_000))
        self.assertGreaterEqual(s["rate"], 1)

    def test_nonce_change_keeps_the_buyer_signatures(self):
        t = self.deal()
        t.outputs[4] = (0, b"\x6a\x08" + b"\x5a" * 8)
        self.check(t)

    def test_refusals(self):
        self.refused(self.deal(price=19_999), "output 1")
        self.refused(self.deal(fee=999), "market fee")
        self.refused(self.deal(hashtype=rawtx.SIGHASH_ALL), "sighash type")
        self.refused(self.deal(locktime=1), "locktime")
        self.refused(self.deal(change=60_000 - 20_000 - 1_000 - 500), "miner fee")
        t = self.deal()
        t.outputs[2] = (t.outputs[2][0] - 1, t.outputs[2][1])            # the seller edits the buyer's change
        self.refused(t, "bad taproot signature")
        t = self.deal()
        t.inputs[1].witness = [b"\x01"]
        self.refused(t, "already signed")
        t = self.deal()
        t.outputs[4] = (0, b"\x6a\x04" + b"\0" * 4)
        self.refused(t, "nonce")
        self.spent.add(("22" * 32, 1))
        self.refused(self.deal(), "already spent")
        self.spent.clear()
        self.unconfirmed.add("11" * 32)
        self.refused(self.deal(), "not confirmed")

    def test_same_deal(self):
        offer = self.deal()
        signed = rawtx.Tx.from_hex(offer.hex())
        signed.inputs[1].witness = [b"\x01", b"\x02"]
        signed.outputs[4] = (0, b"\x6a\x08" + b"\x77" * 8)
        self.assertTrue(market.same_deal(offer, signed))
        signed.outputs[1] = (signed.outputs[1][0] - 1, signed.outputs[1][1])
        self.assertFalse(market.same_deal(offer, signed))

    def test_tx_round_trip(self):
        t = self.deal()
        self.assertEqual(rawtx.Tx.from_hex(t.hex()).hex(), t.hex())


if __name__ == "__main__":
    unittest.main()
