"""Marketplace spike: can a buyer sign first so that the seller's PQSB search still has a free variable?

The seller's PQSB signature is SIGHASH_ALL and the search varies something in the tx until the lock's one-time
signature works. A buyer who signs first must not commit to that something. Here a plain wpkh key stands in for
the lock (only the buyer's signatures are under test). Layout:

  inputs : 0 buyer padding (SINGLE -> output 0), 1 "lock" (seller, ALL), 2 buyer payment (SINGLE -> output 2)
  outputs: 0 buyer receive (padding + lock value), 1 seller payment, 2 buyer change, 3 our fee, 4 OP_RETURN nonce

Each case changes one field after the buyer has signed, then the seller signs ALL, then testmempoolaccept.
Run on a regtest node with wallets: python3 scripts/market_sighash_spike.py <bitcoin-cli> <its args: -regtest -datadir=... -rpcport=...>
"""
import json
import struct
import subprocess
import sys
from decimal import Decimal

CLI = sys.argv[1:]


def cli(*a, wallet=None):
    args = CLI + ([f"-rpcwallet={wallet}"] if wallet else []) + [str(x) for x in a]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"{a[0]}: {r.stderr.strip()}")
    out = r.stdout.strip()
    try:
        return json.loads(out)
    except ValueError:
        return out


# ---- minimal tx (de)serialization
def varint(n):
    if n < 0xfd: return bytes([n])
    if n <= 0xffff: return b"\xfd" + struct.pack("<H", n)
    return b"\xfe" + struct.pack("<I", n)


def rd_varint(b, i):
    n = b[i]
    if n < 0xfd: return n, i + 1
    if n == 0xfd: return struct.unpack_from("<H", b, i + 1)[0], i + 3
    return struct.unpack_from("<I", b, i + 1)[0], i + 5


def parse(hexstr):
    b = bytes.fromhex(hexstr)
    ver = struct.unpack_from("<i", b, 0)[0]; i = 4
    seg = b[i] == 0 and b[i + 1] == 1
    if seg: i += 2
    n, i = rd_varint(b, i); ins = []
    for _ in range(n):
        op = b[i:i + 36]; i += 36
        l, i = rd_varint(b, i); ss = b[i:i + l]; i += l
        seq = struct.unpack_from("<I", b, i)[0]; i += 4
        ins.append({"op": op, "ss": ss, "seq": seq, "wit": []})
    n, i = rd_varint(b, i); outs = []
    for _ in range(n):
        v = struct.unpack_from("<q", b, i)[0]; i += 8
        l, i = rd_varint(b, i); outs.append([v, b[i:i + l]]); i += l
    if seg:
        for x in ins:
            k, i = rd_varint(b, i)
            for _ in range(k):
                l, i = rd_varint(b, i); x["wit"].append(b[i:i + l]); i += l
    lt = struct.unpack_from("<I", b, i)[0]
    return {"ver": ver, "ins": ins, "outs": outs, "lt": lt}


def ser(t):
    seg = any(x["wit"] for x in t["ins"])
    b = struct.pack("<i", t["ver"]) + (b"\x00\x01" if seg else b"") + varint(len(t["ins"]))
    for x in t["ins"]:
        b += x["op"] + varint(len(x["ss"])) + x["ss"] + struct.pack("<I", x["seq"])
    b += varint(len(t["outs"]))
    for v, spk in t["outs"]:
        b += struct.pack("<q", v) + varint(len(spk)) + spk
    if seg:
        for x in t["ins"]:
            b += varint(len(x["wit"])) + b"".join(varint(len(w)) + w for w in x["wit"])
    return (b + struct.pack("<I", t["lt"])).hex()


def nonce_spk(n):
    return bytes([0x6a, 0x04]) + struct.pack("<I", n)


def sat(btc):
    return int((Decimal(str(btc)) * 100_000_000).to_integral_value())


def utxo(wallet, addr, amount_sat):
    txid = cli("sendtoaddress", addr, f"{amount_sat / 1e8:.8f}", wallet="miner")
    tx = cli("getrawtransaction", txid, 1)
    vout = next(o["n"] for o in tx["vout"] if sat(o["value"]) == amount_sat and o["scriptPubKey"].get("address") == addr)
    return {"txid": txid, "vout": vout, "value": amount_sat}


