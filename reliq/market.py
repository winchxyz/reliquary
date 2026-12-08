"""The marketplace: listings and offers on Nostr, and the seller's check of a deal before the lock signs it.

A deal is one transaction (docs/MARKETPLACE.md):

    inputs   0 buyer padding        SIGHASH_SINGLE -> output 0
             1 the seller's lock    signs last (PQSB fork, `p2wsh sign-deal`, input 1)
             2 buyer payment        SIGHASH_SINGLE -> output 2
    outputs  0 the buyer: padding + the lock's whole value; the inscription lands at offset padding + its offset,
               and runes land here too: the deal has no runestone, so every rune goes to the first output
             1 the seller: the price
             2 the buyer's change
             3 the market fee
             4 OP_RETURN, 8 bytes: the nonce the lock's search varies

Everything the seller relies on is checked here, against the chain, before the passphrase is asked: a lock signs
once, so a deal that cannot be mined must be refused before the lock is used up on it.
"""
import json

from .addr import AddressError, check_network_address, decode_segwit
from .checks import Refusal
from .rawtx import SIGHASH_SINGLE, RawTxError, Tx, check_input_signature

LISTING_KIND = 30402                 # NIP-99 classified listing (replaceable by d tag)
OFFER_KIND = 8580                    # reliquary: an offer, the buyer's signed deal
TOPIC = "reliquary"
NONCE_PREFIX = b"\x6a\x08"
LOCK_WITNESS_VB = 1_000              # the lock's witness, at most (a whole 1-in-1-out spend is 1,089 vB)
FINAL_SEQ = (0xFFFFFFFD, 0xFFFFFFFE, 0xFFFFFFFF)

# The market fee. Same numbers in web/src/market.js (tests/test_units checks they match).
FEE_BPS = 100                        # 1% of the price
FEE_MIN = 1_000                      # sats
FEE_ADDRESS = {"mainnet": "bc1pv36szn00n502s0nn5d0zjfntgs367ph7pw2s6575yvlhsf273qlsnh7dan", "signet": None, "testnet": None, "regtest": None}


class DealRefused(Refusal):
    pass


