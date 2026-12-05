"""Bitcoin Core through bitcoin-cli."""
import json
import subprocess
import time

from .checks import Refusal

CHAIN = {"mainnet": "main", "testnet": "test", "signet": "signet", "regtest": "regtest"}


class NodeError(Refusal):
    pass


class Node:
    def __init__(self, cfg):
        self.cfg = cfg
        self.network = cfg["network"]

    def call(self, method, *params):
        args = [self.cfg["bitcoin_cli"], *self.cfg["bitcoin_cli_args"], method]
        for p in params:
            args.append(p if isinstance(p, str) else json.dumps(p))
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=600)
        except FileNotFoundError:
            raise NodeError(f"bitcoin-cli not found: {self.cfg['bitcoin_cli']}") from None
        if r.returncode != 0:
            raise NodeError(f"bitcoin-cli {method} failed: {r.stderr.strip()[:300]}")
        out = r.stdout.strip()
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return out

    # ---------------------------------------------------------------- checks
    def check_chain(self):
        chain = self.call("getblockchaininfo")["chain"]
        if chain != CHAIN[self.network]:
            raise NodeError(f"the node is on {chain}, but the network asked for is {self.network}")
        idx = self.call("getindexinfo")
        if "txindex" not in idx:
            raise NodeError("the node needs -txindex (Reliquary looks transactions up by txid)")

    def height(self):
        return self.call("getblockcount")

    def estimate_rate(self):
        """Next-block fee rate in sat/vB, or None when the node has no estimate."""
        r = self.call("estimatesmartfee", 1)
        if not isinstance(r, dict) or "feerate" not in r:
            return None
        return round(r["feerate"] * 100_000, 3)          # BTC/kvB -> sat/vB

    # ---------------------------------------------------------------- lookups
    def scan_address(self, address):
        """Confirmed UTXOs at an address: [{txid, vout, sats}]."""
        r = self.call("scantxoutset", "start", [f"addr({address})"])
        if not r.get("success", False):
            raise NodeError("scantxoutset did not finish")
        return [{"txid": u["txid"], "vout": u["vout"], "sats": round(u["amount"] * 100_000_000)}
                for u in r["unspents"]]

    def raw_tx(self, txid):
        return self.call("getrawtransaction", txid)

    def tx(self, txid):
        return self.call("getrawtransaction", txid, True)

    def tx_or_none(self, txid):
        try:
            return self.tx(txid)
        except NodeError:
            return None

    def txout(self, outpoint, include_mempool=True):
        txid, vout = outpoint.split(":")
        r = self.call("gettxout", txid, int(vout), include_mempool)
        return r or None

    def decode(self, raw_hex):
        return self.call("decoderawtransaction", raw_hex)

    def test_accept(self, raw_hex):
        return self.call("testmempoolaccept", [raw_hex])[0]

    def broadcast(self, raw_hex):
        return self.call("sendrawtransaction", raw_hex)

    def in_mempool(self, txid):
        try:
            self.call("getmempoolentry", txid)
            return True
        except NodeError:
            return False

    # ---------------------------------------------------------------- confirmation
    def mine_if_regtest(self):
        if self.network == "regtest" and self.cfg.get("mine_to"):
            self.call("generatetoaddress", 1, self.cfg["mine_to"])

    def wait_confirmed(self, txid, say=print):
        """Block until txid has a confirmation. On regtest with mine_to set, mines a block first."""
        deadline = time.time() + float(self.cfg["confirm_timeout"])
        tx = self.tx_or_none(txid)
        if tx and tx.get("confirmations", 0) >= 1:
            return tx
        self.mine_if_regtest()
        told = False
        while time.time() < deadline:
            tx = self.tx_or_none(txid)
            if tx and tx.get("confirmations", 0) >= 1:
                return tx
            if not told:
                say(f"waiting for {txid} to confirm ...")
                told = True
            time.sleep(float(self.cfg["poll_interval"]))
        raise NodeError(f"{txid} did not confirm within {self.cfg['confirm_timeout']} s; run the command again later")
