"""The deposit page's transaction on regtest: web/src/deposit.js builds the PSBT, a real wallet signs it.

The wallet is the stand's ord wallet inside Bitcoin Core (walletprocesspsbt), which plays UniSat or Xverse.
ord then says where the asset went. The full flow runs through `reliq in` with an external deposit, then out.

Needs the regtest stand (see tests/test_regtest.py) and Node.js (RELIQ_NODE, default `node`, or Windows' node.exe
from WSL).
"""
import json
import os
import shutil
import subprocess
import unittest
from decimal import Decimal

from tests.test_public import P1, Public, _read

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIN_NODE = "/mnt/c/Program Files/nodejs/node.exe"


def node_bin():
    if os.environ.get("RELIQ_NODE"):
        return os.environ["RELIQ_NODE"]
    if shutil.which("node"):
        return "node"
    if os.path.exists(WIN_NODE):
        return WIN_NODE
    return None


def node_path(p):
    """A path node can open: Windows' node.exe needs a Windows path."""
    if node_bin() == WIN_NODE:
        return subprocess.run(["wslpath", "-w", p], capture_output=True, text=True, check=True).stdout.strip()
    return p


@unittest.skipUnless(node_bin(), "needs Node.js")
class DepositPage(Public):
    def build(self, opts):
        r = subprocess.run([node_bin(), node_path(os.path.join(ROOT, "web", "test", "build-cli.mjs"))],
                           input=json.dumps(opts), capture_output=True, text=True, timeout=60)
        out = json.loads(r.stdout or "{}")
        if r.returncode != 0:
            raise AssertionError(f"builder refused: {out.get('error') or r.stderr}")
        return out

    def sign_and_send(self, psbt_b64):
        w = dict(self.cfg)
        w["bitcoin_cli_args"] = self.cfg["bitcoin_cli_args"] + ["-rpcwallet=ord"]
        from reliq.btc import Node
        signed = Node(w).call("walletprocesspsbt", psbt_b64, True, "ALL")
        self.assertTrue(signed["complete"], signed)
        raw = signed["hex"]
        acc = self.node.test_accept(raw)
        self.assertTrue(acc["allowed"], acc)
        return self.node.broadcast(raw), raw

    def wallet_outputs(self):
        return self.ord.wallet("outputs")

    def payment_utxos(self):
        confirmed = {f"{u['txid']}:{u['vout']}" for u in self._listunspent()}
        clean = [o for o in self.wallet_outputs()
                 if not o.get("inscriptions") and not o.get("runes") and o["output"] in confirmed and o["amount"] >= 20_000]
        clean.sort(key=lambda o: -o["amount"])
        return [{"txid": o["output"].split(":")[0], "vout": int(o["output"].split(":")[1]), "value": o["amount"],
                 "address": o["address"]} for o in clean[:3]]

    def _listunspent(self):
        w = dict(self.cfg)
        w["bitcoin_cli_args"] = self.cfg["bitcoin_cli_args"] + ["-rpcwallet=ord"]
        from reliq.btc import Node
        return Node(w).call("listunspent", 1)

    def page_deposit_inscription(self, iid):
        def go(lock, reserve):
            loc = self.ord.inscription(iid)
            txid, vout = loc["outpoint"].split(":")
            others = [i for i in self.ord.output_inscriptions(loc["outpoint"]) if i != iid]
            opts = {"network": "regtest", "lock": lock, "reserve": reserve, "feeRate": 2, "kind": "inscription",
                    "asset": {"utxo": {"txid": txid, "vout": int(vout), "value": loc["value"], "address": loc["address"]},
                              "offset": loc["offset"], "othersInUtxo": bool(others),
                              "runesInUtxo": bool(self.ord.output_runes(loc["outpoint"]))},
                    "payment": self.payment_utxos(), "paymentAddress": self.ord.receive(),
                    "ordinalsAddress": self.ord.receive()}
            r = self.build(opts)
            self.assertEqual(r["outputs"][0], {"address": lock, "value": reserve, "role": "lock"})
            self.deposit_txid, _ = self.sign_and_send(r["psbtBase64"])
        return go

    def page_deposit_rune(self, amount):
        def go(lock, reserve):
            rune_id = self.ord.get(f"/rune/{self.rune}")["id"]
            utxos = []
            for o in self.wallet_outputs():
                r = {k.replace("•", ""): v for k, v in (o.get("runes") or {}).items()}
                if self.rune in r and not o.get("inscriptions"):
                    raw = self.ord.output(o["output"])["runes"]
                    raw = {k.replace("•", ""): v for k, v in (raw.items() if isinstance(raw, dict) else raw)}
                    utxos.append({"txid": o["output"].split(":")[0], "vout": int(o["output"].split(":")[1]),
                                  "value": o["amount"], "address": o["address"],
                                  "runeAmount": str(raw[self.rune]["amount"]), "otherRunes": len(r) > 1})
            self.assertTrue(utxos, "the stand's wallet holds no usable rune UTXO")
            opts = {"network": "regtest", "lock": lock, "reserve": reserve, "feeRate": 2, "kind": "rune",
                    "asset": {"runeId": rune_id, "amount": str(amount), "utxos": utxos},
                    "payment": self.payment_utxos(), "paymentAddress": self.ord.receive(),
                    "ordinalsAddress": self.ord.receive()}
            r = self.build(opts)
            self.assertIsNotNone(r["runestone"])
            self.deposit_txid, _ = self.sign_and_send(r["psbtBase64"])
        return go

    # the inherited Public tests run here too with the ord-wallet deposit; skip them in this class
    test_external_inscription_round_trip = None
    test_external_rune = None
    test_one_indexer_down_is_enough_one_disagreeing_is_not = None
    test_interrupted_wait_resumes_and_second_deposit_is_refused = None

    def test_page_inscription_deposit_then_out(self):
        iid = self.inscribe("reliquary page 1")
        link, out, _ = self.lock_in_external(iid, self.page_deposit_inscription(iid))
        (vid,) = self.vaults()
        m = self.meta(vid)
        self.assertEqual((m["state"], m["offset"], m["value"]), ("funded", 0, 10_000))
        self.assertEqual(m["fund_txid"], self.deposit_txid)
        loc = self.ord.inscription(iid)
        self.assertEqual((loc["outpoint"], loc["address"], loc["offset"]), (m["outpoint"], link["lock"], 0))
        dest = self.ord.receive()
        self.reliq("out", vid, "--to", dest, stdin=f"{P1}\n")
        loc = self.ord.inscription(iid)
        self.assertEqual((loc["address"], loc["offset"]), (dest, 0))

    def test_page_rune_deposit_partial_amount(self):
        before = self.ord.wallet_rune_balance(self.rune)
        link, out, _ = self.lock_in_external(f"7:{self.rune}", self.page_deposit_rune(7))
        (vid,) = self.vaults()
        m = self.meta(vid)
        self.assertEqual(m["state"], "funded")
        self.assertEqual(self.ord.output_runes(m["outpoint"]), {self.rune: Decimal(7)})
        # the rest of the rune came back to the wallet, nothing was burned
        self.assertEqual(self.ord.wallet_rune_balance(self.rune), before - 7)
        tx = self.node.tx(self.deposit_txid)
        self.assertEqual(tx["vout"][-1]["scriptPubKey"]["type"], "nulldata")
        dest = self.ord.receive()
        self.reliq("out", vid, "--to", dest, stdin=f"{P1}\n")
        self.assertEqual(self.ord.wallet_rune_balance(self.rune), before)


if __name__ == "__main__":
    unittest.main()
