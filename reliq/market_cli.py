"""reliq market sell / offers / accept / unlist / buy. See docs/MARKETPLACE.md for the deal and why it is safe.

Listings and offers live on public Nostr relays; nothing of ours runs anywhere. The seller's reliq checks every
offer against the chain before the lock signs, and signs at most one: a lock signs once.
"""
import json
import os
import re
import urllib.parse

from . import __version__, market, nostr
from .addr import AddressError, check_network_address, p2wsh_address
from .checks import Refusal, check_can_build_spend, check_destination_not_a_used_lock, check_lock_file_unspent
from .ordx import asset_label
from .pqsb import Pqsb
from .rawtx import Tx

HEX64 = re.compile(r"^[0-9a-f]{64}$")


def relays(ctx, say):
    return nostr.Relays(ctx.cfg.get("market_relays") or nostr.DEFAULT_RELAYS, say=say)


def prevout_reader(ctx):
    cache = {}

    def prevout_of(txid, vout):
        if txid not in cache:
            raw = None
            try:
                raw = ctx.chain.raw_tx(txid)
            except Exception:                 # noqa: BLE001 - unknown tx reads as "not on chain"
                pass
            cache[txid] = Tx.from_hex(raw) if raw else None
        t = cache[txid]
        return t.outputs[vout] if t and vout < len(t.outputs) else None

    def unspent(txid, vout):
        o = ctx.chain.outspent(f"{txid}:{vout}")
        return bool(o and o["unspent"])

    def confirmed(txid):
        t = ctx.chain.tx(txid)
        return bool(t and t["confirmations"] > 0)

    return prevout_of, unspent, confirmed


def lock_still_holds(ctx, v, verify_asset_at):
    m = v.meta
    o = ctx.chain.outspent(m["outpoint"])
    if not o or not o["unspent"]:
        raise Refusal(f"the lock's output {m['outpoint']} is spent or unknown; run reliq list --check")
    if o["sats"] != m["value"]:
        raise Refusal(f"the lock's output holds {o['sats']:,} sat, the vault recorded {m['value']:,}")
    verify_asset_at(ctx, m["asset"], m["outpoint"], m["address"], expect_offset=m["offset"])


def market_link(ctx, path, **q):
    return ctx.cfg["page_url"].rstrip("/") + f"/#{path}?" + urllib.parse.urlencode(q)


# ---------------------------------------------------------------- seller
def cmd_sell(ctx, v, args, say, verify_asset_at):
    m = v.meta
    check_can_build_spend(m)
    if m["asset"]["kind"] not in market.SELLABLE:
        raise Refusal(f"the market takes inscriptions, runes and alkanes, not {m['asset']['kind']}")
    if args.price is None or args.price < 1_000:
        raise Refusal("--price is required, in sats, at least 1,000")
    if not args.payout:
        raise Refusal("--payout is required: the address the price is paid to")
    try:
        check_network_address(args.payout, ctx.network)
    except AddressError as e:
        raise Refusal(f"--payout {args.payout}: {e}") from None
    check_destination_not_a_used_lock(args.payout, [x.meta for x in ctx.home.vaults()])
    if args.payout in {x.meta.get("address") for x in ctx.home.vaults()}:
        raise Refusal("--payout is one of your lock addresses; pay the price to an ordinary address")
    market.fee_address(ctx.cfg)                  # refuses where the market has no fee address yet
    Pqsb(ctx.cfg, market=True).check_deals(ctx.network)  # the seller must be able to sign a deal later
    lock_still_holds(ctx, v, verify_asset_at)
    key = nostr.load_key(ctx.home.path)
    tags = market.listing_tags(ctx.network, m, args.price, args.payout)
    ev = nostr.sign_event(key, market.LISTING_KIND, tags, market.listing_content(m, args.price))
    ok = relays(ctx, say).publish(ev)
    coord = market.lock_coordinate(ev["pubkey"], m["address"])
    v.save(listing={"id": ev["id"], "coordinate": coord, "price": args.price, "payout": args.payout,
                    "fee": market.market_fee(args.price), "created_at": ev["created_at"], "status": "active"})
    say(f"listed {asset_label(m['asset'])} for {args.price:,} sat (market fee {market.market_fee(args.price):,} sat, "
        f"paid by the buyer) on {len(ok)} relay(s)")
    say(f"listing {ev['id']}")
    say(f"  {market_link(ctx, 'market', net=ctx.network, listing=ev['id'])}")
    say(f"Offers arrive on the relays; see them with: reliq market offers {v.id}")
    return 0


