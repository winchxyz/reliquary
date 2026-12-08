"""Alkanes: what an output holds, read from a metashrew indexer running the alkanes wasm.

Alkanes balances live in outputs, as runes do. A spend with no runestone sends every alkane in its inputs to the
first output that is not OP_RETURN (alkanes-rs, protorune `settle_unmatched_protocol_inputs`, active on mainnet
from block 972,000 and from genesis elsewhere). reliq moves alkanes only that way: whole outputs, no protostone.

The indexer is asked through JSON-RPC `metashrew_view("protorunesbyoutpoint", <protobuf>, "latest")`, which the
public sandshrew endpoint and a local rockshrew-mono both answer. Protobuf messages (alkanes-rs protorune.proto):
    OutpointWithProtocol { bytes txid = 1 (internal byte order); uint32 vout = 2; uint128 protocol = 3 }
    OutpointResponse     { BalanceSheet balances = 1; Outpoint outpoint = 2; Output output = 3; uint32 height = 4 }
    BalanceSheet { repeated BalanceSheetItem entries = 1 }   BalanceSheetItem { Rune rune = 1; uint128 balance = 2 }
    Rune { ProtoruneRuneId runeId = 1; string name = 2 }     ProtoruneRuneId { uint128 height = 1; uint128 txindex = 2 }
    uint128 { uint64 lo = 1; uint64 hi = 2 }
"""
import json
import re
import urllib.request

from .checks import Refusal

ALKANES_TAG = 1
DEFAULT_URL = {"mainnet": "https://mainnet.sandshrew.io/v1/jsonrpc"}
MAINNET_RULE_HEIGHT = 972_000          # alkanes-rs POST_AUDIT_FORK_HEIGHT: no-runestone spends settle to output 0
ALKANE_RE = re.compile(r"^([0-9]+)@([0-9]+):([0-9]+)$")


class AlkanesError(Refusal):
    pass


# ---------------------------------------------------------------- protobuf, the little we need
def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _key(num, wire):
    return _varint(num << 3 | wire)


def _ld(num, payload):
    return _key(num, 2) + _varint(len(payload)) + payload


def outpoint_request(txid, vout, protocol=ALKANES_TAG):
    u128 = _key(1, 0) + _varint(protocol)
    return _ld(1, bytes.fromhex(txid)[::-1]) + _key(2, 0) + _varint(vout) + _ld(3, u128)


def _fields(buf):
    """[(field number, wire type, value)]; value is an int (varint, fixed) or bytes (length-delimited)."""
    out, i = [], 0
    while i < len(buf):
        key, i = _read_varint(buf, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _read_varint(buf, i)
        elif wire == 2:
            n, i = _read_varint(buf, i)
            v, i = bytes(buf[i:i + n]), i + n
            if i > len(buf):
                raise AlkanesError("the indexer's answer is cut short")
        elif wire == 1:
            v, i = int.from_bytes(buf[i:i + 8], "little"), i + 8
        elif wire == 5:
            v, i = int.from_bytes(buf[i:i + 4], "little"), i + 4
        else:
            raise AlkanesError(f"the indexer's answer has wire type {wire}")
        out.append((num, wire, v))
    return out


def _read_varint(buf, i):
    n = shift = 0
    while True:
        if i >= len(buf):
            raise AlkanesError("the indexer's answer is cut short")
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return n, i


def _u128(b):
    lo = hi = 0
    for num, _, v in _fields(b):
        if num == 1:
            lo = v
        elif num == 2:
            hi = v
    return hi << 64 | lo


def parse_balances(buf):
    """{"block:tx": amount} from an OutpointResponse."""
    sheet = {}
    for num, _, v in _fields(buf):
        if num != 1:
            continue
        for n2, _, item in _fields(v):
            if n2 != 1:
                continue
            block = tx = amount = 0
            for n3, _, x in _fields(item):
                if n3 == 1:                                   # Rune
                    for n4, _, y in _fields(x):
                        if n4 == 1:                           # ProtoruneRuneId
                            for n5, _, z in _fields(y):
                                if n5 == 1:
                                    block = _u128(z)
                                elif n5 == 2:
                                    tx = _u128(z)
                elif n3 == 2:
                    amount = _u128(x)
            if amount:
                key = f"{block}:{tx}"
                sheet[key] = sheet.get(key, 0) + amount
    return sheet


# ---------------------------------------------------------------- the indexer
def indexer_url(cfg, network):
    url = cfg.get("alkanes_url") or DEFAULT_URL.get(network)
    if not url:
        raise AlkanesError(f"alkanes need an indexer on {network}: set alkanes_url (a metashrew JSON-RPC URL)")
    return url


class Alkanes:
    def __init__(self, cfg, network):
        self.url = indexer_url(cfg, network)
        self.network = network

    def call(self, method, params):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        req = urllib.request.Request(self.url, body, {"Content-Type": "application/json", "User-Agent": "reliq"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.loads(r.read())
        except Exception as e:                           # noqa: BLE001
            raise AlkanesError(f"the alkanes indexer at {self.url} did not answer ({e})") from None
        if d.get("error"):
            raise AlkanesError(f"the alkanes indexer refused {method}: {d['error']}")
        return d.get("result")

    def height(self):
        return int(self.call("metashrew_height", []))

    def at(self, outpoint):
        """{"block:tx": amount} of the alkanes in an output (empty if none)."""
        txid, vout = outpoint.split(":")
        res = self.call("metashrew_view", ["protorunesbyoutpoint", "0x" + outpoint_request(txid, int(vout)).hex(),
                                           "latest"])
        if not isinstance(res, str) or not res.startswith("0x"):
            raise AlkanesError("the alkanes indexer gave an odd answer")
        return parse_balances(bytes.fromhex(res[2:]))


def parse_alkane(text):
    """'AMOUNT@BLOCK:TX' (amount in base units) -> asset, or None."""
    m = ALKANE_RE.match(text.strip())
    if not m:
        return None
    amount = int(m.group(1))
    if amount <= 0:
        raise Refusal("the alkane amount must be positive")
    return {"kind": "alkane", "id": f"{int(m.group(2))}:{int(m.group(3))}", "amount": str(amount)}


def wait_alkanes(idx, chain_height, outpoint, alkane_id, amount, timeout, say=print, poll=5.0):
    """Wait until the indexer, synced to the chain's height, shows exactly `amount` of `alkane_id` in `outpoint`."""
    import time
    deadline = time.time() + timeout
    while True:
        h = idx.height()
        if h >= chain_height:
            sheet = idx.at(outpoint)
            have = sheet.get(alkane_id, 0)
            if have == int(amount):
                others = [k for k in sheet if k != alkane_id]
                if others:
                    say(f"warning: {outpoint} also holds alkanes {', '.join(others)}; they move with it")
                return sheet
            raise AlkanesError(f"the alkanes indexer shows {have} of {alkane_id} in {outpoint}, expected {amount}")
        if time.time() > deadline:
            raise AlkanesError(f"the alkanes indexer is at block {h}, the chain at {chain_height}; try again later")
        say(f"waiting for the alkanes indexer (block {h} of {chain_height}) ...")
        time.sleep(poll)


__all__ = ["Alkanes", "AlkanesError", "parse_alkane", "parse_balances", "outpoint_request", "wait_alkanes",
           "MAINNET_RULE_HEIGHT"]
