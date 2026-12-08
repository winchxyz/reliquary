"""The market end to end on regtest: list, a buyer's offer, the checks, accept, and the buyer's new lock funded.

Needs the regtest stand of tests/test_regtest.py and the winchxyz fork of PQSB (branch market) with a built solver:
"pqsb_market_home" in the stand config, or RELIQ_TEST_PQSB_FORK. Relays are a fake one in this process
(tests/fake_relay.py). The buyer's side of the page is played by a Bitcoin Core wallet that signs SIGHASH_SINGLE.

python3 -m unittest tests.test_market -v
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import functools
import threading
import time
import unittest
import urllib.parse
from decimal import Decimal
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from reliq import market, nostr
from reliq.btc import Node, NodeError
from reliq.rawtx import Tx
from tests.fake_relay import Relay
from tests.test_deposit_page import node_bin, node_path
from tests.test_regtest import LEVEL, P1, P2, ROOT, STAND, StandCase, stand_available


def fork_home():
    if os.environ.get("RELIQ_TEST_PQSB_FORK"):
        return os.environ["RELIQ_TEST_PQSB_FORK"]
    if stand_available():
        with open(STAND) as f:
            return json.load(f).get("pqsb_market_home")
    return None


@unittest.skipUnless(stand_available() and fork_home(), "no regtest stand, or no PQSB fork (pqsb_market_home)")
class Market(StandCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.relay = Relay()
        for how in ("createwallet", "loadwallet"):
            try:
                cls.node.call(how, "mbuyer")
                break
            except NodeError:                      # exists already / loaded already
                pass
        cls.wnode = Node(dict(cls.cfg, bitcoin_cli_args=[*cls.cfg["bitcoin_cli_args"], "-rpcwallet=mbuyer"]))
        cls.fee_addr = cls.wnode.call("getnewaddress", "", "bech32")

    @classmethod
    def tearDownClass(cls):
        cls.relay.close()

    def setUp(self):
        super().setUp()
        self.buyer_home = os.path.join(self.tmp.name, "buyer")
        os.makedirs(self.buyer_home, mode=0o700)
        for h in (self.home, self.buyer_home):
            p = os.path.join(h, "config.json")
            with open(STAND) as f:
                c = json.load(f)
            c.update(pqsb_market_home=fork_home(), market_relays=[self.relay.url])
            c.setdefault("networks", {}).setdefault("regtest", {})["market_fee_address"] = self.fee_addr
            with open(p, "w") as f:
                json.dump(c, f)

    # ---------------------------------------------------------------- helpers
    def bw(self, *a):
        return self.wnode.call(*a)

    def fund_buyer(self, sats, kind="bech32m"):
        addr = self.bw("getnewaddress", "", kind)
        txid = self.ord.wallet("send", "--fee-rate", "1", addr, f"{sats}sat")["txid"]
        tx = self.node.call("getrawtransaction", txid, 1)
        return txid, next(o["n"] for o in tx["vout"] if o["scriptPubKey"].get("address") == addr)

    def make_offer(self, m, listing, to, price=None, fee=None, miner_fee=3_000, kind="bech32m"):
        """What the buyer's page does: padding + payment inputs, SIGHASH_SINGLE, the lock's input unsigned."""
        price = listing["price"] if price is None else price
        fee = market.market_fee(price) if fee is None else fee
        pad = self.fund_buyer(600, kind)
        pay = self.fund_buyer(60_000, kind)
        self.mine()
        ltxid, lvout = m["outpoint"].split(":")
        ins = [{"txid": pad[0], "vout": pad[1], "sequence": 0xFFFFFFFD},
               {"txid": ltxid, "vout": int(lvout), "sequence": 0xFFFFFFFD},
               {"txid": pay[0], "vout": pay[1], "sequence": 0xFFFFFFFD}]
        change = 60_000 - price - fee - miner_fee
        outs = [{to: f"{(600 + m['value']) / 1e8:.8f}"}, {listing["payout"]: f"{price / 1e8:.8f}"},
                {self.bw("getnewaddress", "", "bech32m"): f"{change / 1e8:.8f}"}, {self.fee_addr: f"{fee / 1e8:.8f}"},
                {"data": "00" * 8}]
        raw = self.node.call("createrawtransaction", ins, outs, 0)
        psbt = self.node.call("utxoupdatepsbt", self.node.call("converttopsbt", raw))
        dec = self.node.call("decodepsbt", self.bw("walletprocesspsbt", psbt, True, "SINGLE")["psbt"])
        t = Tx.from_hex(raw)
        for k in (0, 2):
            i = dec["inputs"][k]
            t.inputs[k].witness = [bytes.fromhex(x) for x in i["final_scriptwitness"]]
            if "final_scriptSig" in i:
                t.inputs[k].script_sig = bytes.fromhex(i["final_scriptSig"]["hex"])
        return t

    def publish_offer(self, t, coordinate):
        key = secrets.token_bytes(32)
        ev = nostr.sign_event(key, market.OFFER_KIND, [["a", coordinate], ["network", "regtest"], ["t", market.TOPIC]],
                              json.dumps({"tx": t.hex()}))
        nostr.Relays([self.relay.url]).publish(ev)
        return ev["id"]

    def reliq_as(self, home, *args, stdin=""):
        env = dict(os.environ, RELIQ_HOME=home, PYTHONPATH=ROOT)
        return subprocess.Popen([sys.executable, "-m", "reliq", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env, cwd=ROOT)

    # ---------------------------------------------------------------- the test
    def test_sell_offer_accept_buy(self):
        iid = self.inscribe("reliquary market test")
        vid, m = self.lock_in(iid)
        payout = self.bw("getnewaddress", "", "bech32")

        # refusals first: no price, a payout on another network
        self.assert_refused(["market", "sell", vid, "--payout", payout], contains="--price")
        self.assert_refused(["market", "sell", vid, "--price", "20000", "--payout",
                             "bc1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3qccfmv3"], contains="--payout")

        r = self.reliq("market", "sell", vid, "--price", "20000", "--payout", payout)
        self.assertIn("listed", r.stdout)
        lst = self.meta(vid)["listing"]
        self.assertEqual((lst["price"], lst["payout"], lst["status"]), (20_000, payout, "active"))

        # the buyer: a new lock and the page link
        buyer = self.reliq_as(self.buyer_home, "market", "buy", lst["id"], "--level", LEVEL)
        buyer.stdin.write(f"{P2}\n{P2}\ncopied\n")
        buyer.stdin.flush()
        lines = []
        for line in buyer.stdout:
            lines.append(line)
            if "#buy?" in line:
                break
        link = next((l for l in lines if "#buy?" in l), None)
        self.assertIsNotNone(link, "".join(lines) + buyer.stderr.read() if buyer.poll() is not None else "".join(lines))
        new_lock = re.search(r"lock=([a-z0-9]+)", link).group(1)
        out_rest = []
        reader = threading.Thread(target=lambda: out_rest.extend(buyer.stdout), daemon=True)
        reader.start()

        # a bad offer (price short by 1 sat) and a good one
        bad = self.publish_offer(self.make_offer(m, lst, new_lock, price=19_999), lst["coordinate"])
        good_tx = self.make_offer(m, lst, new_lock)
        good = self.publish_offer(good_tx, lst["coordinate"])
        r = self.reliq("market", "offers", vid)
        self.assertRegex(r.stdout, rf"{bad}\s+refused: output 1 does not pay the price")
        self.assertRegex(r.stdout, rf"{good}\s+ok: to {new_lock}")

        self.assert_refused(["market", "accept", vid, bad], stdin=f"sell\n{P1}\n", contains="output 1")
        self.assert_refused(["market", "accept", vid, good], stdin=f"no\n", contains="not confirmed")
        self.assert_refused(["market", "accept", vid, good], stdin=f"sell\nwrong-passphrase\n", contains="passphrase")

        r = self.reliq("market", "accept", vid, good, stdin=f"sell\n{P1}\n")
        self.assertIn("listing marked sold", r.stdout)
        sm = self.meta(vid)
        self.assertEqual(sm["state"], "spent")
        self.assertEqual(sm["spend_to"], new_lock)
        self.assertEqual(sm["spend_offset"], 600 + m["offset"])
        signed = Tx.from_hex(self.node.call("getrawtransaction", sm["spend_txid"]))
        self.assertTrue(market.same_deal(good_tx, signed))
        self.assertEqual(signed.outputs[1], (20_000, market.spk_of(payout)))
        self.assertEqual(self.lock_doc(vid, P1)["spent_by"], sm["spend_txid"])

        # the buyer's reliq sees the deal confirm and the inscription in the new lock
        self.assertEqual(buyer.wait(timeout=600), 0, "".join(out_rest) + buyer.stderr.read())
        reader.join(5)
        for f in (buyer.stdin, buyer.stdout, buyer.stderr):
            f.close()
        bv = os.listdir(os.path.join(self.buyer_home, "regtest"))[0]
        with open(os.path.join(self.buyer_home, "regtest", bv, "meta.json")) as f:
            bm = json.load(f)
        self.assertEqual((bm["state"], bm["address"], bm["offset"]), ("funded", new_lock, 600 + m["offset"]))
        self.assertEqual(bm["outpoint"], f"{sm['spend_txid']}:0")

        # the listing reads sold; the other offer can never be accepted now
        evs = nostr.Relays([self.relay.url]).query([{"ids": [self.meta(vid)["listing"]["id"]]}])
        self.assertEqual(nostr.tag(evs[0], "status"), "sold")
        self.assert_refused(["market", "accept", vid, bad], stdin=f"sell\n{P1}\n", contains="already has a spend")

    def test_runes_sold_into_a_new_lock(self):
        """Runes: the deal has no runestone, so the lock's runes all go to output 0, the buyer's new lock."""
        vid, m = self.lock_in(f"100:{self.rune}")
        payout = self.bw("getnewaddress", "", "bech32")
        r = self.reliq("market", "sell", vid, "--price", "20000", "--payout", payout)
        self.assertIn(f"listed 100:{self.rune}", r.stdout)
        lst = self.meta(vid)["listing"]
        evs = nostr.Relays([self.relay.url]).query([{"ids": [lst["id"]]}])
        self.assertEqual((nostr.tag(evs[0], "kind"), nostr.tag(evs[0], "rune")), ("rune", self.rune))

        buyer = self.reliq_as(self.buyer_home, "market", "buy", lst["id"], "--level", LEVEL)
        buyer.stdin.write(f"{P2}\n{P2}\ncopied\n")
        buyer.stdin.flush()
        lines = []
        for line in buyer.stdout:
            lines.append(line)
            if "#buy?" in line:
                break
        link = next((l for l in lines if "#buy?" in l), None)
        self.assertIsNotNone(link, "".join(lines))
        new_lock = re.search(r"lock=([a-z0-9]+)", link).group(1)
        out_rest = []
        reader = threading.Thread(target=lambda: out_rest.extend(buyer.stdout), daemon=True)
        reader.start()

        offer = self.make_offer(m, lst, new_lock)
        oid = self.publish_offer(offer, lst["coordinate"])
        r = self.reliq("market", "accept", vid, oid, stdin=f"sell\n{P1}\n")
        self.assertIn(f"100:{self.rune} lands in its output 0", r.stdout)
        sm = self.meta(vid)
        self.assertEqual(sm["state"], "spent")
        self.assertEqual(self.ord.output_runes(f"{sm['spend_txid']}:0"), {self.rune: Decimal(100)})

        self.assertEqual(buyer.wait(timeout=600), 0, "".join(out_rest) + buyer.stderr.read())
        reader.join(5)
        for f in (buyer.stdin, buyer.stdout, buyer.stderr):
            f.close()
        bv = os.listdir(os.path.join(self.buyer_home, "regtest"))[0]
        with open(os.path.join(self.buyer_home, "regtest", bv, "meta.json")) as f:
            bm = json.load(f)
        self.assertEqual((bm["state"], bm["address"], bm["asset"]["kind"]), ("funded", new_lock, "rune"))
        self.assertEqual(bm["outpoint"], f"{sm['spend_txid']}:0")

    def test_alkanes_sold_into_a_new_lock(self):
        """Alkanes: the same deal, no runestone, no protostone: alkanes-rs settles the lock's alkanes to output 0."""
        self.need_alkanes()
        outpoint, amount = self.mint_diesel()
        vid, m = self.lock_in_alkane(outpoint, f"{amount}@2:0")
        payout = self.bw("getnewaddress", "", "bech32")
        r = self.reliq("market", "sell", vid, "--price", "20000", "--payout", payout)
        self.assertIn(f"listed {amount}@2:0", r.stdout)
        lst = self.meta(vid)["listing"]
        evs = nostr.Relays([self.relay.url]).query([{"ids": [lst["id"]]}])
        self.assertEqual((nostr.tag(evs[0], "kind"), nostr.tag(evs[0], "alkane"), nostr.tag(evs[0], "amount")),
                         ("alkane", "2:0", str(amount)))

        buyer = self.reliq_as(self.buyer_home, "market", "buy", lst["id"], "--level", LEVEL)
        buyer.stdin.write(f"{P2}\n{P2}\ncopied\n")
        buyer.stdin.flush()
        lines = []
        for line in buyer.stdout:
            lines.append(line)
            if "#buy?" in line:
                break
        link = next((l for l in lines if "#buy?" in l), None)
        self.assertIsNotNone(link, "".join(lines))
        new_lock = re.search(r"lock=([a-z0-9]+)", link).group(1)
        out_rest = []
        reader = threading.Thread(target=lambda: out_rest.extend(buyer.stdout), daemon=True)
        reader.start()

        offer = self.make_offer(m, lst, new_lock)
        oid = self.publish_offer(offer, lst["coordinate"])
        r = self.reliq("market", "accept", vid, oid, stdin=f"sell\n{P1}\n")
        self.assertIn(f"{amount}@2:0 lands in its output 0", r.stdout)
        sm = self.meta(vid)
        self.assertEqual(sm["state"], "spent")

        self.assertEqual(buyer.wait(timeout=600), 0, "".join(out_rest) + buyer.stderr.read())
        reader.join(5)
        for f in (buyer.stdin, buyer.stdout, buyer.stderr):
            f.close()
        self.sync_alkanes()
        self.assertEqual(self.alk.at(f"{sm['spend_txid']}:0"), {"2:0": amount})
        bv = os.listdir(os.path.join(self.buyer_home, "regtest"))[0]
        with open(os.path.join(self.buyer_home, "regtest", bv, "meta.json")) as f:
            bm = json.load(f)
        self.assertEqual((bm["state"], bm["address"], bm["asset"]), ("funded", new_lock, m["asset"]))
        self.assertEqual(bm["outpoint"], f"{sm['spend_txid']}:0")

    def test_browser_lock_bought_and_spent(self):
        """A buyer without reliq: the page makes the lock (web/src/pqsblock.js, run here by node), the vault file goes
        into reliq with reliq import, the deal lands in that lock, and reliq out spends it with PQSB's solver."""
        if not node_bin():
            self.skipTest("needs Node.js")
        iid = self.inscribe("reliquary browser lock test")
        vid, m = self.lock_in(iid)
        payout = self.bw("getnewaddress", "", "bech32")
        self.reliq("market", "sell", vid, "--price", "20000", "--payout", payout)
        lst = self.meta(vid)["listing"]

        vf = os.path.join(self.tmp.name, "vault-file.json")
        r = subprocess.run([node_bin(), node_path(os.path.join(ROOT, "web", "test", "make-vault.mjs")), node_path(vf),
                            "regtest", LEVEL, json.dumps({"kind": "inscription", "id": iid}),
                            json.dumps({"listing": lst["id"], "price": lst["price"], "lock": m["address"],
                                        "outpoint": m["outpoint"]})],
                           input=P2 + "\n", capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr)
        made = json.loads(r.stdout)
        new_lock = made["address"]

        def imp(stdin, expect=0):
            p = self.reliq_as(self.buyer_home, "import", vf)
            out, err = p.communicate(stdin, timeout=300)
            self.assertEqual(p.returncode, expect, out + err)
            return out + err
        self.assertIn("wrong passphrase", imp(P1 + "\n", expect=2))
        self.assertIn("script matches", imp(P2 + "\n"))
        self.assertIn("already here", imp(P2 + "\n", expect=2))

        good_tx = self.make_offer(m, lst, new_lock)
        good = self.publish_offer(good_tx, lst["coordinate"])
        buyer = self.reliq_as(self.buyer_home, "market", "buy", "--resume", made["id"])
        buyer.stdin.write("copied\n")
        buyer.stdin.flush()
        r = self.reliq("market", "accept", vid, good, stdin="sell\n" + P1 + "\n")
        self.assertIn("listing marked sold", r.stdout)
        out, err = buyer.communicate(timeout=600)
        self.assertEqual(buyer.returncode, 0, out + err)
        with open(os.path.join(self.buyer_home, "regtest", made["id"], "meta.json")) as f:
            bm = json.load(f)
        self.assertEqual((bm["state"], bm["address"], bm["made_by"]), ("funded", new_lock, "page"))

        # the browser-made lock spends with PQSB's solver like any other
        dest = self.bw("getnewaddress", "", "bech32m")
        p = self.reliq_as(self.buyer_home, "out", made["id"], "--to", dest)
        out, err = p.communicate(P2 + "\n", timeout=1800)
        self.assertEqual(p.returncode, 0, out + err)
        with open(os.path.join(self.buyer_home, "regtest", made["id"], "meta.json")) as f:
            self.assertEqual(json.load(f)["state"], "spent")

    # ---------------------------------------------------------------- the page's half, built by web/src/market.js
    def page(self, req):
        r = subprocess.run([node_bin(), node_path(os.path.join(ROOT, "web", "test", "market-cli.mjs"))],
                           input=json.dumps(req), capture_output=True, text=True, timeout=60)
        out = json.loads(r.stdout or "{}")
        if r.returncode != 0:
            raise AssertionError(f"market.js refused: {out.get('error') or r.stderr}")
        return out

    @unittest.skipUnless(node_bin(), "needs Node.js")
    def test_page_offer(self):
        iid = self.inscribe("reliquary market page test")
        vid, m = self.lock_in(iid)
        payout = self.bw("getnewaddress", "", "bech32m")
        self.reliq("market", "sell", vid, "--price", "50000", "--payout", payout)
        lst = self.meta(vid)["listing"]
        ev = nostr.Relays([self.relay.url]).query([{"ids": [lst["id"]]}])[0]
        L = self.page({"listing": ev})                     # the page reads reliq's listing
        self.assertEqual((L["price"], L["lock"], L["outpoint"], L["coordinate"]),
                         (50_000, m["address"], m["outpoint"], lst["coordinate"]))

        new_lock = self.bw("getnewaddress", "", "bech32")  # stands for the buyer's new lock: any P2WSH would do,
        new_lock = self.node.call("createmultisig", 1, [self.bw("getaddressinfo", new_lock)["pubkey"]],
                                  "bech32")["address"]       # so a 1-of-1 multisig P2WSH
        pad, pay = self.fund_buyer(600, "bech32m"), self.fund_buyer(80_000, "bech32")
        self.mine()
        ltx = self.node.call("getrawtransaction", m["outpoint"].split(":")[0], 1)
        lout = ltx["vout"][int(m["outpoint"].split(":")[1])]
        utxo = lambda u, v: {"txid": u[0], "vout": u[1], "value": v,
                             "address": self.node.call("getrawtransaction", u[0], 1)["vout"][u[1]]["scriptPubKey"]["address"]}
        built = self.page({"build": {
            "network": "regtest", "listing": L, "lockOut": {"script": lout["scriptPubKey"]["hex"], "value": m["value"]},
            "newLock": new_lock, "padding": utxo(pad, 600), "payment": utxo(pay, 80_000),
            "changeAddress": self.bw("getnewaddress", "", "bech32m"), "feeAddress": self.fee_addr, "feeRate": 2}})
        self.assertEqual(built["landsAt"], 600 + m["offset"])
        signed = self.bw("walletprocesspsbt", built["psbtBase64"], True, "SINGLE", True, False)["psbt"]
        raw = self.page({"finish": {"signed": signed, "built": built["psbtBase64"]}})["raw"]
        offer = self.page({"event": {"seckey": secrets.token_hex(32), "listing": L, "raw": raw}})
        nostr.Relays([self.relay.url]).publish(offer)      # the relay checks the page's id and signature

        r = self.reliq("market", "offers", vid)
        self.assertRegex(r.stdout, rf"{offer['id']}\s+ok: to {new_lock}, miner fee [\d,]+ sat \(2\.\d sat/vB\)")
        self.reliq("market", "accept", vid, offer["id"], stdin=f"sell\n{P1}\n")
        sm = self.meta(vid)
        self.assertEqual(sm["state"], "spent")
        got = self.node.call("getrawtransaction", sm["spend_txid"], 2)
        self.assertGreaterEqual(got["fee"] * 1e8 / got["vsize"], 1.9)
        self.assertEqual((self.where(iid)["outpoint"], self.where(iid)["offset"]), (f"{sm['spend_txid']}:0", 600 + m["offset"]))

    # ---------------------------------------------------------------- the buy page in a browser
    @unittest.skipUnless(node_bin() and os.environ.get("PLAYWRIGHT_CORE")
                         and os.path.exists(os.path.join(ROOT, "site", "index.html")),
                         "needs Node.js, PLAYWRIGHT_CORE and a built site/")
    def test_buy_page_in_a_browser(self):
        from tests.fake_public import FakePublic

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

        fake = FakePublic(self.cfg)
        base = fake.start()
        site = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=os.path.join(ROOT, "site")))
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(fake.stop)
        self.addCleanup(site.shutdown)

        iid = self.inscribe("reliquary market page e2e")
        vid, m = self.lock_in(iid)
        payout = self.bw("getnewaddress", "", "bech32m")
        self.reliq("market", "sell", vid, "--price", "30000", "--payout", payout)

        buyer = self.reliq_as(self.buyer_home, "market", "buy", self.meta(vid)["listing"]["id"], "--level", LEVEL)
        buyer.stdin.write(f"{P2}\n{P2}\ncopied\n")
        buyer.stdin.flush()
        link = next(l for l in buyer.stdout if "#buy?" in l)
        new_lock = re.search(r"lock=([a-z0-9]+)", link).group(1)
        out_rest = []
        reader = threading.Thread(target=lambda: out_rest.extend(buyer.stdout), daemon=True)
        reader.start()

        pay = self.ord.receive()                            # the stand-in wallet is the stand's ord wallet
        for sats in (600, 80_000):
            self.ord.wallet("send", "--fee-rate", "1", pay, f"{sats}sat")
        self.mine()
        url = (f"http://127.0.0.1:{site.server_address[1]}/#buy?" + link.strip().split("#buy?", 1)[1]
               + "&" + urllib.parse.urlencode({"api": base, "relay": self.relay.url, "fee": self.fee_addr}))
        opt = {"wallet": "unisat", "api": base, "ordinals": pay, "payment": pay,
               "playwright": os.environ["PLAYWRIGHT_CORE"]}
        if os.environ.get("RELIQ_E2E_SHOTS"):
            opt["shots"] = os.environ["RELIQ_E2E_SHOTS"]
        drv = subprocess.Popen([node_bin(), node_path(os.path.join(ROOT, "web", "test", "e2e-market.mjs")), url,
                                json.dumps(opt)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        offers = []
        for _ in range(240):                                # the page's offer, on the relay
            if drv.poll() is not None:
                break
            offers = nostr.Relays([self.relay.url]).query([{"kinds": [market.OFFER_KIND], "#a": [lst_coord(self, vid)]}])
            if offers:
                break
            time.sleep(0.5)
        if not offers:
            drv.kill()
            self.fail(f"the page made no offer: {drv.stdout.read()[-1500:]}" + drv.stderr.read()[-1500:])
        r = self.reliq("market", "offers", vid)
        self.assertRegex(r.stdout, rf"{offers[0]['id']}\s+ok: to {new_lock}")
        self.reliq("market", "accept", vid, offers[0]["id"], stdin=f"sell\n{P1}\n")
        txid = self.meta(vid)["spend_txid"]
        out, err = drv.communicate(timeout=120)               # the page shows the acceptance, then the driver exits
        lines = [json.loads(l) for l in out.splitlines() if l.startswith("{")]
        self.assertEqual(lines[0], {"offer": "sent", "errors": []}, err[-1500:])
        second = lines[-1]
        self.assertEqual(second.get("accepted"), txid, second.get("error"))
        self.assertEqual(buyer.wait(timeout=600), 0, "".join(out_rest) + buyer.stderr.read())
        reader.join(5)
        for f in (buyer.stdin, buyer.stdout, buyer.stderr):
            f.close()
        loc = self.where(iid)
        self.assertEqual((loc["outpoint"], loc["address"], loc["offset"]), (f"{txid}:0", new_lock, 600 + m["offset"]))

    @unittest.skipUnless(node_bin() and os.environ.get("PLAYWRIGHT_CORE")
                         and os.path.exists(os.path.join(ROOT, "site", "index.html")),
                         "needs Node.js, PLAYWRIGHT_CORE and a built site/")
    def test_buy_page_makes_the_lock(self):
        self._page_makes_the_lock("inscription")

    def test_buy_page_makes_the_lock_runes(self):
        self._page_makes_the_lock("rune")

    def test_buy_page_makes_the_lock_alkanes(self):
        self._page_makes_the_lock("alkane")

    def _page_makes_the_lock(self, kind):
        """A buyer with no reliq at all: the page makes the lock, the vault file downloads, the offer goes out, the
        seller accepts; afterwards reliq import takes the file in and reliq sees the asset in that lock."""
        from tests.fake_public import FakePublic

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

        fake = FakePublic(self.cfg)
        base = fake.start()
        site = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=os.path.join(ROOT, "site")))
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(fake.stop)
        self.addCleanup(site.shutdown)

        if kind == "alkane":
            self.need_alkanes()
            outpoint, amount = self.mint_diesel()
            vid, m = self.lock_in_alkane(outpoint, f"{amount}@2:0")
        else:
            asset = self.inscribe("reliquary page-made lock e2e") if kind == "inscription" else f"100:{self.rune}"
            vid, m = self.lock_in(asset)
        payout = self.bw("getnewaddress", "", "bech32m")
        self.reliq("market", "sell", vid, "--price", "30000", "--payout", payout)
        lst = self.meta(vid)["listing"]

        pay = self.ord.receive()
        for sats in (600, 80_000):
            self.ord.wallet("send", "--fee-rate", "1", pay, f"{sats}sat")
        self.mine()
        url = (f"http://127.0.0.1:{site.server_address[1]}/#buy?"
               + urllib.parse.urlencode({"net": "regtest", "listing": lst["id"], "api": base, "relay": self.relay.url,
                                         "fee": self.fee_addr}))
        vf = os.path.join(self.tmp.name, "page-vault.json")
        opt = {"wallet": "xverse", "api": base, "ordinals": pay, "payment": pay,
               "playwright": os.environ["PLAYWRIGHT_CORE"], "makeLock": {"passphrase": P2, "out": node_path(vf)}}
        if os.environ.get("RELIQ_E2E_SHOTS"):
            opt["shots"] = os.environ["RELIQ_E2E_SHOTS"]
        drv = subprocess.Popen([node_bin(), node_path(os.path.join(ROOT, "web", "test", "e2e-market.mjs")), url,
                                json.dumps(opt)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        offers = []
        for _ in range(360):
            if drv.poll() is not None:
                break
            offers = nostr.Relays([self.relay.url]).query([{"kinds": [market.OFFER_KIND], "#a": [lst["coordinate"]]}])
            if offers:
                break
            time.sleep(0.5)
        if not offers:
            drv.kill()
            self.fail(f"the page made no offer: {drv.stdout.read()[-1500:]}" + drv.stderr.read()[-1500:])
        with open(vf) as f:
            doc = json.load(f)
        new_lock = doc["address"]
        r = self.reliq("market", "offers", vid)
        self.assertRegex(r.stdout, rf"{offers[0]['id']}\s+ok: to {new_lock}")
        self.reliq("market", "accept", vid, offers[0]["id"], stdin="sell\n" + P1 + "\n")
        txid = self.meta(vid)["spend_txid"]
        out, err = drv.communicate(timeout=120)
        lines = [json.loads(l) for l in out.splitlines() if l.startswith("{")]
        self.assertEqual(lines[0], {"offer": "sent", "errors": []}, err[-1500:])
        self.assertEqual(lines[-1].get("accepted"), txid, lines[-1].get("error"))

        # later, on a machine with reliq: import the file, and reliq marks the vault funded
        p = self.reliq_as(self.buyer_home, "import", vf)
        o, e = p.communicate(P2 + "\n", timeout=300)
        self.assertEqual(p.returncode, 0, o + e)
        p = self.reliq_as(self.buyer_home, "market", "buy", "--resume", doc["id"])
        o, e = p.communicate("copied\n", timeout=600)
        self.assertEqual(p.returncode, 0, o + e)
        with open(os.path.join(self.buyer_home, "regtest", doc["id"], "meta.json")) as f:
            bm = json.load(f)
        self.assertEqual((bm["state"], bm["address"], bm["outpoint"], bm["level"]), ("funded", new_lock, f"{txid}:0", 80))
        self.assertEqual(bm["asset"]["kind"], kind)
        if kind == "rune":
            self.assertEqual(self.ord.output_runes(f"{txid}:0"), {self.rune: Decimal(100)})
        if kind == "alkane":
            self.sync_alkanes()
            self.assertEqual(self.alk.at(f"{txid}:0"), {"2:0": amount})


def lst_coord(case, vid):
    return case.meta(vid)["listing"]["coordinate"]


if __name__ == "__main__":
    unittest.main()
