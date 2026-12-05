"""Where is the asset? Asked of an ord server you run, or of public indexers (UniSat and Xverse) that must agree.

Two methods, both waiting until the indexers report the expected place or a timeout:
  wait_inscription(id, outpoint, address) -> offset
  wait_runes(outpoint, address, rune, amount) -> None
A step is done only when the indexer agrees (CLAUDE.md rule 4). With public indexers, at least one must show the
asset in the expected place and none may show it somewhere else.
"""
import json
import time
from decimal import Decimal

from .chain import http
from .checks import Refusal
from .ordx import Ord, rune_key

DEFAULT_PUBLIC = {
    "mainnet": {"unisat_url": "https://open-api.unisat.io", "xverse_url": "https://api-3.xverse.app"},
}


class IndexerError(Refusal):
    pass


class Seen:
    """One indexer's answer about one inscription."""

    def __init__(self, source, outpoint=None, offset=None, address=None, others=0, runes=False, error=None):
        self.source, self.outpoint, self.offset, self.address = source, outpoint, offset, address
        self.others, self.runes, self.error = others, runes, error

    def __repr__(self):
        if self.error:
            return f"{self.source}: {self.error}"
        return f"{self.source}: {self.outpoint}:{self.offset} at {self.address}"


# ---------------------------------------------------------------- your own ord server
class OrdIndexer:
    kind = "ord"

    poll = 0.5

    def __init__(self, cfg, height):
        self.ord = Ord(cfg)
        self.height = height                  # callable: the chain tip

    def sync(self):
        self.ord.wait_synced(self.height())

    def inscription(self, iid):
        self.sync()
        loc = self.ord.inscription(iid)
        if not loc:
            return [Seen("ord", error="unknown inscription")]
        others = [i for i in self.ord.output_inscriptions(loc["outpoint"]) if i != iid]
        return [Seen("ord", loc["outpoint"], loc["offset"], loc["address"], len(others),
                     bool(self.ord.output_runes(loc["outpoint"])))]

    def runes(self, outpoint):
        self.sync()
        return [("ord", self.ord.output_runes(outpoint), bool(self.ord.output_inscriptions(outpoint)))]


# ---------------------------------------------------------------- public indexers
class PublicIndexer:
    kind = "public"

    def __init__(self, cfg, height):
        net = cfg["network"]
        dflt = DEFAULT_PUBLIC.get(net, {})
        self.unisat = (cfg.get("unisat_url") or dflt.get("unisat_url") or "").rstrip("/")
        self.xverse = (cfg.get("xverse_url") or dflt.get("xverse_url") or "").rstrip("/")
        self.unisat_key = cfg.get("unisat_api_key")
        self.min_interval = float(cfg.get("unisat_min_interval", 1.1))
        self.poll = float(cfg.get("index_poll", 10))
        if not (self.unisat or self.xverse):
            raise IndexerError(f"no public indexer known for {net}; set unisat_url / xverse_url in config.json")
        self._last = 0.0

    def _get(self, url):
        # UniSat's keyless API allows about one request a second
        wait = self.min_interval - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()
        headers = {"Authorization": f"Bearer {self.unisat_key}"} if (self.unisat_key and url.startswith(self.unisat)) else None
        code, body = http("GET", url, headers=headers)
        if code != 200:
            raise IndexerError(f"HTTP {code}")
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            raise IndexerError("not JSON") from None

    def _unisat_inscription(self, iid):
        d = self._get(f"{self.unisat}/v1/indexer/inscription/info/{iid}")
        if d.get("code") != 0 or not d.get("data"):
            raise IndexerError(d.get("msg") or "no data")
        u = d["data"]["utxo"]
        mine = [i for i in u.get("inscriptions", []) if i.get("inscriptionId") == iid]
        if not mine:
            raise IndexerError("inscription not in its own utxo record")
        return Seen("unisat", f"{u['txid']}:{u['vout']}", int(mine[0]["offset"]), u.get("address"),
                    max(0, int(u.get("inscriptionsCount", 1)) - 1))

    def _xverse_inscription(self, iid):
        d = self._get(f"{self.xverse}/v1/ordinals/inscriptions/{iid}")
        if not d.get("output"):
            raise IndexerError(d.get("message") or "no data")
        return Seen("xverse", d["output"], int(d["offset"]), d.get("address"))

    def inscription(self, iid):
        out = []
        for name, f, on in (("unisat", self._unisat_inscription, self.unisat),
                            ("xverse", self._xverse_inscription, self.xverse)):
            if not on:
                continue
            try:
                out.append(f(iid))
            except Refusal as e:
                out.append(Seen(name, error=str(e)))
        return out

    def runes(self, outpoint):
        if not self.unisat:
            raise IndexerError("rune checks need the UniSat indexer (unisat_url)")
        txid, vout = outpoint.split(":")
        try:
            d = self._get(f"{self.unisat}/v1/indexer/runes/utxo/{txid}/{vout}/balance")
            if d.get("code") != 0:
                raise IndexerError(d.get("msg") or "error")
            bal = {}
            for r in d.get("data") or []:
                bal[rune_key(r["rune"])] = Decimal(r["amount"]) / (Decimal(10) ** int(r.get("divisibility", 0)))
            return [("unisat", bal, None)]
        except Refusal as e:
            return [("unisat", None, str(e))]