def listed_vault(v):
    m = v.meta
    if not m.get("listing"):
        raise Refusal(f"vault {v.id} is not listed; list it with reliq market sell {v.id}")
    return m["listing"]


def fetch_offers(ctx, v, say, ids=None):
    lst = listed_vault(v)
    f = {"kinds": [market.OFFER_KIND], "#a": [lst["coordinate"]]}
    if ids:
        f["ids"] = ids
    return relays(ctx, say).query([f])


def judge(ctx, v, ev):
    """(tx, summary) of an offer that passes every check, or a DealRefused."""
    m, lst = v.meta, listed_vault(v)
    tx, _ = market.parse_offer(ev, lst["coordinate"], ctx.network)
    prevout_of, unspent, confirmed = prevout_reader(ctx)
    s = market.check_deal(tx, network=ctx.network, meta=m, price=lst["price"], payout=lst["payout"],
                          fee_addr=market.fee_address(ctx.cfg), prevout_of=prevout_of, unspent=unspent,
                          confirmed=confirmed)
    s["buyer"] = market.buyer_address(tx, ctx.network)
    return tx, s


def cmd_offers(ctx, v, args, say):
    if getattr(args, "json", False):
        rows = []
        for ev in fetch_offers(ctx, v, lambda *_: None):
            try:
                _, s = judge(ctx, v, ev)
                rows.append({"id": ev["id"], "ok": True, "buyer": s["buyer"], "miner_fee": s["miner_fee"],
                             "rate": round(s["rate"], 2), "created_at": ev.get("created_at")})
            except market.DealRefused as e:
                rows.append({"id": ev["id"], "ok": False, "why": str(e), "created_at": ev.get("created_at")})
        print(json.dumps({"vault": v.id, "listing": v.meta.get("listing"), "offers": rows}), flush=True)
        return 0
    evs = fetch_offers(ctx, v, say)
    if not evs:
        say("no offers yet")
        return 0
    good = 0
    for ev in evs:
        try:
            _, s = judge(ctx, v, ev)
        except market.DealRefused as e:
            say(f"  {ev['id']}  refused: {e}")
            continue
        good += 1
        say(f"  {ev['id']}  ok: to {s['buyer']}, miner fee {s['miner_fee']:,} sat ({s['rate']:.1f} sat/vB)")
    say(f"{good} offer(s) pass every check" + (f"; accept one with: reliq market accept {v.id} OFFER_ID" if good else ""))
    return 0


