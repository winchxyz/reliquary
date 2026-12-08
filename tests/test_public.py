"""The mainnet path on regtest: public chain API + public indexers + a deposit made by an outside wallet.

The public services are played by tests/fake_public.py (same shapes, backed by the regtest node and ord). The
outside wallet is played by the stand's ord wallet; tests/test_deposit_page.py covers the page's own transaction.
Live, read-only checks against the real services run only with RELIQ_LIVE=1.

python3 -m unittest tests.test_public -v
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from decimal import Decimal

from reliq import config
from reliq.btc import Node
from reliq.ordx import Ord
from reliq.tx import parse
from tests.alkanes_stand import AlkanesCase

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STAND = os.environ.get("RELIQ_TEST_STAND", os.path.join(ROOT, "tests", "stand.json"))
P1 = "passphrase-one"


def _read(path, binary=False):
    with open(path, "rb" if binary else "r") as f:
        return f.read()


@unittest.skipUnless(os.path.exists(STAND), f"no regtest stand config at {STAND}")
class Public(AlkanesCase, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.fake_public import FakePublic
        with open(STAND) as f:
            cls.stand = json.load(f)
        cls.cfg = dict(config.DEFAULTS)
        cls.cfg.update({k: v for k, v in cls.stand.items() if k != "networks"})
        cls.cfg.update(cls.stand.get("networks", {}).get("regtest", {}))
        cls.cfg["network"] = "regtest"
        cls.node = Node(cls.cfg)
        cls.ord = Ord(cls.cfg)
        cls.fake = FakePublic(cls.cfg)
        cls.base = cls.fake.start()
        cls.rune = cls.stand.get("test_rune", "RELIQUARYSTAGEZERO")

    @classmethod
    def tearDownClass(cls):
        cls.fake.stop()

    def setUp(self):
        self.fake.down = set()
        self.tmp = tempfile.TemporaryDirectory(prefix="reliq-pub-")
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(self.home, mode=0o700)
        cfg = json.loads(_read(STAND))
        cfg["networks"]["regtest"].update({
            "backend": "public", "indexer": "public", "deposit": "external",
            "esplora_url": self.base + "/esplora", "unisat_url": self.base + "/unisat",
            "xverse_url": self.base + "/xverse", "index_poll": 0.3, "unisat_min_interval": 0,
            "index_timeout": 20, "page_url": "https://example.invalid/reliquary/"})
        with open(os.path.join(self.home, "config.json"), "w") as f:
            json.dump(cfg, f)

    def tearDown(self):
        self.tmp.cleanup()

    # ---------------------------------------------------------------- helpers
    def env(self):
        return dict(os.environ, RELIQ_HOME=self.home, PYTHONPATH=ROOT)

    def reliq(self, *args, stdin="", expect=0):
        r = subprocess.run([sys.executable, "-m", "reliq", *args], input=stdin, capture_output=True, text=True,
                           env=self.env(), cwd=ROOT, timeout=600)
        if expect is not None and r.returncode != expect:
            self.fail(f"reliq {' '.join(args)} exited {r.returncode}\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}")
        return r

    def mine(self):
        self.node.call("generatetoaddress", 1, self.cfg["mine_to"])
        self.ord.wait_synced(self.node.height())

    def inscribe(self, text):
        path = os.path.join(self.tmp.name, "note.txt")
        with open(path, "w") as f:
            f.write(text)
        r = self.ord.wallet("inscribe", "--fee-rate", "1", "--file", path)
        self.mine()
        return r["inscriptions"][0]["id"]

    def meta(self, vid):
        return json.loads(_read(os.path.join(self.home, "regtest", vid, "meta.json")))

    def vaults(self):
        d = os.path.join(self.home, "regtest")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def lock_in_external(self, asset, deposit, expect=0):
        """Run reliq in; when it prints the deposit link, call deposit(lock, reserve) as the outside wallet."""
        p = subprocess.Popen([sys.executable, "-m", "reliq", "in", "--asset", asset, "--level", "64"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env=self.env(), cwd=ROOT)
        p.stdin.write(f"{P1}\n{P1}\ncopied\n")
        p.stdin.flush()
        out = []
        link = None
        for line in p.stdout:
            out.append(line)
            m = re.search(r"#deposit\?(\S+)", line)
            if m:
                self.last_link = m.group(1)
                link = dict(urllib.parse.parse_qsl(m.group(1)))
                try:
                    deposit(link["lock"], int(link["reserve"]))
                except BaseException:
                    p.kill()
                    p.communicate()
                    raise
                break
        rest, err = p.communicate(timeout=600)
        stdout = "".join(out) + rest
        if p.returncode != expect:
            self.fail(f"reliq in exited {p.returncode}\nstdout:\n{stdout}\nstderr:\n{err}")
        return link, stdout, err

    def wallet_deposit(self, asset):
        def go(lock, reserve):
            self.ord.wallet("send", "--fee-rate", "1", "--postage", f"{reserve}sat", lock, asset)
        return go

    # ---------------------------------------------------------------- tests
    def test_external_inscription_round_trip(self):
        iid = self.inscribe("reliquary public 1")
        link, out, _ = self.lock_in_external(iid, self.wallet_deposit(iid))
        self.assertEqual((link["net"], link["asset"], link["reserve"]), ("regtest", iid, "10000"))
        (vid,) = self.vaults()
        m = self.meta(vid)
        self.assertEqual((m["state"], m["address"], m["offset"], m["value"]), ("funded", link["lock"], 0, 10_000))
        self.assertIn("confirmed by the indexers", out)
        # the funding tx we fetched from the API is the one that hashes to its txid, and parses like the node does
        raw = _read(os.path.join(self.home, "regtest", vid, "fund.hex")).strip()
        mine = parse(raw, "regtest")
        theirs = self.node.decode(raw)
        self.assertEqual(mine["txid"], theirs["txid"])
        self.assertEqual([(o["sats"], o["address"]) for o in mine["vout"]],
                         [(round(o["value"] * 1e8), o["scriptPubKey"].get("address")) for o in theirs["vout"]])

        dest = self.ord.receive()
        self.reliq("out", vid, "--to", dest, stdin=f"{P1}\n")
        m = self.meta(vid)
        self.assertEqual(m["state"], "spent")
        loc = self.ord.inscription(iid)
        self.assertEqual((loc["outpoint"], loc["address"], loc["offset"]), (f"{m['spend_txid']}:0", dest, 0))
        r = self.reliq("list", "--check")
        self.assertIn("all vaults agree", r.stdout)

    def test_external_rune(self):
        link, out, _ = self.lock_in_external(f"50:{self.rune}", self.wallet_deposit(f"50:{self.rune}"))
        (vid,) = self.vaults()
        m = self.meta(vid)
        self.assertEqual(m["state"], "funded")
        self.assertEqual(self.ord.output_runes(m["outpoint"]), {self.rune: Decimal(50)})
        dest = self.ord.receive()
        self.reliq("out", vid, "--to", dest, stdin=f"{P1}\n")
        self.assertEqual(self.ord.output_runes(f"{self.meta(vid)['spend_txid']}:0"), {self.rune: Decimal(50)})

    def test_one_indexer_down_is_enough_one_disagreeing_is_not(self):
        iid = self.inscribe("reliquary public 3")
        self.fake.down = {"xverse"}
        self.lock_in_external(iid, self.wallet_deposit(iid))
        (vid,) = self.vaults()
        self.assertEqual(self.meta(vid)["state"], "funded")
        self.fake.down = set()
        # an indexer that shows the inscription elsewhere blocks the check (list --check reports it)
        orig = self.fake.xverse
        self.fake.xverse = lambda p: (200, {"id": iid, "address": "bcrt1qelsewhere", "output": "ab" * 32 + ":0",
                                            "offset": 0}, "application/json")
        try:
            r = self.reliq("list", "--check", expect=1)
            self.assertIn("do not (yet) show", r.stdout)
            before = _read(os.path.join(self.home, "regtest", vid, "meta.json"))
            r = self.reliq("out", vid, "--to", self.ord.receive(), stdin=f"{P1}\n", expect=2)
            self.assertIn("xverse", r.stderr)
            self.assertEqual(_read(os.path.join(self.home, "regtest", vid, "meta.json")), before)
        finally:
            self.fake.xverse = orig

    def test_interrupted_wait_resumes_and_second_deposit_is_refused(self):
        iid = self.inscribe("reliquary public 4")
        # nobody deposits: stop waiting with a short timeout, then deposit and resume
        cfgp = os.path.join(self.home, "config.json")
        cfg = json.loads(_read(cfgp))
        cfg["networks"]["regtest"]["deposit_timeout"] = 1
        with open(cfgp, "w") as f:
            json.dump(cfg, f)
        link, out, err = self.lock_in_external(iid, lambda lock, reserve: None, expect=2)
        self.assertIn("no deposit seen yet", err)
        (vid,) = self.vaults()
        self.assertEqual(self.meta(vid)["state"], "backed-up")
        self.wallet_deposit(iid)(link["lock"], 10_000)
        self.mine()
        self.reliq("in", "--resume", vid, stdin="copied\n")
        self.assertEqual(self.meta(vid)["state"], "funded")
        # a second payment to the funded lock shows up in list --check
        self.ord.wallet("send", "--fee-rate", "1", link["lock"], "3000sat")
        self.mine()
        r = self.reliq("list", "--check", expect=1)
        self.assertIn("extra output(s) at the lock address", r.stdout)


@unittest.skipUnless(os.environ.get("RELIQ_LIVE") == "1", "live read-only checks need RELIQ_LIVE=1")
class Live(unittest.TestCase):
    """Read-only checks against the real mainnet services, using the first inscription put in a PQSB lock."""
    IID = "1edc2f5428e87b494fed5fb8e0553369b179c1eab5efaf487d20f914e75b8613i0"
    LOCK = "bc1q4lf2kjrmxqfgz57y9l3fy4exl9q4ly5sdfr86y3na5zyyz9asf4q6axyld"

    def setUp(self):
        from reliq.chain import EsploraChain
        from reliq.indexer import PublicIndexer
        self.cfg = config.load(tempfile.mkdtemp(), "mainnet")
        self.chain = EsploraChain(self.cfg)
        self.idx = PublicIndexer(self.cfg, self.chain.height)

    def test_chain(self):
        self.chain.check_chain()
        txid = self.IID[:-2]
        t = self.chain.tx(txid)
        self.assertGreater(t["confirmations"], 0)
        self.assertEqual(t["vout"][0]["address"], self.LOCK)
        raw = self.chain.raw_tx(txid)
        self.assertEqual(parse(raw, "mainnet")["vout"][0]["address"], self.LOCK)
        self.assertIsNotNone(self.chain.estimate_rate())

    def test_indexers(self):
        seen = self.idx.inscription(self.IID)
        good = [s for s in seen if not s.error]
        self.assertTrue(good, seen)
        for s in good:
            self.assertEqual((s.outpoint, s.offset, s.address), (self.IID[:-2] + ":0", 0, self.LOCK))
        self.assertEqual(self.idx.runes(self.IID[:-2] + ":0")[0][1], {})


if __name__ == "__main__":
    unittest.main()