def make_indexer(cfg, height):
    kind = cfg.get("indexer") or ("ord" if cfg["network"] == "regtest" and not cfg.get("backend") == "public"
                                  else "public")
    return OrdIndexer(cfg, height) if kind == "ord" else PublicIndexer(cfg, height)


# ---------------------------------------------------------------- waiting for agreement
def wait_inscription(idx, iid, outpoint, address, timeout, say=print, expect_offset=None):
    """Return the inscription's offset once an indexer shows it in `outpoint` at `address` and none disagrees."""
    deadline = time.time() + timeout
    told = False
    while True:
        seen = idx.inscription(iid)
        good = [s for s in seen if not s.error and s.outpoint == outpoint and s.address == address]
        elsewhere = [s for s in seen if not s.error and not (s.outpoint == outpoint and s.address == address)]
        offsets = {s.offset for s in good}
        if good and not elsewhere:
            if len(offsets) != 1:
                raise IndexerError(f"indexers disagree on the inscription's offset: {seen}")
            off = offsets.pop()
            if expect_offset is not None and off != expect_offset:
                raise IndexerError(f"the inscription is at offset {off}, expected {expect_offset}: {seen}")
            for s in good:
                if s.others:
                    say(f"warning: {outpoint} holds {s.others} other inscription(s) ({s.source}); they move with it")
                if s.runes:
                    say(f"warning: {outpoint} also holds runes; they move with it")
            return off
        if time.time() > deadline:
            raise IndexerError(f"the indexers do not (yet) show {iid} in {outpoint} at {address}: {seen}. "
                               "Run the same command again later to re-check; nothing is lost by waiting.")
        if not told:
            say(f"waiting for the indexer{'s' if len(seen) > 1 else ''} to show the inscription in {outpoint} ...")
            told = True
        time.sleep(idx.poll)


def wait_runes(idx, outpoint, rune, amount, timeout, say=print):
    deadline = time.time() + timeout
    want = Decimal(amount)
    told = False
    while True:
        answers = idx.runes(outpoint)
        ok = [a for a in answers if a[1] is not None and a[1].get(rune) == want]
        if ok:
            bal = ok[0][1]
            if len(bal) > 1:
                say(f"warning: {outpoint} also holds other runes; they move with it")
            if ok[0][2]:
                say(f"warning: {outpoint} also holds inscriptions; they move with it")
            return
        if time.time() > deadline:
            shown = "; ".join(f"{a[0]}: {a[2] or {k: str(v) for k, v in a[1].items()}}" for a in answers)
            raise IndexerError(f"the indexer does not (yet) show {amount} {rune} in {outpoint} ({shown}). "
                               "Run the same command again later to re-check.")
        if not told:
            say(f"waiting for the indexer to show {amount} {rune} in {outpoint} ...")
            told = True
        time.sleep(idx.poll)


__all__ = ["make_indexer", "wait_inscription", "wait_runes", "OrdIndexer", "PublicIndexer", "IndexerError"]