def cmd_accept(ctx, v, args, say, warn, broadcast_and_finish):
    m = v.meta
    if m["state"] == "spent-pending" and m.get("sale"):
        return broadcast_and_finish(ctx, v, None)
    check_can_build_spend(m)
    lst = listed_vault(v)
    if not HEX64.match(args.offer or ""):
        raise Refusal("give the offer's id (64 hex characters) from reliq market offers")
    evs = [e for e in fetch_offers(ctx, v, say, ids=[args.offer]) if e["id"] == args.offer]
    if not evs:
        raise Refusal(f"offer {args.offer} not found on the relays")
    tx, s = judge(ctx, v, evs[0])
    from .cli import verify_asset_at
    lock_still_holds(ctx, v, verify_asset_at)
    pq = Pqsb(ctx.cfg, market=True)
    pq.check_deals(ctx.network)
    say(f"\nsell {asset_label(m['asset'])} for {lst['price']:,} sat to {lst['payout']}")
    lands = (f"the inscription lands at offset {s['offset_after']:,}" if m["asset"]["kind"] == "inscription"
             else f"{asset_label(m['asset'])} lands in its output 0")
    say(f"  the buyer's new address  {s['buyer']}  ({lands})")
    say(f"  market fee {s['fee']:,} sat and miner fee {s['miner_fee']:,} sat ({s['rate']:.1f} sat/vB) paid by the buyer")
    say("The lock signs this deal and nothing else, ever. If the buyer spends their inputs before it confirms,")
    say("the deal fails and the asset stays in a lock that has signed once (move it out with care, see the docs).")
    if ctx.io.ask("Type 'sell' to sign the deal: ").strip() != "sell":
        raise Refusal("not confirmed; nothing was signed")
    passphrase = ctx.io.secret(f"Passphrase of vault {v.id}: ")
    plain = v.decrypt_lock(passphrase)
    doc = json.loads(plain)
    check_lock_file_unspent(doc.get("spent_by"), m)
    if p2wsh_address(doc["script"], ctx.network) != m["address"]:
        raise Refusal("the decrypted lock file is not this vault's lock")
    del doc
    # the buyer's inputs again, right before the lock signs
    prevout_of, unspent, confirmed = prevout_reader(ctx)
    for k in (0, 2):
        x = tx.inputs[k]
        if not unspent(x.txid, x.vout):
            raise Refusal(f"input {k} of the offer was spent meanwhile; nothing was signed")
    say("signing the deal (the search takes about a minute on a GPU) ...")
    with ctx.home.plaintext_dir() as d:
        lock_path = os.path.join(d, "lock.json")
        deal_path = os.path.join(d, "deal.hex")
        fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(plain)
        del plain
        with open(deal_path, "w") as f:
            f.write(tx.hex() + "\n")
        raw, txid, pchecks = pq.sign_deal(lock_path, deal_path, 1, m["value"], v.path("fund.hex"))
        signed = Tx.from_hex(raw)
        if signed.txid() != txid:
            raise Refusal("PQSB's reported txid differs from its transaction's")
        if not market.same_deal(tx, signed):
            raise Refusal("PQSB's signed deal differs from the offer beyond the lock's witness and the nonce")
        with open(lock_path, "rb") as f:
            changed = f.read()
        if json.loads(changed).get("spent_by") != txid:
            raise Refusal("PQSB did not record the deal in its lock file; not using it")
        v.write_file("spend.hex", (raw + "\n").encode())
        v.save(state="spent-pending", spend_txid=txid, spend_to=s["buyer"],
               spend_offset=s["offset_after"] if m["asset"]["kind"] == "inscription" else 0,
               spend_fee=s["miner_fee"], spend_rate=s["rate"], spend_to_vault=None, pqsb_checks=pchecks,
               lock_enc_has_spend=False, sale={"offer": args.offer, "price": lst["price"], "payout": lst["payout"],
                                               "fee": s["fee"]})
        v.store_lock(changed, passphrase)
        v.save(lock_enc_has_spend=True)
        del changed
    say(f"deal {txid} signed and recorded (vault {v.id} is spent-pending)")
    rc = broadcast_and_finish(ctx, v, None)
    publish_status(ctx, v, "sold", say, warn)
    return rc


def publish_status(ctx, v, status, say, warn):
    m, lst = v.meta, listed_vault(v)
    try:
        key = nostr.load_key(ctx.home.path)
        tags = market.listing_tags(ctx.network, m, lst["price"], lst["payout"], status=status)
        ev = nostr.sign_event(key, market.LISTING_KIND, tags, market.listing_content(m, lst["price"]))
        relays(ctx, say).publish(ev)
        v.save(listing=dict(lst, status=status, id=ev["id"]))
        say(f"listing marked {status}")
    except Refusal as e:
        warn(f"could not mark the listing {status} on the relays ({e}); run reliq market unlist {v.id}")


