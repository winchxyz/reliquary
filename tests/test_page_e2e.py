"""The deposit page end to end on regtest: reliq in -> the built page in Chromium -> a wallet signs -> reliq out.

The page is site/ (run `npm --prefix web run build` first), served locally. The public services are
tests/fake_public.py. The wallet is a stand-in that answers like UniSat or Xverse and signs with the stand's ord
wallet. Chromium is driven by web/test/e2e-drive.mjs through playwright-core.

Needs the regtest stand, Node.js, and PLAYWRIGHT_CORE (path of playwright-core's index.mjs, as Node sees it).
Optional: RELIQ_E2E_SHOTS (folder for screenshots, as Node sees it), RELIQ_TRANSCRIPT (write the inscription
round trip's terminal output there, for the landing page).
"""
import functools
import json
import os
import subprocess
import threading
import unittest
from decimal import Decimal
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from tests.test_deposit_page import node_bin, node_path
from tests.test_public import P1, Public, _read

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, "site")
PAGE_URL = "https://winchxyz.github.io/reliquary/"     # what reliq prints; the test opens the local copy instead


@unittest.skipUnless(node_bin() and os.environ.get("PLAYWRIGHT_CORE") and os.path.exists(os.path.join(SITE, "index.html")),
                     "needs Node.js, PLAYWRIGHT_CORE and a built site/")
class PageE2E(Public):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

        cls.site = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=SITE))
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.site_url = f"http://127.0.0.1:{cls.site.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.site.shutdown()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        p = os.path.join(self.home, "config.json")
        cfg = json.loads(_read(p))
        cfg["networks"]["regtest"]["page_url"] = PAGE_URL
        with open(p, "w") as f:
            json.dump(cfg, f)

    test_external_inscription_round_trip = None
    test_external_rune = None
    test_one_indexer_down_is_enough_one_disagreeing_is_not = None
    test_interrupted_wait_resumes_and_second_deposit_is_refused = None

    # ---------------------------------------------------------------- helpers
    def fund_address(self, address, sats=60_000):
        self.ord.wallet("send", "--fee-rate", "1", address, f"{sats}sat")
        self.mine()

    def drive(self, wallet, ordinals, payment):
        def go(lock, reserve):
            url = self.site_url + "#deposit?" + self.last_link + "&api=" + self.base
            opt = {"wallet": wallet, "api": self.base, "ordinals": ordinals, "payment": payment,
                   "playwright": os.environ["PLAYWRIGHT_CORE"]}
            if os.environ.get("RELIQ_E2E_SHOTS"):
                opt["shots"] = os.environ["RELIQ_E2E_SHOTS"]
            r = subprocess.run([node_bin(), node_path(os.path.join(ROOT, "web", "test", "e2e-drive.mjs")), url,
                                json.dumps(opt)], capture_output=True, text=True, timeout=600)
            out = json.loads((r.stdout.strip().splitlines() or ["{}"])[-1])
            if r.returncode != 0 or "txid" not in out:
                raise AssertionError(f"page flow failed: {out.get('error')}\n{r.stderr[-2000:]}")
            self.assertEqual(out["errors"], [])
            self.deposit_txid = out["txid"]
        return go

    # ---------------------------------------------------------------- tests
    def test_unisat_inscription_through_the_page(self):
        iid = self.inscribe("reliquary e2e 1")
        addr = self.ord.inscription(iid)["address"]
        self.fund_address(addr)
        link, out_in, _ = self.lock_in_external(iid, self.drive("unisat", addr, addr))
        (vid,) = self.vaults()
        m = self.meta(vid)
        self.assertEqual((m["state"], m["offset"], m["value"], m["fund_txid"]), ("funded", 0, 10_000, self.deposit_txid))
        dest = self.ord.receive()
        r = self.reliq("out", vid, "--to", dest, stdin=f"{P1}\n")
        loc = self.ord.inscription(iid)
        self.assertEqual((loc["address"], loc["offset"]), (dest, 0))
        if os.environ.get("RELIQ_TRANSCRIPT"):
            with open(os.environ["RELIQ_TRANSCRIPT"], "w") as f:
                f.write(f"# regtest, deposit made on this page with a test wallet\n$ reliq in --asset {iid} --level 64\n")
                f.write(out_in)
                f.write(f"\n$ reliq out {vid} --to {dest}\n")
                f.write(r.stdout)

    def test_xverse_rune_through_the_page(self):
        holders = [o for o in self.ord.wallet("outputs")
                   if not o.get("inscriptions") and self.rune in {k.replace("•", "") for k in (o.get("runes") or {})}]
        self.assertTrue(holders, "the stand's wallet holds no rune UTXO")
        ordinals = holders[0]["address"]
        payment = self.ord.receive()
        self.fund_address(payment)
        before = self.ord.wallet_rune_balance(self.rune)
        self.lock_in_external(f"7:{self.rune}", self.drive("xverse", ordinals, payment))
        (vid,) = self.vaults()
        m = self.meta(vid)
        self.assertEqual(m["state"], "funded")
        self.assertEqual(self.ord.output_runes(m["outpoint"]), {self.rune: Decimal(7)})
        self.assertEqual(self.ord.wallet_rune_balance(self.rune), before - 7)
        self.reliq("out", vid, "--to", self.ord.receive(), stdin=f"{P1}\n")
        self.assertEqual(self.ord.wallet_rune_balance(self.rune), before)

    def test_xverse_alkane_through_the_page(self):
        """The page finds the UTXO holding exactly the alkane (UniSat's alkanes API, here the stand's indexer behind
        the stand-in), spends it whole with no runestone, and reliq sees all of it in the lock."""
        self.need_alkanes()
        outpoint, amount = self.mint_diesel()
        txid, vout = outpoint.split(":")
        ordinals = self.node.call("getrawtransaction", txid, 1)["vout"][int(vout)]["scriptPubKey"]["address"]
        payment = self.ord.receive()
        self.fund_address(payment)
        self.lock_in_external(f"{amount}@2:0", self.drive("xverse", ordinals, payment))
        (vid,) = self.vaults()
        m = self.meta(vid)
        self.assertEqual((m["state"], m["fund_txid"]), ("funded", self.deposit_txid))
        self.assertEqual(m["outpoint"], f"{self.deposit_txid}:0")
        self.assertEqual(self.alk.at(m["outpoint"]), {"2:0": amount})
        self.reliq("out", vid, "--to", self.ord.receive(), stdin=f"{P1}\n")
        self.mine()
        self.sync_alkanes()
        self.assertEqual(self.alk.at(f"{self.meta(vid)['spend_txid']}:0"), {"2:0": amount})


if __name__ == "__main__":
    unittest.main()
