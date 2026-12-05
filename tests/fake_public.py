"""A local stand-in for the public APIs reliq uses on mainnet, backed by the regtest node and ord server.

Serves, in the shapes the real services return (checked against them on 4 December 2026):
  /esplora/...   mempool.space / Esplora: block-height/0, blocks/tip/height, v1/fees/recommended,
                 address/<a>/utxo, tx/<id>, tx/<id>/hex, tx/<id>/outspend/<n>, POST tx
  /unisat/...    UniSat open API: v1/indexer/inscription/info/<id>, v1/indexer/runes/utxo/<txid>/<vout>/balance
  /xverse/...    Xverse API: v1/ordinals/inscriptions/<id>
Only for tests. Start with FakePublic(cfg).start() -> base URL.
"""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from reliq.btc import Node, NodeError
from reliq.ordx import Ord


class FakePublic:
    def __init__(self, cfg):
        self.node = Node(cfg)
        self.ord = Ord(cfg)
        self.server = None
        self.down = set()             # names of services to answer 503 (to test failures)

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
                if self.path == "/esplora/tx" and "esplora" not in fake.down:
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
        return 404, "not found", "text/plain"

    def _tx_json(self, txid):
        t = self.node.call("getrawtransaction", txid, True)
        status = {"confirmed": False}
        if t.get("blockhash"):
            h = self.node.call("getblockheader", t["blockhash"])["height"]
            status = {"confirmed": True, "block_height": h, "block_hash": t["blockhash"]}
        return {"txid": t["txid"], "vout": [{"value": round(o["value"] * 100_000_000),
                                             "scriptpubkey_address": o["scriptPubKey"].get("address")}
                                            for o in t["vout"]], "status": status}

    def esplora(self, p):
        if p == "/block-height/0":
            return 200, self.node.call("getblockhash", 0), "text/plain"
        if p == "/blocks/tip/height":
            return 200, str(self.node.height()), "text/plain"
        if p == "/v1/fees/recommended":
            return 200, {"fastestFee": 1, "halfHourFee": 1, "hourFee": 1, "economyFee": 1, "minimumFee": 1}, \
                "application/json"
        m = re.fullmatch(r"/address/([a-z0-9]+)/utxo", p)
        if m:
            addr = m.group(1)
            out = [{"txid": u["txid"], "vout": u["vout"], "value": u["sats"], "status": {"confirmed": True}}
                   for u in self.node.scan_address(addr)]
            for txid in self.node.call("getrawmempool"):
                t = self.node.call("getrawtransaction", txid, True)
                for o in t["vout"]:
                    if o["scriptPubKey"].get("address") == addr:
                        out.append({"txid": txid, "vout": o["n"], "value": round(o["value"] * 100_000_000),
                                    "status": {"confirmed": False}})
            return 200, out, "application/json"
        m = re.fullmatch(r"/tx/([0-9a-f]{64})", p)
        if m:
            return 200, self._tx_json(m.group(1)), "application/json"
        m = re.fullmatch(r"/tx/([0-9a-f]{64})/hex", p)
        if m:
            return 200, self.node.raw_tx(m.group(1)), "text/plain"
        m = re.fullmatch(r"/tx/([0-9a-f]{64})/outspend/(\d+)", p)
        if m:
            o = self.node.call("gettxout", m.group(1), int(m.group(2)), True)
            return 200, {"spent": not o}, "application/json"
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
        return 404, "not found", "text/plain"

    def xverse(self, p):
        m = re.fullmatch(r"/v1/ordinals/inscriptions/([0-9a-f]{64}i\d+)", p)
        if m:
            loc = self.ord.inscription(m.group(1))
            if not loc:
                return 404, {"message": "not found"}, "application/json"
            return 200, {"id": m.group(1), "address": loc["address"], "output": loc["outpoint"],
                         "offset": loc["offset"], "location": f"{loc['outpoint']}:{loc['offset']}"}, \
                "application/json"
        return 404, "not found", "text/plain"