def spk(wallet, addr):
    return bytes.fromhex(cli("getaddressinfo", addr, wallet=wallet)["scriptPubKey"])


def run_case(kind, mutate, nonce_spk_fn=nonce_spk):
    """kind: buyer address type ('bech32m' taproot or 'bech32' wpkh). mutate(t): the seller's change after the
    buyer signed. Returns testmempoolaccept's verdict."""
    buyer, seller = f"buyer_{kind}", f"seller_{kind}"
    pad = utxo(buyer, cli("getnewaddress", "", kind, wallet=buyer), 600)
    pay = utxo(buyer, cli("getnewaddress", "", kind, wallet=buyer), 60_000)
    lock = utxo(seller, cli("getnewaddress", "", "bech32", wallet=seller), 10_000)
    cli("generatetoaddress", 1, cli("getnewaddress", wallet="miner"))
    recv = cli("getnewaddress", "", kind, wallet=buyer)
    change = cli("getnewaddress", "", kind, wallet=buyer)
    sellpay = cli("getnewaddress", "", "bech32", wallet=seller)
    fee_addr = cli("getnewaddress", wallet="miner")
    price, ourfee, minerfee = 40_000, 1_000, 2_000
    outs = [{recv: f"{(600 + 10_000) / 1e8:.8f}"}, {sellpay: f"{price / 1e8:.8f}"},
            {change: f"{(60_000 - price - ourfee - minerfee) / 1e8:.8f}"}, {fee_addr: f"{ourfee / 1e8:.8f}"},
            {"data": "00000000"}]
    ins = [{"txid": u["txid"], "vout": u["vout"], "sequence": 0xfffffffd} for u in (pad, lock, pay)]
    raw = cli("createrawtransaction", json.dumps(ins), json.dumps(outs), 500_000_123)
    psbt = cli("utxoupdatepsbt", cli("converttopsbt", raw))   # every prevout: taproot sighashes commit to all amounts
    psbt = cli("walletprocesspsbt", psbt, "true", "SINGLE", wallet=buyer)["psbt"]
    dec = cli("decodepsbt", psbt)
    wit = {}
    for k in (0, 2):
        inp = dec["inputs"][k]
        wit[k] = [bytes.fromhex(x) for x in inp["final_scriptwitness"]]
        assert wit[k][0][-1] == 0x03, f"input {k} is not signed SIGHASH_SINGLE"
    t = parse(raw)
    for k, w in wit.items(): t["ins"][k]["wit"] = w
    mutate(t)
    signed = cli("signrawtransactionwithwallet", ser(t), "[]", "ALL", wallet=seller)
    res = cli("testmempoolaccept", json.dumps([signed["hex"]]))[0]
    return res["allowed"], res.get("reject-reason", "")


def main():
    for w in ("miner", "buyer_bech32m", "seller_bech32m", "buyer_bech32", "seller_bech32"):
        try:
            cli("createwallet", w)
        except RuntimeError as e:
            if "already exists" not in str(e):
                try: cli("loadwallet", w)
                except RuntimeError: pass
    cli("generatetoaddress", 101, cli("getnewaddress", wallet="miner"))
    cases = {
        "nothing changed": lambda t: None,
        "nonce in OP_RETURN changed": lambda t: t["outs"][4].__setitem__(1, nonce_spk(0x12345678)),
        "lock input's sequence changed": lambda t: t["ins"][1].__setitem__("seq", 0xfffffffd - 7),
        "locktime changed": lambda t: t.__setitem__("lt", t["lt"] + 1),
        "seller payment amount changed": lambda t: t["outs"][1].__setitem__(0, t["outs"][1][0] - 100),
        "buyer receive output changed": lambda t: t["outs"][0].__setitem__(0, t["outs"][0][0] - 100),
        "buyer change output changed": lambda t: t["outs"][2].__setitem__(0, t["outs"][2][0] - 100),
        "inputs reordered (lock <-> payment)": lambda t: t["ins"].__setitem__(slice(1, 3), [t["ins"][2], t["ins"][1]]),
    }
    rows = []
    for kind in ("bech32m", "bech32"):
        for name, m in cases.items():
            ok, why = run_case(kind, m)
            rows.append((kind, name, ok, why))
            print(f"{'taproot' if kind == 'bech32m' else 'wpkh':8} {name:40} {'ACCEPT' if ok else 'reject'} {why}")
    pass


if __name__ == "__main__":
    main()
