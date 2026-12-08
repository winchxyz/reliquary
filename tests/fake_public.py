"""A local stand-in for the public APIs reliq uses on mainnet, backed by the regtest node and ord server.

Serves, in the shapes the real services return (checked against them on 4 December 2026):
  /esplora/...   mempool.space / Esplora: block-height/0, blocks/tip/height, v1/fees/recommended,
                 address/<a>/utxo, tx/<id>, tx/<id>/hex, tx/<id>/outspend/<n>, POST tx
  /unisat/...    UniSat open API: v1/indexer/inscription/info/<id>, v1/indexer/runes/utxo/<txid>/<vout>/balance,
                 alkanes: v1/indexer/alkanes/status, v1/indexer/alkanes/utxo/<txid>/<vout>/balance,
                 v1/indexer/address/<a>/alkanes/<id>/utxo (from the stand's metashrew indexer, cfg alkanes_url)
  /xverse/...    Xverse API: v1/ordinals/inscriptions/<id>, v2/address/<a>/ordinal-utxo, v1/runes/<NAME>
  /wallet/...    not a public service: a stand-in for a browser wallet (sign a PSBT with the stand's ord wallet)
Only for tests. Start with FakePublic(cfg).start() -> base URL.
"""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from reliq.btc import Node, NodeError
from reliq.ordx import Ord
from reliq.alkanes import Alkanes


