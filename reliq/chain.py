"""The chain, behind one small interface: your own node (bitcoin-cli) or a public Esplora API (mempool.space).

Every method returns plain data in one shape:
  tx(txid)        -> {"txid", "confirmations", "vout": [{"n", "sats", "address"}]} or None
  utxos(address)  -> [{"txid", "vout", "sats", "confirmed"}]   (the public API includes the mempool)
  outspent(op)    -> {"unspent": bool, "sats": int} or None if the output does not exist
"""
import json
import time
import urllib.error
import urllib.request

from . import __version__
from .btc import Node, NodeError
from .checks import Refusal
from .tx import parse

GENESIS = {
    "mainnet": "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f",
    "testnet": "000000000933ea01ad0ee984209779baaec3ced90fa3f408719526f8d77f4943",
    "signet": "00000008819873e925422c1ff0f99f7cc9bbb232af63a077a480a3633bee1ef6",
    "regtest": "0f9188f13cb7b2c71f2a335e3a4fc328bf5beb436012afca590b1a11466e2206",
}
DEFAULT_ESPLORA = {
    "mainnet": "https://mempool.space/api",
    "signet": "https://mempool.space/signet/api",
    "testnet": "https://mempool.space/testnet/api",
}
USER_AGENT = f"reliquary/{__version__}"


class ChainError(Refusal):
    pass


def http(method, url, body=None, accept="application/json", tries=4, timeout=30, headers=None):
    """One HTTP call with retries on 429 / 5xx / network errors. Returns (status, text)."""
    data = body.encode() if isinstance(body, str) else body
    last = None
    for i in range(tries):
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Accept": accept, "User-Agent": USER_AGENT,
                                              **({"Content-Type": "text/plain"} if data is not None else {}),
                                              **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")
            if e.code == 429 or e.code >= 500:
                last = f"HTTP {e.code}"
                time.sleep(1.5 * (i + 1))
                continue
            return e.code, text
        except (urllib.error.URLError, OSError) as e:
            last = str(e)
            time.sleep(1.5 * (i + 1))
    raise ChainError(f"{url.split('?')[0]}: not reachable ({last})")


class NodeChain:
    """Your own Bitcoin Core, through bitcoin-cli."""
    kind = "node"

    def __init__(self, cfg):
        self.cfg = cfg
        self.network = cfg["network"]
        self.node = Node(cfg)

    def check_chain(self):
        self.node.check_chain()

    def height(self):
        return self.node.height()

    def estimate_rate(self):
        return self.node.estimate_rate()

    def utxos(self, address):
        return [dict(u, confirmed=True) for u in self.node.scan_address(address)]

    def tx(self, txid):
        t = self.node.tx_or_none(txid)
        if not t:
            return None
        return {"txid": t["txid"], "confirmations": t.get("confirmations", 0),
                "vout": [{"n": o["n"], "sats": round(o["value"] * 100_000_000),
                          "address": o["scriptPubKey"].get("address")} for o in t["vout"]]}

    def raw_tx(self, txid):
        return self.node.raw_tx(txid)

    def outspent(self, outpoint):
        o = self.node.txout(outpoint, include_mempool=True)
        if o:
            return {"unspent": True, "sats": round(o["value"] * 100_000_000)}
        t = self.tx(outpoint.split(":")[0])
        n = int(outpoint.split(":")[1])
        if not t or n >= len(t["vout"]):
            return None
        return {"unspent": False, "sats": t["vout"][n]["sats"]}

    def test_accept(self, raw):
        r = self.node.test_accept(raw)
        return {"allowed": bool(r.get("allowed")), "reason": r.get("reject-reason")}

    def broadcast(self, raw):
        return self.node.broadcast(raw)

    def mine_if_regtest(self):
        self.node.mine_if_regtest()

    def wait_confirmed(self, txid, say=print):
        t = self.node.wait_confirmed(txid, say)
        return self.tx(t["txid"])


