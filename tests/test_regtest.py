"""End-to-end tests on regtest: SPEC-MVP.md "Tests" 1 to 5.

Needs a running regtest stand (bitcoind with -txindex, ord server with --index-runes, an ord wallet holding coins
and a rune) and PQSB with a built solver. Point RELIQ_TEST_STAND at a config.json for it (default tests/stand.json,
see scripts/regtest-stand.sh). Skipped when there is none. Locks are level 64 so each spend signs in about a second.

python3 -m unittest tests.test_regtest -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal

from reliq import config, vault
from reliq.btc import Node
from reliq.ordx import Ord
from tests.alkanes_stand import AlkanesCase

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STAND = os.environ.get("RELIQ_TEST_STAND", os.path.join(ROOT, "tests", "stand.json"))
LEVEL = "64"
P1 = "passphrase-one"
P2 = "passphrase-two"


def _read(path, binary=False):
    with open(path, "rb" if binary else "r") as f:
        return f.read()


def stand_available():
    return os.path.exists(STAND)


class StandCase(AlkanesCase, unittest.TestCase):
    """The stand and the helpers; tests/test_market.py uses them too."""
    @classmethod
    def setUpClass(cls):
        with open(STAND) as f:
            cls.stand = json.load(f)
        cls.cfg = dict(config.DEFAULTS)
        cls.cfg.update({k: v for k, v in cls.stand.items() if k != "networks"})
        cls.cfg.update(cls.stand.get("networks", {}).get("regtest", {}))
        cls.cfg["network"] = "regtest"
        cls.node = Node(cls.cfg)
        cls.ord = Ord(cls.cfg)
        cls.rune = cls.stand.get("test_rune", "RELIQUARYSTAGEZERO")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="reliq-test-")
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(self.home, mode=0o700)
        shutil.copy(STAND, os.path.join(self.home, "config.json"))

    def tearDown(self):
        self.tmp.cleanup()

    # ---------------------------------------------------------------- helpers
    def reliq(self, *args, stdin="", halt=None, expect=0):
        env = dict(os.environ, RELIQ_HOME=self.home, PYTHONPATH=ROOT)
        env.pop("RELIQ_TEST_HALT", None)
        if halt:
            env["RELIQ_TEST_HALT"] = halt
        r = subprocess.run([sys.executable, "-m", "reliq", *args], input=stdin, capture_output=True, text=True,
                           env=env, cwd=ROOT, timeout=900)
        if expect is not None and r.returncode != expect:
            self.fail(f"reliq {' '.join(args)} exited {r.returncode}, expected {expect}\n"
                      f"stdout:\n{r.stdout}\nstderr:\n{r.stderr}")
        return r

    def sync(self):
        self.ord.wait_synced(self.node.height())

    def mine(self):
        self.node.call("generatetoaddress", 1, self.cfg["mine_to"])
        self.sync()

    def inscribe(self, text):
        path = os.path.join(self.tmp.name, "note.txt")
        with open(path, "w") as f:
            f.write(text)
        r = self.ord.wallet("inscribe", "--fee-rate", "1", "--file", path)
        self.mine()
        return r["inscriptions"][0]["id"]

    def wallet_address(self):
        return self.ord.receive()

    def send_sats(self, address, sats):
        self.ord.wallet("send", "--fee-rate", "1", address, f"{sats}sat")
        self.mine()

    def vaults(self):
        d = os.path.join(self.home, "regtest")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def meta(self, vid):
        with open(os.path.join(self.home, "regtest", vid, "meta.json")) as f:
            return json.load(f)

    def snapshot(self):
        """Every byte of every vault folder, to prove a refusal changed nothing."""
        out = {}
        d = os.path.join(self.home, "regtest")
        if os.path.isdir(d):
            for root, _dirs, files in os.walk(d):
                for name in files:
                    p = os.path.join(root, name)
                    with open(p, "rb") as f:
                        out[os.path.relpath(p, d)] = f.read()
        return out

    def lock_doc(self, vid, passphrase):
        blob = _read(os.path.join(self.home, "regtest", vid, "lock.enc"), binary=True)
        return json.loads(vault.decrypt(blob, passphrase, vid, "regtest"))

    def tmp_leftovers(self):
        t = os.path.join(self.home, "tmp")
        return os.listdir(t) if os.path.isdir(t) else []

    def assert_refused(self, args, stdin="", contains=None):
        before = self.snapshot()
        r = self.reliq(*args, stdin=stdin, expect=2)
        self.assertIn("refused:", r.stderr)
        if contains:
            self.assertIn(contains, r.stderr)
        self.assertEqual(self.snapshot(), before, f"reliq {' '.join(args)} changed vault files")
        self.assertEqual(self.tmp_leftovers(), [])
        return r

    def lock_in(self, asset, passphrase=P1, reserve=None):
        args = ["in", "--asset", asset, "--level", LEVEL]
        if reserve:
            args += ["--reserve", str(reserve)]
        before = set(self.vaults())
        self.reliq(*args, stdin=f"{passphrase}\n{passphrase}\ncopied\n")
        (vid,) = set(self.vaults()) - before
        m = self.meta(vid)
        self.assertEqual(m["state"], "funded")
        return vid, m

    def where(self, iid):
        return self.ord.inscription(iid)

    def lock_in_alkane(self, outpoint, asset, passphrase=P1):
        """reliq in for an alkane: reliq waits for the deposit from the user's own wallet (ord's does not know
        alkanes); here bitcoin-cli makes it, spending the whole output with no runestone."""
        from tests.alkanes_stand import AlkanesStand
        cfgp = os.path.join(self.home, "config.json")
        cfg = json.loads(_read(cfgp))
        cfg["networks"]["regtest"]["deposit_timeout"] = 1
        with open(cfgp, "w") as f:
            json.dump(cfg, f)
        before = set(self.vaults())
        r = self.reliq("in", "--asset", asset, "--level", LEVEL, stdin=f"{passphrase}\n{passphrase}\ncopied\n", expect=2)
        self.assertIn("no deposit seen yet", r.stderr)
        (vid,) = set(self.vaults()) - before
        m = self.meta(vid)
        AlkanesStand(self.cfg).send_outpoint(outpoint, m["address"], m["reserve"])
        self.mine()
        self.sync_alkanes()
        del cfg["networks"]["regtest"]["deposit_timeout"]
        with open(cfgp, "w") as f:
            json.dump(cfg, f)
        self.reliq("in", "--resume", vid, stdin="copied\n")
        m = self.meta(vid)
        self.assertEqual(m["state"], "funded")
        return vid, m


@unittest.skipUnless(stand_available(), f"no regtest stand config at {STAND}")
class Regtest(StandCase):
    # ---------------------------------------------------------------- test 1
    def test_1_inscription_wallet_lock_lock_wallet(self):
        iid = self.inscribe("reliquary test 1")
        v1, m1 = self.lock_in(iid)
        loc = self.where(iid)
        self.assertEqual((loc["outpoint"], loc["address"], loc["offset"], loc["value"]),
                         (m1["outpoint"], m1["address"], 0, 10_000))
        self.assertEqual(self.lock_doc(v1, P1)["spent_by"], None)

        # lock -> new lock
        self.reliq("out", v1, "--to", "new-lock", stdin=f"{P1}\n{P2}\n{P2}\ncopied\n")
        m1 = self.meta(v1)
        v2 = m1["spend_to_vault"]
        m2 = self.meta(v2)
        self.assertEqual(m1["state"], "spent")
        self.assertEqual(m2["state"], "funded")
        self.assertEqual(m2["outpoint"], f"{m1['spend_txid']}:0")
        loc = self.where(iid)
        self.assertEqual((loc["outpoint"], loc["address"], loc["offset"], loc["value"]),
                         (m2["outpoint"], m2["address"], 0, 10_000 - 1_089))
        # the one-spend record went into lock.enc too (E5.2)
        self.assertEqual(self.lock_doc(v1, P1)["spent_by"], m1["spend_txid"])
        self.assertTrue(m1["lock_enc_has_spend"])

        # lock -> wallet
        dest = self.wallet_address()
        self.reliq("out", v2, "--to", dest, stdin=f"{P2}\n")
        m2 = self.meta(v2)
        self.assertEqual(m2["state"], "spent")
        loc = self.where(iid)
        self.assertEqual((loc["outpoint"], loc["address"], loc["offset"], loc["value"]),
                         (f"{m2['spend_txid']}:0", dest, 0, 10_000 - 2 * 1_089))
        self.assertIn(iid, [i["inscription"] for i in self.ord.wallet("inscriptions")])
        self.assertEqual(self.lock_doc(v2, P2)["spent_by"], m2["spend_txid"])

        r = self.reliq("list", "--check")
        self.assertIn("all vaults agree with the chain", r.stdout)
        self.assertEqual(self.tmp_leftovers(), [])

    # ---------------------------------------------------------------- test 2
    def test_2_rune_wallet_lock_wallet(self):
        start = self.ord.wallet_rune_balance(self.rune)
        self.assertGreaterEqual(start, 100, f"the stand's wallet needs at least 100 {self.rune}")
        vid, m = self.lock_in(f"100:{self.rune}")
        self.assertEqual(self.ord.output_runes(m["outpoint"]), {self.rune: Decimal(100)})
        self.assertEqual(self.ord.wallet_rune_balance(self.rune), start - 100)

        dest = self.wallet_address()
        self.reliq("out", vid, "--to", dest, stdin=f"{P1}\n")
        m = self.meta(vid)
        self.assertEqual(m["state"], "spent")
        self.assertEqual(self.ord.output_runes(f"{m['spend_txid']}:0"), {self.rune: Decimal(100)})
        self.assertEqual(self.ord.output(f"{m['spend_txid']}:0")["address"], dest)
        self.assertEqual(self.ord.wallet_rune_balance(self.rune), start)

    def test_2b_bitcoin_wallet_lock_wallet(self):
        vid, m = self.lock_in("60000sat")
        self.assertEqual((m["asset"], m["value"], m["reserve"]), ({"kind": "btc", "sats": 60_000}, 60_000, 60_000))
        self.assertFalse(self.ord.output_runes(m["outpoint"]))
        self.assert_refused(["in", "--asset", "60000sat", "--reserve", "20000", "--level", LEVEL], contains="--reserve")
        dest = self.wallet_address()
        self.reliq("out", vid, "--to", dest, stdin=f"{P1}\n")
        m = self.meta(vid)
        self.assertEqual(m["state"], "spent")
        out = self.node.call("getrawtransaction", m["spend_txid"], 1)["vout"]
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["scriptPubKey"]["address"], dest)
        self.assertGreater(round(out[0]["value"] * 1e8), 58_000)

    def test_2d_alkane_wallet_lock_wallet(self):
        """Alkanes: the whole output goes into the lock and out again with no runestone; each time the indexer
        shows all of it in output 0."""
        self.need_alkanes()
        outpoint, amount = self.mint_diesel()
        vid, m = self.lock_in_alkane(outpoint, f"{amount}@2:0")
        self.assertEqual(m["asset"], {"kind": "alkane", "id": "2:0", "amount": str(amount)})
        self.assertEqual(self.alk.at(m["outpoint"]), {"2:0": amount})
        dest = self.wallet_address()
        self.reliq("out", vid, "--to", dest, stdin=f"{P1}\n")
        m = self.meta(vid)
        self.assertEqual(m["state"], "spent")
        self.mine()
        self.sync_alkanes()
        self.assertEqual(self.alk.at(f"{m['spend_txid']}:0"), {"2:0": amount})

        # a lock that gets another amount than the vault says: reliq refuses to call it funded
        outpoint, amount = self.mint_diesel()
        with self.assertRaises(AssertionError):                # its reliq in --resume exits 2
            self.lock_in_alkane(outpoint, f"{amount - 1}@2:0")
        (bad,) = [v for v in self.vaults() if v != vid]
        r = self.reliq("in", "--resume", bad, stdin="copied\n", expect=2)
        self.assertIn(f"shows {amount} of 2:0", r.stderr)
        self.assertNotEqual(self.meta(bad)["state"], "funded")

    def test_2c_brc20_transfer_refused(self):
        iid = self.inscribe('{"p":"brc-20","op":"transfer","tick":"rlqy","amt":"10"}')
        before = set(self.vaults())
        self.assert_refused(["in", "--asset", iid, "--level", LEVEL], stdin=f"{P1}\n{P1}\ncopied\n",
                            contains="BRC-20 transfer")
        self.assertEqual(set(self.vaults()), before)

    # ---------------------------------------------------------------- test 3
    def test_3_refusals_leave_state_unchanged(self):
        iid = self.inscribe("reliquary test 3")
        ok_stdin = f"{P1}\n{P1}\ncopied\n"

        # reliq in: reserve under one spend + 330 at the current rate; asset not in the wallet; mainnet without flag
        self.assert_refused(["in", "--asset", iid, "--level", LEVEL, "--reserve", "1000"], ok_stdin, "reserve")
        self.assert_refused(["in", "--asset", "ab" * 32 + "i0", "--level", LEVEL], ok_stdin, "not in the ord wallet")
        self.assert_refused(["in", "--asset", iid, "--network", "mainnet"], ok_stdin, "--mainnet-i-understand")
        self.assert_refused(["in", "--asset", iid, "--level", "81"], ok_stdin)
        self.assertEqual(self.vaults(), [])

        # backup not confirmed: the vault stays backed-up and nothing is sent
        r = self.reliq("in", "--asset", iid, "--level", LEVEL, stdin=f"{P1}\n{P1}\nno\n", expect=2)
        self.assertIn("backup not confirmed", r.stderr)
        (vb,) = self.vaults()
        mb = self.meta(vb)
        self.assertEqual(mb["state"], "backed-up")
        self.assertEqual(self.node.scan_address(mb["address"]), [])
        # someone pays the unfunded lock address: the deposit is refused (one lock, one deposit)
        self.send_sats(mb["address"], 5_000)
        self.assert_refused(["in", "--resume", vb], "copied\n", "already holds")
        self.assertEqual(self.meta(vb)["state"], "backed-up")

        # a funded vault
        v, m = self.lock_in(iid)
        dest = self.wallet_address()
        # fee that leaves the output under 330 sat (rate 9: 9,801 of 10,000)
        self.assert_refused(["out", v, "--to", dest, "--fee-rate", "9"], f"{P1}\n", "under 330")
        # under 1 sat/vB, even with --allow-slow
        self.assert_refused(["out", v, "--to", dest, "--fee-rate", "0.5", "--allow-slow"], f"{P1}\n", "under 1")
        # destination on another network, and our own lock addresses
        self.assert_refused(["out", v, "--to", "bc1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3qccfmv3"],
                            f"{P1}\n", "another network")
        self.assert_refused(["out", v, "--to", m["address"]], f"{P1}\n", "Use --to new-lock")
        self.assert_refused(["out", v, "--to", mb["address"]], f"{P1}\n", "Use --to new-lock")
        # a second UTXO at the funded lock (E5.1): warned, and refused unless confirmed
        self.send_sats(m["address"], 5_000)
        r = self.assert_refused(["out", v, "--to", dest], "no\n", "not confirmed")
        self.assertIn("stranded", r.stderr)
        r = self.reliq("list", "--check", expect=1)
        self.assertIn("extra output(s) at the lock address", r.stdout)
        # confirmed: the asset leaves, the 5,000 sat stay stranded and list --check says so
        self.reliq("out", v, "--to", dest, stdin=f"strand\n{P1}\n")
        m = self.meta(v)
        self.assertEqual(m["state"], "spent")
        r = self.reliq("list", "--check", expect=1)
        self.assertIn("stranded, the lock is spent", r.stdout)

        # a spent vault cannot be spent again, to any destination
        self.assert_refused(["out", v, "--to", dest], f"{P1}\n", "already has a spend")
        self.assert_refused(["out", v, "--to", "new-lock"], f"{P1}\n", "already has a spend")
        # a restored pre-funding backup of lock.enc (spent_by null) changes nothing: meta.json is the guard
        before = self.lock_doc(v, P1)
        self.assertEqual(before["spent_by"], m["spend_txid"])

    # ---------------------------------------------------------------- test 4
    def test_4_kill_between_build_and_broadcast_resumes_same_tx(self):
        iid = self.inscribe("reliquary test 4")
        v, m = self.lock_in(iid)
        pre_spend_backup = _read(os.path.join(self.home, "regtest", v, "lock.enc"), binary=True)
        dest = self.wallet_address()

        r = self.reliq("out", v, "--to", dest, stdin=f"{P1}\n", halt="before-broadcast", expect=None)
        self.assertEqual(r.returncode, -9, r.stderr)
        m = self.meta(v)
        self.assertEqual(m["state"], "spent-pending")
        txid = m["spend_txid"]
        spend_hex = _read(os.path.join(self.home, "regtest", v, "spend.hex"))
        self.assertIsNone(self.node.tx_or_none(txid), "the spend must not have been broadcast")
        self.assertEqual(self.lock_doc(v, P1)["spent_by"], txid)

        # put back the backup made before funding (spent_by null): it must not matter
        with open(os.path.join(self.home, "regtest", v, "lock.enc"), "wb") as f:
            f.write(pre_spend_backup)
        self.assertIsNone(self.lock_doc(v, P1)["spent_by"])

        # a different destination is refused; so is new-lock
        self.assert_refused(["out", v, "--to", self.wallet_address()], f"{P1}\n", "only be re-broadcast")
        self.assert_refused(["out", v, "--to", "new-lock"], f"{P1}\n{P2}\n{P2}\ncopied\n", "only be re-broadcast")

        # resume: no passphrase is asked (nothing is decrypted, nothing is built), the same tx goes out
        r = self.reliq("out", v, stdin="")
        self.assertIn(f"broadcast {txid}", r.stdout)
        m = self.meta(v)
        self.assertEqual((m["state"], m["spend_txid"]), ("spent", txid))
        self.assertEqual(_read(os.path.join(self.home, "regtest", v, "spend.hex")), spend_hex)
        loc = self.where(iid)
        self.assertEqual((loc["outpoint"], loc["address"], loc["offset"]), (f"{txid}:0", dest, 0))
        # the chain has exactly one spend of the lock output
        self.assertIsNone(self.node.txout(m["outpoint"]))

    # ---------------------------------------------------------------- test 5
    def test_5_wrong_passphrase_and_killed_runs_leave_no_plaintext(self):
        iid = self.inscribe("reliquary test 5")
        v, m = self.lock_in(iid)
        dest = self.wallet_address()

        self.assert_refused(["out", v, "--to", dest], "wrong-passphrase\n", "wrong passphrase")
        self.assert_refused(["out", v, "--to", "new-lock"], "wrong-passphrase\n", "wrong passphrase")
        self.assertEqual(self.vaults(), [v], "a wrong passphrase must fail before a new lock is made")

        # killed while the plaintext lock file exists: the next run wipes it before anything else
        before = self.snapshot()
        r = self.reliq("out", v, "--to", dest, stdin=f"{P1}\n", halt="spend-plaintext", expect=None)
        self.assertEqual(r.returncode, -9)
        self.assertNotEqual(self.tmp_leftovers(), [])
        self.assertEqual(self.snapshot(), before)
        self.assert_refused(["out", v, "--to", dest], "wrong-passphrase\n", "wrong passphrase")
        self.assertEqual(self.tmp_leftovers(), [])

        # killed while a new lock's plaintext exists (reliq in): wiped by the next run too
        iid2 = self.inscribe("reliquary test 5b")
        r = self.reliq("in", "--asset", iid2, "--level", LEVEL, stdin=f"{P1}\n{P1}\ncopied\n",
                       halt="lock-plaintext", expect=None)
        self.assertEqual(r.returncode, -9)
        self.assertNotEqual(self.tmp_leftovers(), [])
        self.reliq("out", v, "--to", dest, stdin=f"{P1}\n")
        self.assertEqual(self.tmp_leftovers(), [])
        self.assertEqual(self.meta(v)["state"], "spent")

        # nothing secret on screen: no temp path, no lock file fields
        for out in (r.stdout, r.stderr):
            self.assertNotIn(os.path.join(self.home, "tmp"), out)
            self.assertNotIn('"scalars"', out)


if __name__ == "__main__":
    unittest.main()