def cmd_unlist(ctx, v, args, say, warn):
    listed_vault(v)
    publish_status(ctx, v, "sold" if v.meta["state"].startswith("spent") else "withdrawn", say, warn)
    return 0


# ---------------------------------------------------------------- buyer
def find_listing(ctx, ref, say):
    if HEX64.match(ref):
        f = {"ids": [ref], "kinds": [market.LISTING_KIND]}
    else:
        parts = ref.split(":")
        if len(parts) != 3 or parts[0] != str(market.LISTING_KIND) or not HEX64.match(parts[1]):
            raise Refusal("give the listing's id (64 hex) or its coordinate 30402:<pubkey>:<lock address>")
        f = {"kinds": [market.LISTING_KIND], "authors": [parts[1]], "#d": [parts[2]]}
    evs = relays(ctx, say).query([f])
    if not evs:
        raise Refusal(f"listing {ref} not found on the relays")
    return evs[0]


def cmd_buy(ctx, args, say, warn, make_lock, confirm_backup, wait_for_deposit, finish_funding, verify_asset_at,
            check_level):
    if args.resume:
        v = ctx.home.find(args.resume)
        if v.meta.get("deposit") != "deal":
            raise Refusal(f"vault {v.id} is not a market purchase")
        return buy_wait(ctx, v, say, confirm_backup, wait_for_deposit, finish_funding)
    ev = find_listing(ctx, args.listing, say)
    t = {x[0]: x[1:] for x in ev["tags"] if x}
    get = lambda k: (t.get(k) or [None])[0]
    if get("network") != ctx.network:
        raise Refusal(f"the listing is for {get('network')}, not {ctx.network}")
    if get("status") != "active":
        raise Refusal(f"the listing is {get('status')}")
    asset = market.asset_of_listing(get)
    lock_addr, outpoint = get("d"), get("outpoint")
    o = ctx.chain.outspent(outpoint)
    if not o or not o["unspent"]:
        raise Refusal(f"the listed lock's output {outpoint} is spent or unknown: the listing is stale")
    verify_asset_at(ctx, asset, outpoint, lock_addr,
                    expect_offset=int(get("offset")) if asset["kind"] == "inscription" else None)
    price = int(get("price"))
    level = args.level or 80
    check_level(level)
    say(f"{asset_label(asset)} for {price:,} sat + market fee {market.market_fee(price):,} sat + the miner fee")
    v = ctx.home.new_vault(ctx.network, {"asset": asset, "reserve": 0, "level": level, "deposit": "deal",
                                         "pqsb_commit": ctx.pqsb.version(), "reliq_version": __version__,
                                         "buy": {"listing": ev["id"], "price": price, "lock": lock_addr,
                                                 "outpoint": outpoint}})
    say(f"vault {v.id} ({ctx.network}): your new lock, which {asset_label(asset)} moves into")
    make_lock(ctx, v, level)
    return buy_wait(ctx, v, say, confirm_backup, wait_for_deposit, finish_funding)


def buy_wait(ctx, v, say, confirm_backup, wait_for_deposit, finish_funding):
    m = v.meta
    if m["state"] == "funding":
        return finish_funding(ctx, v)
    if m["state"] != "backed-up":
        raise Refusal(f"vault {v.id} is {m['state']}; nothing to wait for")
    confirm_backup(ctx, v)
    say("\nMake the offer from your wallet on this page. It pays to this new lock; check the address matches:")
    say(f"  {market_link(ctx, 'buy', net=ctx.network, listing=m['buy']['listing'], lock=m['address'], vault=v.id)}")
    say("The seller's reliq signs it when they accept. Until then you can cancel on the page (it spends your inputs).")
    say(f"Waiting for the deal to confirm (Ctrl-C is safe: continue with reliq market buy --resume {v.id}) ...")
    dep = wait_for_deposit(ctx, m["address"])
    v.save(state="funding", fund_rate=1.0, fund_txid=dep["txid"])
    say(f"deal seen: {dep['txid']}")
    return finish_funding(ctx, v)