def market_fee(price):
    return max(FEE_MIN, price * FEE_BPS // 10_000)


def fee_address(cfg):
    """The fee's address: the constant for the network; on regtest the config may set one for tests."""
    net = cfg["network"]
    addr = FEE_ADDRESS.get(net)
    if net == "regtest" and cfg.get("market_fee_address"):
        addr = cfg["market_fee_address"]
    if not addr:
        raise Refusal(f"the market has no fee address for {net} yet")
    check_network_address(addr, net)
    return addr


def spk_of(address):
    _hrp, ver, prog = decode_segwit(address)
    return bytes([0 if ver == 0 else 0x50 + ver, len(prog)]) + bytes(prog)


def lock_coordinate(seller_pub, lock_address):
    return f"{LISTING_KIND}:{seller_pub}:{lock_address}"


# ---------------------------------------------------------------- listings
SELLABLE = ("inscription", "rune", "alkane")


def asset_title(asset):
    if asset["kind"] == "inscription":
        return f"Inscription {asset['id']}"
    if asset["kind"] == "alkane":
        return f"{asset['amount']} of alkane {asset['id']}"
    return f"{asset['amount']} {asset['rune']}"


def asset_tags(asset):
    """The listing's tags naming the asset. A listing without a kind tag is an inscription (the first listings)."""
    if asset["kind"] == "inscription":
        return [["kind", "inscription"], ["asset", asset["id"]]]
    if asset["kind"] == "rune":
        return [["kind", "rune"], ["asset", f"{asset['amount']}:{asset['rune']}"], ["rune", asset["rune"]],
                ["amount", asset["amount"]]]
    if asset["kind"] == "alkane":
        return [["kind", "alkane"], ["asset", f"{asset['amount']}@{asset['id']}"], ["alkane", asset["id"]],
                ["amount", asset["amount"]]]
    raise Refusal(f"the market does not take {asset['kind']} vaults (selling bitcoin for bitcoin is no trade)")


def asset_of_listing(get):
    """The asset a listing names (get(tag) -> its first value), checked for shape, or a Refusal."""
    import re
    from .ordx import parse_asset
    kind = get("kind") or "inscription"
    if kind == "inscription":
        iid = get("asset") or ""
        if not re.fullmatch(r"[0-9a-f]{64}i\d+", iid):
            raise Refusal("the listing's inscription id is malformed")
        return {"kind": "inscription", "id": iid}
    if kind == "rune":
        asset = parse_asset(f"{get('amount')}:{get('rune')}")
        if asset["kind"] != "rune" or get("asset") != f"{asset['amount']}:{asset['rune']}":
            raise Refusal("the listing's rune tags disagree")
        return asset
    if kind == "alkane":
        from .alkanes import parse_alkane
        asset = parse_alkane(f"{get('amount')}@{get('alkane')}")
        if not asset or get("asset") != f"{asset['amount']}@{asset['id']}":
            raise Refusal("the listing's alkane tags disagree")
        return asset
    raise Refusal(f"the listing sells a {kind}, which this reliq does not know")


def listing_tags(network, meta, price, payout, status="active"):
    asset = meta["asset"]
    if asset["kind"] not in SELLABLE:
        raise Refusal(f"the market takes inscriptions, runes and alkanes, not {asset['kind']}")
    return [["d", meta["address"]], ["t", TOPIC], ["network", network], ["status", status],
            ["title", asset_title(asset)], *asset_tags(asset), ["outpoint", meta["outpoint"]],
            ["value", str(meta["value"])], ["offset", str(meta.get("offset") or 0)],
            ["level", str(meta.get("level", 0))],
            ["price", str(price), "SAT"], ["payout", payout], ["fee", str(market_fee(price))]]


def listing_content(meta, price):
    return (f"{asset_title(meta['asset'])} in a PQSB lock (level {meta.get('level')}), "
            f"{price:,} sat. Buy it on the Reliquary page; it moves straight into your own lock.")


# ---------------------------------------------------------------- offers
def parse_offer(ev, coordinate, network):
    """(tx, content) of an offer event for this listing, or a DealRefused."""
    tags = {t[0]: t[1] for t in ev["tags"] if len(t) > 1}
    if tags.get("a") != coordinate or tags.get("network") != network:
        raise DealRefused("the offer is for another listing or network")
    try:
        content = json.loads(ev["content"])
        tx = Tx.from_hex(content["tx"])
    except (ValueError, KeyError, TypeError, RawTxError) as e:
        raise DealRefused(f"the offer's transaction does not parse ({e})") from None
    return tx, content


def check_deal(tx, *, network, meta, price, payout, fee_addr, prevout_of, unspent, confirmed):
    """Refuses (DealRefused) unless tx is a deal the seller can sign: the layout above, the price to `payout`, the
    fee, the buyer's two SIGHASH_SINGLE signatures valid, the buyer's inputs unspent and confirmed, and a miner fee
    of at least 1 sat/vB once the lock's witness is in. prevout_of(txid, vout) -> (sats, script) from the chain.
    Returns a summary dict."""
    def no(msg):
        raise DealRefused(msg)

    if len(tx.inputs) != 3: no(f"a deal has 3 inputs, this one {len(tx.inputs)}")
    if len(tx.outputs) != 5: no(f"a deal has 5 outputs, this one {len(tx.outputs)}")
    if tx.version != 2: no("transaction version is not 2")
    if tx.locktime != 0: no("the deal's locktime is not 0")
    lock_in = tx.inputs[1]
    if f"{lock_in.txid}:{lock_in.vout}" != meta["outpoint"]: no("input 1 is not this lock's output")
    if lock_in.witness or lock_in.script_sig: no("input 1 is already signed")
    for k, x in enumerate(tx.inputs):
        if x.sequence not in FINAL_SEQ: no(f"input {k}'s sequence number sets a time lock")
    v, nonce = tx.outputs[4]
    if v != 0 or len(nonce) != 10 or nonce[:2] != NONCE_PREFIX: no("output 4 is not the 8-byte OP_RETURN nonce")
    if tx.outputs[1] != (price, spk_of(payout)): no(f"output 1 does not pay the price, {price:,} sat, to {payout}")
    fee = market_fee(price)
    if tx.outputs[3][1] != spk_of(fee_addr) or tx.outputs[3][0] < fee: no(f"output 3 does not pay the market fee, {fee:,} sat")
    for k in (0, 2):
        if tx.outputs[k][1][:1] == b"\x6a": no(f"output {k} is an OP_RETURN")
    # No runestone anywhere (OP_RETURN OP_13): without one, every rune and every alkane in the inputs goes to
    # output 0, the buyer's new lock. A runestone or protostone could send them elsewhere.
    for k, (_, script) in enumerate(tx.outputs):
        if script[:2] == b"\x6a\x5d": no(f"output {k} is a runestone")

    prevouts = []
    for k, x in enumerate(tx.inputs):
        if k == 1:
            prevouts.append((meta["value"], spk_of(meta["address"])))
            continue
        po = prevout_of(x.txid, x.vout)
        if po is None: no(f"input {k}'s output is not on chain")
        prevouts.append(po)
    if prevouts[1][0] != meta["value"]: no("the lock's value differs from the vault's")
    padding = prevouts[0][0]
    offset = meta.get("offset") or 0
    if tx.outputs[0][0] <= padding + offset:
        no("output 0 is too small: the inscription would not land in it")
    for k in (0, 2):
        ok, why = check_input_signature(tx, k, prevouts, SIGHASH_SINGLE)
        if not ok: no(f"input {k}: {why}")
        x = tx.inputs[k]
        if not unspent(x.txid, x.vout): no(f"input {k} is already spent: the buyer withdrew the offer")
        if not confirmed(x.txid): no(f"input {k} is not confirmed yet")
    total_in = sum(v for v, _ in prevouts)
    total_out = sum(v for v, _ in tx.outputs)
    miner_fee = total_in - total_out
    vsize = tx.vsize() + LOCK_WITNESS_VB
    if miner_fee < vsize: no(f"the miner fee, {miner_fee:,} sat, is under 1 sat/vB for about {vsize:,} vB")
    return {"padding": padding, "offset_after": padding + offset, "buyer_out": tx.outputs[0][0],
            "miner_fee": miner_fee, "vsize": vsize, "rate": miner_fee / vsize, "fee": tx.outputs[3][0]}


def same_deal(offer, signed):
    """The signed deal is the offer with only the lock's witness and the nonce filled in."""
    if (signed.version, signed.locktime, len(signed.inputs), len(signed.outputs)) != \
            (offer.version, offer.locktime, len(offer.inputs), len(offer.outputs)):
        return False
    for k, (a, b) in enumerate(zip(offer.inputs, signed.inputs)):
        if (a.txid, a.vout, a.sequence, a.script_sig) != (b.txid, b.vout, b.sequence, b.script_sig):
            return False
        if k != 1 and a.witness != b.witness:
            return False
    if signed.outputs[:4] != offer.outputs[:4]:
        return False
    v, s = signed.outputs[4]
    return v == 0 and len(s) == 10 and s[:2] == NONCE_PREFIX and bool(signed.inputs[1].witness)


def buyer_address(tx, network):
    from .tx import script_address
    return script_address(tx.outputs[0][1], network)


__all__ = ["check_deal", "same_deal", "parse_offer", "listing_tags", "asset_of_listing", "asset_title", "market_fee",
           "fee_address", "DealRefused",
           "LISTING_KIND", "OFFER_KIND", "TOPIC", "lock_coordinate", "AddressError"]