class EsploraChain:
    """A public Esplora API such as mempool.space. You trust it for what it reports; it never sees a secret."""
    kind = "public"

    def __init__(self, cfg):
        self.cfg = cfg
        self.network = cfg["network"]
        self.url = (cfg.get("esplora_url") or DEFAULT_ESPLORA.get(self.network) or "").rstrip("/")
        if not self.url:
            raise ChainError(f"no esplora_url configured for {self.network}")

    def _get(self, path, missing_ok=False, text=False):
        code, body = http("GET", self.url + path)
        if code == 404 and missing_ok:
            return None
        if code != 200:
            raise ChainError(f"{self.url}{path}: HTTP {code} {body[:200]}")
        if text:
            return body.strip()
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            raise ChainError(f"{self.url}{path}: not JSON") from None

    def check_chain(self):
        h = self._get("/block-height/0", text=True)
        if h != GENESIS[self.network]:
            raise ChainError(f"{self.url} is not a {self.network} API (genesis {h[:16]}...)")

    def height(self):
        return int(self._get("/blocks/tip/height", text=True))

    def estimate_rate(self):
        r = self._get("/v1/fees/recommended", missing_ok=True)
        if r and r.get("fastestFee"):
            return float(r["fastestFee"])
        r = self._get("/fee-estimates", missing_ok=True)       # plain Esplora
        if r and r.get("1"):
            return round(float(r["1"]), 3)
        return None

    def utxos(self, address):
        return [{"txid": u["txid"], "vout": u["vout"], "sats": u["value"],
                 "confirmed": bool(u.get("status", {}).get("confirmed"))}
                for u in self._get(f"/address/{address}/utxo")]

    def tx(self, txid):
        t = self._get(f"/tx/{txid}", missing_ok=True)
        if not t:
            return None
        st = t.get("status", {})
        conf = (self.height() - st["block_height"] + 1) if st.get("confirmed") else 0
        return {"txid": t["txid"], "confirmations": conf,
                "vout": [{"n": i, "sats": o["value"], "address": o.get("scriptpubkey_address")}
                         for i, o in enumerate(t["vout"])]}

    def raw_tx(self, txid):
        raw = self._get(f"/tx/{txid}/hex", text=True)
        if parse(raw, self.network)["txid"] != txid:           # never trust a raw tx we did not hash
            raise ChainError(f"the API returned a transaction that does not hash to {txid}")
        return raw

    def outspent(self, outpoint):
        txid, n = outpoint.split(":")
        t = self.tx(txid)
        if not t or int(n) >= len(t["vout"]):
            return None
        s = self._get(f"/tx/{txid}/outspend/{n}")
        return {"unspent": not s.get("spent"), "sats": t["vout"][int(n)]["sats"]}

    def test_accept(self, raw):
        return None                                            # not offered by public APIs

    def broadcast(self, raw):
        code, body = http("POST", self.url + "/tx", body=raw, accept="text/plain", tries=2)
        if code != 200:
            raise ChainError(f"broadcast refused: {body.strip()[:300]}")
        return body.strip()

    def mine_if_regtest(self):
        if self.network == "regtest" and self.cfg.get("mine_to"):
            Node(self.cfg).call("generatetoaddress", 1, self.cfg["mine_to"])

    def wait_confirmed(self, txid, say=print):
        deadline = time.time() + float(self.cfg["confirm_timeout"])
        t = self.tx(txid)
        if t and t["confirmations"] >= 1:
            return t
        self.mine_if_regtest()
        told = False
        while time.time() < deadline:
            t = self.tx(txid)
            if t and t["confirmations"] >= 1:
                return t
            if not told:
                say(f"waiting for {txid} to confirm (Ctrl-C is safe; run the same command again later) ...")
                told = True
            time.sleep(max(float(self.cfg["poll_interval"]), 1.0 if self.network != "regtest" else 0.2))
        raise ChainError(f"{txid} did not confirm within {self.cfg['confirm_timeout']} s; run the command again later")


def make_chain(cfg):
    backend = cfg.get("backend") or ("node" if cfg["network"] == "regtest" else "public")
    if backend == "node":
        return NodeChain(cfg)
    if backend == "public":
        return EsploraChain(cfg)
    raise Refusal(f"unknown backend {backend!r}; node or public")


__all__ = ["make_chain", "NodeChain", "EsploraChain", "ChainError", "NodeError", "http"]
