"""ord: the server's JSON API for verification, the wallet CLI for deposits."""
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

from .checks import Refusal

INSCRIPTION_RE = re.compile(r"^[0-9a-f]{64}i\d+$")
RUNE_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?):([A-Z•.]+)$")
BTC_RE = re.compile(r"^([0-9]+)sat$|^([0-9]+(?:\.[0-9]{1,8})?)btc$")


class OrdError(Refusal):
    pass


def rune_key(name):
    """Compare rune names without spacers."""
    return name.replace("•", "").replace(".", "").upper()


def parse_asset(text):
    """'<txid>i<n>' -> inscription; 'AMOUNT:RUNE' -> rune; '50000sat' or '0.0005btc' -> plain bitcoin."""
    text = text.strip()
    if INSCRIPTION_RE.match(text):
        return {"kind": "inscription", "id": text}
    m = BTC_RE.match(text.lower())
    if m:
        sats = int(m.group(1)) if m.group(1) else int(Decimal(m.group(2)) * 100_000_000)
        if sats <= 0:
            raise Refusal("the amount of bitcoin must be positive")
        return {"kind": "btc", "sats": sats}
    m = RUNE_RE.match(text)
    if m:
        try:
            amount = Decimal(m.group(1))
        except InvalidOperation:
            raise Refusal(f"bad rune amount in {text!r}") from None
        if amount <= 0:
            raise Refusal("rune amount must be positive")
        return {"kind": "rune", "rune": rune_key(m.group(2)), "amount": str(amount)}
    from .alkanes import parse_alkane
    alk = parse_alkane(text)
    if alk:
        return alk
    raise Refusal(f"--asset must be an inscription id (<txid>i<n>), AMOUNT:RUNE, AMOUNT@BLOCK:TX for an alkane, "
                  f"or an amount of bitcoin such as 50000sat, got {text!r}")


def asset_label(asset):
    if asset["kind"] == "inscription":
        return asset["id"]
    if asset["kind"] == "btc":
        return f"{asset['sats']}sat"
    if asset["kind"] == "alkane":
        return f"{asset['amount']}@{asset['id']}"
    return f"{asset['amount']}:{asset['rune']}"


class Ord:
    def __init__(self, cfg):
        self.cfg = cfg
        self.url = cfg["ord_url"].rstrip("/")

    # ---------------------------------------------------------------- server
    def get(self, path, missing_ok=False):
        req = urllib.request.Request(self.url + path, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode()
        except urllib.error.HTTPError as e:
            if e.code == 404 and missing_ok:
                return None
            raise OrdError(f"ord server {path}: HTTP {e.code}") from None
        except (urllib.error.URLError, OSError) as e:
            raise OrdError(f"ord server at {self.url} not reachable: {e}") from None
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body.strip()

    def wait_synced(self, height, timeout=180):
        deadline = time.time() + timeout
        while time.time() < deadline:
            h = self.get("/blockheight")
            if isinstance(h, (int, str)) and int(h) >= height:
                return
            time.sleep(0.5)
        raise OrdError(f"ord's index did not reach height {height} within {timeout} s")

    def inscription(self, iid):
        """(outpoint, offset, address, value) of an inscription, or None if ord does not know it."""
        d = self.get(f"/inscription/{iid}", missing_ok=True)
        if not d:
            return None
        txid, vout, offset = d["satpoint"].split(":")
        return {"outpoint": f"{txid}:{vout}", "offset": int(offset), "address": d.get("address"),
                "value": d.get("value")}

    def output(self, outpoint):
        return self.get(f"/output/{outpoint}", missing_ok=True)

    def output_runes(self, outpoint):
        """{RUNE: Decimal amount in display units} of an output."""
        d = self.output(outpoint) or {}
        r = d.get("runes") or {}
        if isinstance(r, list):
            r = {k: v for k, v in r}
        out = {}
        for name, v in r.items():
            if isinstance(v, dict):
                amt = Decimal(str(v["amount"])) / (Decimal(10) ** int(v.get("divisibility", 0)))
            else:
                amt = Decimal(str(v))
            out[rune_key(name)] = amt
        return out

    def output_inscriptions(self, outpoint):
        d = self.output(outpoint) or {}
        return list(d.get("inscriptions") or [])

    # ---------------------------------------------------------------- wallet
    def wallet(self, *args, timeout=600):
        cmd = [self.cfg["ord"], *self.cfg["ord_args"], "wallet", "--server-url", self.url, *args]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            raise OrdError(f"ord not found: {self.cfg['ord']}") from None
        if r.returncode != 0:
            raise OrdError(f"ord wallet {args[0]} failed: {r.stderr.strip()[:400]}")
        try:
            return json.loads(r.stdout)
        except json.JSONDecodeError:
            raise OrdError(f"ord wallet {args[0]}: output is not JSON") from None

    def wallet_has(self, asset):
        if asset["kind"] == "inscription":
            return any(i.get("inscription") == asset["id"] for i in self.wallet("inscriptions"))
        if asset["kind"] == "btc":
            return int(self.wallet("balance").get("cardinal") or 0) >= asset["sats"]
        if asset["kind"] != "rune":
            raise Refusal(f"ord's wallet does not hold {asset['kind']}s; deposit from your own wallet")
        bal = self.wallet("balance").get("runes") or {}
        have = {rune_key(k): Decimal(str(v)) for k, v in bal.items()}
        return have.get(asset["rune"], Decimal(0)) >= Decimal(asset["amount"])

    def wallet_rune_balance(self, rune):
        bal = self.wallet("balance").get("runes") or {}
        return {rune_key(k): Decimal(str(v)) for k, v in bal.items()}.get(rune, Decimal(0))

    def send(self, asset, address, postage, fee_rate):
        """ord wallet send; returns the txid. The postage sets the lock output's value (the fee reserve)."""
        if asset["kind"] == "alkane":
            raise Refusal("ord's wallet does not know alkanes; deposit from your own wallet")
        if asset["kind"] == "btc":                 # plain bitcoin: the amount is the lock output's value
            r = self.wallet("send", "--fee-rate", f"{fee_rate:g}", address, f"{asset['sats']}sat")
        else:
            what = asset["id"] if asset["kind"] == "inscription" else f"{asset['amount']}:{asset['rune']}"
            r = self.wallet("send", "--fee-rate", f"{fee_rate:g}", "--postage", f"{int(postage)}sat", address, what)
        txid = r.get("txid")
        if not (isinstance(txid, str) and re.fullmatch(r"[0-9a-f]{64}", txid)):
            raise OrdError("ord wallet send returned no txid")
        return txid

    def receive(self):
        r = self.wallet("receive")
        return r["addresses"][0]