class FakePublic:
    def __init__(self, cfg):
        self.node = Node(cfg)
        self.ord = Ord(cfg)
        self.alk = Alkanes(cfg, "regtest") if cfg.get("alkanes_url") else None
        self.server = None
        self.down = set()             # names of services to answer 503 (to test failures)
        self.scan_lock = threading.Lock()

    def start(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                data = (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                try:
                    code, body, ctype = fake.get(self.path)
                except NodeError as e:
                    code, body, ctype = 404, str(e), "text/plain"
                self._send(code, body, ctype)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(n).decode().strip()
                if self.path == "/wallet/sign":
                    try:
                        self._send(200, fake.wallet_sign(raw))
                    except NodeError as e:
                        self._send(400, {"error": str(e)})
                elif self.path == "/esplora/tx" and "esplora" not in fake.down:
                    try:
                        self._send(200, fake.node.broadcast(raw), "text/plain")
                    except NodeError as e:
                        self._send(400, f"sendrawtransaction RPC error: {e}", "text/plain")
                else:
                    self._send(404, "not found", "text/plain")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self):
        if self.server:
            self.server.shutdown()

    # ---------------------------------------------------------------- routing
    def get(self, path):
        service = path.split("/")[1]
        if service in self.down:
            return 503, "down", "text/plain"
        rest = path[len(service) + 1:]
        if service == "esplora":
            return self.esplora(rest)
        if service == "unisat":
            return self.unisat(rest)
        if service == "xverse":
            return self.xverse(rest)
        if service == "wallet":
            return self.wallet(rest)
        return 404, "not found", "text/plain"

    def _spender(self, txid, vout):
        """Esplora names the spending transaction; the node finds it in the mempool or the last blocks."""
        r = self.node.call("gettxspendingprevout", [{"txid": txid, "vout": vout}])
        if r and r[0].get("spendingtxid"):
            return {"txid": r[0]["spendingtxid"]}
        h = self.node.height()
        for height in range(h, max(0, h - 50), -1):
            block = self.node.call("getblock", self.node.call("getblockhash", height), 2)
            for t in block["tx"]:
                if any(i.get("txid") == txid and i.get("vout") == vout for i in t["vin"]):
                    return {"txid": t["txid"], "status": {"confirmed": True, "block_height": height}}
        return {}

    def _tx_json(self, txid):
        t = self.node.call("getrawtransaction", txid, True)
        status = {"confirmed": False}
        if t.get("blockhash"):
            h = self.node.call("getblockheader", t["blockhash"])["height"]
            status = {"confirmed": True, "block_height": h, "block_hash": t["blockhash"]}
        return {"txid": t["txid"], "vout": [{"value": round(o["value"] * 100_000_000),
                                             "scriptpubkey": o["scriptPubKey"]["hex"],
                                             "scriptpubkey_address": o["scriptPubKey"].get("address")}
                                            for o in t["vout"]], "status": status}

    def _address_utxos(self, addr):
        with self.scan_lock:   # bitcoind runs one scantxoutset at a time; the real service has no such limit
            scanned = self.node.scan_address(addr)
        out = [{"txid": u["txid"], "vout": u["vout"], "value": u["sats"], "status": {"confirmed": True}}
               for u in scanned]
        spent = set()
        for txid in self.node.call("getrawmempool"):
            t = self.node.call("getrawtransaction", txid, True)
            spent |= {f"{i['txid']}:{i['vout']}" for i in t["vin"] if "txid" in i}
            for o in t["vout"]:
                if o["scriptPubKey"].get("address") == addr:
                    out.append({"txid": txid, "vout": o["n"], "value": round(o["value"] * 100_000_000),
                                "status": {"confirmed": False}})
        return [u for u in out if f"{u['txid']}:{u['vout']}" not in spent]

    def esplora(self, p):
        if p == "/block-height/0":
            return 200, self.node.call("getblockhash", 0), "text/plain"
        if p == "/blocks/tip/height":
            return 200, str(self.node.height()), "text/plain"
        if p == "/v1/fees/recommended":
            return 200, {"fastestFee": 1, "halfHourFee": 1, "hourFee": 1, "economyFee": 1, "minimumFee": 1}, \
                "application/json"
        m = re.fullmatch(r"/address/([a-z0-9]+)", p)
        if m:
            # tx_count stands in for Esplora's: here it counts the outputs the address has now (enough for tests)
            n = len(self._address_utxos(m.group(1)))
            return 200, {"address": m.group(1), "chain_stats": {"tx_count": n}, "mempool_stats": {"tx_count": 0}},                 "application/json"
        m = re.fullmatch(r"/address/([a-z0-9]+)/utxo", p)
        if m:
            return 200, self._address_utxos(m.group(1)), "application/json"
        m = re.fullmatch(r"/tx/([0-9a-f]{64})", p)
        if m:
            return 200, self._tx_json(m.group(1)), "application/json"
        m = re.fullmatch(r"/tx/([0-9a-f]{64})/hex", p)
        if m:
            return 200, self.node.raw_tx(m.group(1)), "text/plain"
        m = re.fullmatch(r"/tx/([0-9a-f]{64})/outspend/(\d+)", p)
        if m:
            o = self.node.call("gettxout", m.group(1), int(m.group(2)), True)
            if o:
                return 200, {"spent": False}, "application/json"
            return 200, {"spent": True, **self._spender(m.group(1), int(m.group(2)))}, "application/json"
        return 404, "not found", "text/plain"

    def unisat(self, p):
        m = re.fullmatch(r"/v1/indexer/inscription/info/([0-9a-f]{64}i\d+)", p)
        if m:
            loc = self.ord.inscription(m.group(1))
            if not loc:
                return 200, {"code": -1, "msg": "inscription not found", "data": None}, "application/json"
            txid, vout = loc["outpoint"].split(":")
            ins = []
            for iid in self.ord.output_inscriptions(loc["outpoint"]):
                ins.append({"inscriptionId": iid, "offset": self.ord.inscription(iid)["offset"]})
            utxo = {"txid": txid, "vout": int(vout), "satoshi": loc["value"], "address": loc["address"],
                    "inscriptionsCount": len(ins), "inscriptions": ins}
            return 200, {"code": 0, "msg": "ok", "data": {"utxo": utxo, "address": loc["address"]}}, \
                "application/json"
        m = re.fullmatch(r"/v1/indexer/runes/utxo/([0-9a-f]{64})/(\d+)/balance", p)
        if m:
            d = self.ord.output(f"{m.group(1)}:{m.group(2)}") or {}
            r = d.get("runes") or {}
            if isinstance(r, list):
                r = {k: v for k, v in r}
            data = [{"rune": k.replace("•", ""), "spacedRune": k, "amount": str(v["amount"]),
                     "divisibility": v.get("divisibility", 0), "symbol": v.get("symbol")} for k, v in r.items()]
            return 200, {"code": 0, "data": data}, "application/json"
        if self.alk and p.startswith("/v1/indexer/") and "/alkanes" in p:
            return self.unisat_alkanes(p)
        return 404, "not found", "text/plain"

    def unisat_alkanes(self, p):
        ok = lambda data: (200, {"code": 0, "msg": "ok", "data": data}, "application/json")  # noqa: E731
        listed = lambda sheet: [{"alkaneid": k, "amount": str(v), "type": "token"} for k, v in sheet.items()]  # noqa: E731
        if p == "/v1/indexer/alkanes/status":
            return ok({"bestHeight": self.alk.height()})
        m = re.fullmatch(r"/v1/indexer/alkanes/utxo/([0-9a-f]{64})/(\d+)/balance", p)
        if m:
            return ok(listed(self.alk.at(f"{m.group(1)}:{m.group(2)}")))
        m = re.fullmatch(r"/v1/indexer/address/([a-z0-9]+)/alkanes/(\d+:\d+)/utxo\?start=(\d+)&limit=(\d+)", p)
        if m:
            found = []
            for u in self._address_utxos(m.group(1)):
                sheet = self.alk.at(f"{u['txid']}:{u['vout']}")
                if m.group(2) in sheet:
                    found.append({"address": m.group(1), "satoshi": u["value"], "txid": u["txid"], "vout": u["vout"],
                                  "alkanes": listed(sheet)})
            start, limit = int(m.group(3)), int(m.group(4))
            return ok({"total": len(found), "start": start, "utxo": found[start:start + limit]})
        return 404, "not found", "text/plain"

    def xverse(self, p):
        m = re.fullmatch(r"/v2/address/([a-z0-9]+)/ordinal-utxo\?offset=(\d+)&limit=(\d+)", p)
        if m:
            utxos = self._address_utxos(m.group(1))
            off, lim = int(m.group(2)), int(m.group(3))
            results = []
            for u in utxos[off:off + lim]:
                d = self.ord.output(f"{u['txid']}:{u['vout']}") or {}
                ranges = []
                for iid in d.get("inscriptions") or []:
                    loc = self.ord.inscription(iid)
                    ranges.append({"offset": loc["offset"], "inscriptions": [{"id": iid}]})
                runes = d.get("runes") or {}
                runes = list(runes.items()) if isinstance(runes, dict) else runes
                runes = [[k, {"amount": v["amount"], "divisibility": v.get("divisibility", 0),
                              "rune_id": self.ord.get(f"/rune/{k.replace(chr(0x2022), '')}")["id"]}] for k, v in runes]
                results.append({"txid": u["txid"], "vout": u["vout"], "value": u["value"],
                                "block_height": 1 if u["status"]["confirmed"] else None,
                                "sat_ranges": ranges, "runes": runes})
            return 200, {"limit": lim, "offset": off, "total": len(utxos), "results": results}, "application/json"
        m = re.fullmatch(r"/v1/runes/([A-Z]+)", p)
        if m:
            d = self.ord.get(f"/rune/{m.group(1)}", missing_ok=True)
            if not d:
                return 404, {"message": "not found"}, "application/json"
            e = d["entry"]
            return 200, {"id": d["id"], "entry": {"divisibility": e["divisibility"], "spaced_rune": e["spaced_rune"]}},                 "application/json"
        m = re.fullmatch(r"/v1/ordinals/inscriptions/([0-9a-f]{64}i\d+)", p)
        if m:
            loc = self.ord.inscription(m.group(1))
            if not loc:
                return 404, {"message": "not found"}, "application/json"
            return 200, {"id": m.group(1), "address": loc["address"], "output": loc["outpoint"],
                         "offset": loc["offset"], "location": f"{loc['outpoint']}:{loc['offset']}"}, \
                "application/json"
        return 404, "not found", "text/plain"

    # ---------------------------------------------------------------- the stand-in browser wallet
    def _wallet_node(self):
        cfg = dict(self.node.cfg)
        cfg["bitcoin_cli_args"] = self.node.cfg["bitcoin_cli_args"] + ["-rpcwallet=ord"]
        return Node(cfg)

    def wallet(self, p):
        m = re.fullmatch(r"/account/([a-z0-9]+)", p)
        if m:
            info = self._wallet_node().call("getaddressinfo", m.group(1))
            return 200, {"address": m.group(1), "publicKey": info.get("pubkey", "")}, "application/json"
        return 404, "not found", "text/plain"

    def wallet_sign(self, psbt_b64):
        # a market offer asks for SIGHASH_SINGLE in the PSBT (and leaves the seller's input to the seller)
        hashes = {i.get("sighash") for i in self.node.call("decodepsbt", psbt_b64)["inputs"]} - {None}
        if hashes == {"SINGLE"}:
            return {"psbt": self._wallet_node().call("walletprocesspsbt", psbt_b64, True, "SINGLE", True, True)["psbt"]}
        signed = self._wallet_node().call("walletprocesspsbt", psbt_b64, True, "ALL", True, True)
        if not signed.get("complete"):
            raise NodeError("the wallet could not sign every input")
        return {"psbt": signed["psbt"]}
