"""reliq in / out / list / market. See docs/SPEC-MVP.md for the steps each command takes and why."""
import argparse
import getpass
import json
import os
import signal
import sys
import time
import urllib.parse

from . import __version__, config
from .addr import AddressError, check_network_address, p2wsh_address
from .chain import make_chain
from .checks import (MAINNET_WARNING, Refusal, check_address_unused, check_asset_survives, check_can_build_spend,
                     check_destination_not_a_used_lock, check_fee_rate, check_level, check_lock_file_unspent,
                     check_network, check_reserve, check_resume_matches, check_spend_tx, extra_utxos, hops_left,
                     spend_fee)
from .alkanes import Alkanes, wait_alkanes
from .brc20 import check_not_brc20_transfer
from .indexer import make_indexer, wait_inscription, wait_runes
from .ordx import Ord, asset_label, parse_asset
from .pqsb import NETWORK as PQSB_NETWORK, Pqsb
from .tx import parse as parse_tx
from .vault import MIN_PASSPHRASE, Home

DEFAULT_RESERVE = 10_000
DEFAULT_LEVEL = 80


# ---------------------------------------------------------------- terminal
def say(msg=""):
    print(msg, flush=True)


def warn(msg):
    print("warning: " + msg, file=sys.stderr, flush=True)


def note(msg):
    """Progress messages from waits: warnings go to stderr, the rest to stdout."""
    (warn(msg[len("warning: "):]) if msg.startswith("warning: ") else say(msg))


class IO:
    """Prompts. A terminal gets getpass/input; piped stdin gives one line per answer (tests)."""

    def __init__(self):
        self.tty = sys.stdin.isatty()

    def _line(self, prompt):
        sys.stderr.write(prompt)
        sys.stderr.flush()
        line = sys.stdin.readline()
        if line == "":
            raise Refusal("no answer on stdin for: " + prompt.strip())
        return line.rstrip("\r\n")

    def secret(self, prompt):
        return getpass.getpass(prompt) if self.tty else self._line(prompt)

    def ask(self, prompt):
        return input(prompt) if self.tty else self._line(prompt)


def halt(point):
    """Test hook: RELIQ_TEST_HALT=<point> kills this process with SIGKILL there (no finally blocks run)."""
    if os.environ.get("RELIQ_TEST_HALT") == point:
        sys.stdout.flush()
        os.kill(os.getpid(), signal.SIGKILL)


class Ctx:
    def __init__(self, home, network, mainnet_ok):
        check_network(network, mainnet_ok)
        if network == "mainnet":
            print(MAINNET_WARNING, file=sys.stderr, flush=True)
        self.home = home
        self.network = network
        self.cfg = config.load(home.path, network)
        self.chain = make_chain(self.cfg)
        self.chain.check_chain()
        self.idx = make_indexer(self.cfg, self.chain.height)
        self.io = IO()
        self._pqsb = None
        self._ord = None

    @property
    def external_deposit(self):
        return self.cfg["deposit"] == "external"

    @property
    def wallet(self):
        if self._ord is None:
            self._ord = Ord(self.cfg)
        return self._ord

    @property
    def pqsb(self):
        if self._pqsb is None:
            self._pqsb = Pqsb(self.cfg)
        return self._pqsb

    @property
    def index_timeout(self):
        return float(self.cfg["index_timeout"])


def pick_rate(arg, estimate, allow_slow, network):
    if arg in (None, "auto"):
        if estimate is None and network == "regtest":
            warn("the regtest node has no fee estimate yet; using 1 sat/vB")
            return 1.0
        if estimate is None:
            raise Refusal("no next-block fee estimate available; pass --fee-rate")
        rate = max(estimate, 1.0)
    else:
        try:
            rate = float(arg)
        except ValueError:
            raise Refusal(f"--fee-rate must be a number or auto, got {arg!r}") from None
    check_fee_rate(rate, estimate, allow_slow)
    if estimate is None and network != "regtest":
        warn("no fee estimate available; using the rate you gave")
    return rate


# ---------------------------------------------------------------- lock creation (reliq in steps 2-7)
def new_passphrase(io):
    p1 = io.secret("New passphrase for this lock: ")
    if len(p1) < MIN_PASSPHRASE:
        raise Refusal(f"passphrase must be at least {MIN_PASSPHRASE} characters")
    p2 = io.secret("Same passphrase again: ")
    if p1 != p2:
        raise Refusal("the passphrases differ")
    return p1


def make_lock(ctx, v, level):
    """PQSB p2wsh new into a temp dir, encrypt, verify the backup. Marks the vault backed-up."""
    passphrase = new_passphrase(ctx.io)
    say(f"making a level {level} lock ...")
    with ctx.home.plaintext_dir() as d:
        lock_path = os.path.join(d, "lock.json")
        address = ctx.pqsb.new_lock(lock_path, level, ctx.network)
        halt("lock-plaintext")
        with open(lock_path, "rb") as f:
            plain = f.read()
        back = v.store_lock(plain, passphrase)              # writes lock.enc, reads it back, compares bytes
        doc = json.loads(back)
        if doc.get("network") != PQSB_NETWORK[ctx.network]:
            raise Refusal("the lock file is for another network")
        if doc.get("spent_by"):
            raise Refusal("a new lock file already records a spend")
        if p2wsh_address(doc["script"], ctx.network) != address:
            raise Refusal("the address derived from the decrypted lock file differs from PQSB's: backup not verified")
    v.save(state="backed-up", address=address, level=level)
    say(f"lock {address}: lock.enc written and verified (decrypted copy matches, address re-derived)")
    return address


def confirm_backup(ctx, v):
    say(f"\nCopy {v.path('lock.enc')} to somewhere off this machine now.")
    say("It is encrypted; you will need it and the passphrase to get the asset out. Lose either and it is gone.")
    ans = ctx.io.ask("Type 'copied' when the copy is made: ")
    if ans.strip().lower() != "copied":
        raise Refusal(f"backup not confirmed, nothing was sent. Continue later with: reliq in --resume {v.id}")


# ---------------------------------------------------------------- verification against an indexer
def verify_asset_at(ctx, asset, outpoint, address, expect_offset=None):
    """Rule 4: the indexer must show the asset in `outpoint` at `address`. Returns the offset (0 for runes and
    plain bitcoin; for bitcoin the chain is enough: the output pays the lock)."""
    if asset["kind"] == "inscription":
        return wait_inscription(ctx.idx, asset["id"], outpoint, address, ctx.index_timeout, note, expect_offset)
    txid, n = outpoint.split(":")
    t = ctx.chain.tx(txid)
    if not t or int(n) >= len(t["vout"]) or t["vout"][int(n)]["address"] != address:
        raise Refusal(f"{outpoint} does not pay {address}")
    if asset["kind"] == "btc":
        return 0
    if asset["kind"] == "alkane":
        wait_alkanes(Alkanes(ctx.cfg, ctx.network), ctx.chain.height(), outpoint, asset["id"], asset["amount"],
                     ctx.index_timeout, note)
        return 0
    wait_runes(ctx.idx, outpoint, asset["rune"], asset["amount"], ctx.index_timeout, note)
    return 0


# ---------------------------------------------------------------- reliq in
def cmd_in(args, home):
    home.acquire()
    if args.resume:
        v = home.find(args.resume)
        ctx = Ctx(home, v.network, args.mainnet_i_understand)
        return resume_in(ctx, v, args)
    ctx = Ctx(home, args.network, args.mainnet_i_understand)
    if not args.asset:
        raise Refusal("--asset is required (or --resume VAULT)")
    asset = parse_asset(args.asset)
    level = args.level or DEFAULT_LEVEL
    check_level(level)
    reserve = DEFAULT_RESERVE if args.reserve is None else args.reserve
    if asset["kind"] == "btc":                   # the bitcoin is the lock output; its fees come out of it
        if args.reserve is not None:
            raise Refusal("--reserve does not apply to plain bitcoin: the amount is the lock output's value")
        reserve = asset["sats"]
    elif asset["kind"] == "inscription":
        check_not_brc20_transfer(ctx.cfg, ctx.network, asset["id"], warn)
    elif asset["kind"] == "alkane":
        Alkanes(ctx.cfg, ctx.network).height()   # the indexer answers before a lock is made
        ctx.cfg["deposit"] = "external"          # ord's wallet does not know alkanes: the deposit is the page's
    est = ctx.chain.estimate_rate()
    rate = pick_rate(args.fee_rate, est, args.allow_slow, ctx.network)
    check_reserve(reserve, max(rate, est or 0))
    if not ctx.external_deposit:
        ctx.wallet.wait_synced(ctx.chain.height())
        if not ctx.wallet.wallet_has(asset):
            raise Refusal(f"{asset_label(asset)} is not in the ord wallet")
    v = ctx.home.new_vault(ctx.network, {"asset": asset, "reserve": reserve, "level": level,
                                         "pqsb_commit": ctx.pqsb.version(), "reliq_version": __version__,
                                         "deposit": ctx.cfg["deposit"]})
    say(f"vault {v.id} ({ctx.network})")
    make_lock(ctx, v, level)
    return fund(ctx, v, rate)


def resume_in(ctx, v, args):
    state = v.meta["state"]
    if v.meta.get("deposit") in ("external", "ord-wallet"):
        ctx.cfg["deposit"] = v.meta["deposit"]       # the way the vault was made (an alkane's is always external)
    if state == "created":
        raise Refusal(f"vault {v.id} never got a verified lock; it holds nothing. Start a new one with reliq in.")
    if state == "backed-up":
        if v.meta.get("funding_from"):
            raise Refusal(f"vault {v.id} is the destination of vault {v.meta['funding_from']}; nothing to deposit")
        if v.meta.get("deposit") == "deal":
            raise Refusal(f"vault {v.id} is a market purchase: reliq market buy --resume {v.id}")
        est = ctx.chain.estimate_rate()
        rate = pick_rate(args.fee_rate, est, args.allow_slow, ctx.network)
        check_reserve(v.meta["reserve"], max(rate, est or 0))
        if not ctx.external_deposit:
            ctx.wallet.wait_synced(ctx.chain.height())
            if not ctx.wallet.wallet_has(v.meta["asset"]):
                raise Refusal(f"{asset_label(v.meta['asset'])} is not in the ord wallet")
        return fund(ctx, v, rate, resumed=True)
    if state == "funding":
        if v.meta.get("funding_from"):
            raise Refusal(f"vault {v.id} is funded by the spend of vault {v.meta['funding_from']}: "
                          f"run reliq out {v.meta['funding_from']}")
        return finish_funding(ctx, v)
    raise Refusal(f"vault {v.id} is {state}; nothing to resume")


def deposit_link(ctx, v, rate):
    m = v.meta
    q = urllib.parse.urlencode({"net": ctx.network, "lock": m["address"], "asset": asset_label(m["asset"]),
                                "reserve": m["reserve"], "rate": f"{rate:g}", "vault": v.id})
    return ctx.cfg["page_url"].rstrip("/") + "/#deposit?" + q


def fund(ctx, v, rate, resumed=False):
    m = v.meta
    address, reserve = m["address"], m["reserve"]
    confirm_backup(ctx, v)
    say(f"\nlock address  {address}")
    say(f"reserve       {reserve:,} sat (the lock output's value)")
    say(f"hops          {hops_left(reserve, 0, rate)} lock-to-lock moves at {rate:g} sat/vB "
        f"({spend_fee(rate):,} sat each)")
    if m.get("fund_txid"):
        raise Refusal(f"vault {v.id} already records funding {m['fund_txid']}; a lock takes one deposit")
    utxos = ctx.chain.utxos(address)
    if ctx.external_deposit:
        if len(utxos) > 1:
            raise Refusal(f"lock address {address} already holds {len(utxos)} outputs; a lock takes one deposit. "
                          "Nothing more will be sent. Run reliq list --check.")
        if not (resumed and len(utxos) == 1):
            check_address_unused(address, utxos)
            say("\nDeposit the asset from your wallet on this page (it shows this lock address; check it matches):")
            say(f"  {deposit_link(ctx, v, rate)}")
            say("Waiting for the deposit to appear (Ctrl-C is safe: continue with "
                f"reliq in --resume {v.id}) ...")
        dep = wait_for_deposit(ctx, address)
        v.save(state="funding", fund_rate=rate, fund_txid=dep["txid"])
        say(f"deposit seen: {dep['txid']}")
        return finish_funding(ctx, v)
    check_address_unused(address, utxos)
    v.save(state="funding", fund_rate=rate)
    txid = ctx.wallet.send(m["asset"], address, reserve, rate)
    v.save(fund_txid=txid)
    say(f"sent: {txid}")
    return finish_funding(ctx, v)


def wait_for_deposit(ctx, address):
    deadline = time.time() + float(ctx.cfg["deposit_timeout"])
    while True:
        utxos = ctx.chain.utxos(address)
        if len(utxos) == 1:
            return utxos[0]
        if len(utxos) > 1:
            raise Refusal(f"{address} received {len(utxos)} outputs; a lock takes one deposit. "
                          "Not choosing one. Run reliq list --check.")
        if time.time() > deadline:
            raise Refusal("no deposit seen yet; nothing has changed. Continue later with reliq in --resume")
        time.sleep(float(ctx.cfg["poll_interval"]) if ctx.network == "regtest" else 10)


def finish_funding(ctx, v):
    m = v.meta
    address = m["address"]
    txid = m.get("fund_txid")
    if not txid:
        utxos = ctx.chain.utxos(address)
        if len(utxos) != 1:
            raise Refusal(f"vault {v.id} was being funded but no funding txid was recorded and the address holds "
                          f"{len(utxos)} output(s). Nothing is sent again. Check your wallet's history; "
                          "if a send is unconfirmed, run this again after it confirms.")
        txid = utxos[0]["txid"]
        v.save(fund_txid=txid)
    tx = ctx.chain.wait_confirmed(txid, say)
    outs = [o for o in tx["vout"] if o["address"] == address]
    if len(outs) != 1:
        raise Refusal(f"funding transaction {txid} pays the lock {len(outs)} times, expected once")
    vout, value = outs[0]["n"], outs[0]["sats"]
    outpoint = f"{txid}:{vout}"
    v.write_file("fund.hex", (ctx.chain.raw_tx(txid) + "\n").encode())
    offset = verify_asset_at(ctx, m["asset"], outpoint, address)
    v.save(state="funded", outpoint=outpoint, value=value, offset=offset)
    say(f"funded: {asset_label(m['asset'])} is in {outpoint} ({value:,} sat, offset {offset}), "
        f"confirmed by the indexer{'s' if ctx.idx.kind == 'public' else ''}")
    if offset:
        warn(f"the inscription is at offset {offset}, not 0: only {value - offset - 1:,} sat of the output can pay fees")
    rate = m.get("fund_rate") or 1.0
    say(f"hops left at {rate:g} sat/vB: {hops_left(value, offset, rate)}")
    say(f"vault {v.id} funded")
    return 0


# ---------------------------------------------------------------- reliq out
def cmd_out(args, home):
    home.acquire()
    v = home.find(args.vault)
    ctx = Ctx(home, v.network, args.mainnet_i_understand)
    m = v.meta
    if m["state"] == "spent-pending":
        return broadcast_and_finish(ctx, v, args.to)
    check_can_build_spend(m)
    if not args.to:
        raise Refusal("--to is required: an address, or new-lock")
    asset = m["asset"]

    # 2. re-check the chain: our UTXO unspent, asset still in it, and no other UTXO at the lock
    o = ctx.chain.outspent(m["outpoint"])
    if not o or not o["unspent"]:
        raise Refusal(f"the lock's output {m['outpoint']} is spent or unknown; run reliq list --check")
    value = o["sats"]
    if value != m["value"]:
        raise Refusal(f"the lock's output holds {value:,} sat, the vault recorded {m['value']:,}")
    offset = verify_asset_at(ctx, asset, m["outpoint"], m["address"], expect_offset=m["offset"])
    extras = extra_utxos(ctx.chain.utxos(m["address"]), m["outpoint"])

    # 4-5. fee and asset safety
    est = ctx.chain.estimate_rate()
    rate = pick_rate(args.fee_rate, est, args.allow_slow, ctx.network)
    fee = spend_fee(rate)
    check_asset_survives(value, offset, fee)
    out_value = value - fee

    dest_vault = None
    if args.to == "new-lock":
        level = args.level or m["level"]
        check_level(level)
        try:                                     # the new lock must be able to pay its own spend later
            check_asset_survives(out_value, offset, fee)
        except Refusal as e:
            raise Refusal(f"the new lock would hold {out_value:,} sat and could not pay its own spend at "
                          f"{rate:g} sat/vB ({e}). Send it to an ordinary address instead.") from None
    else:
        try:
            check_network_address(args.to, ctx.network)
        except AddressError as e:
            raise Refusal(f"--to {args.to}: {e}") from None
        check_destination_not_a_used_lock(args.to, [x.meta for x in ctx.home.vaults()])

    if extras:
        warn(f"the lock address holds {len(extras)} other output(s) besides the asset's:")
        for u in extras:
            warn(f"  {u['txid']}:{u['vout']}  {u['sats']:,} sat")
        warn("after this spend they can never be spent (a lock signs once). They will be stranded.")
        if ctx.io.ask("Type 'strand' to spend anyway: ").strip() != "strand":
            raise Refusal("not confirmed; nothing was built")

    # 6. passphrase first, so a wrong one fails before anything else happens
    passphrase = ctx.io.secret(f"Passphrase of vault {v.id}: ")
    plain = v.decrypt_lock(passphrase)
    doc = json.loads(plain)
    check_lock_file_unspent(doc.get("spent_by"), m)
    if p2wsh_address(doc["script"], ctx.network) != m["address"]:
        raise Refusal("the decrypted lock file is not this vault's lock")
    del doc

    if args.to == "new-lock":
        dest_vault = ctx.home.new_vault(ctx.network, {"asset": asset, "reserve": out_value, "level": level,
                                                      "pqsb_commit": ctx.pqsb.version(), "funding_from": v.id,
                                                      "reliq_version": __version__})
        say(f"new vault {dest_vault.id} for the destination lock")
        make_lock(ctx, dest_vault, level)
        confirm_backup(ctx, dest_vault)
        to = dest_vault.meta["address"]
    else:
        to = args.to

    say(f"spending {m['outpoint']} ({value:,} sat) to {to}, fee {fee:,} sat at {rate:g} sat/vB ...")
    with ctx.home.plaintext_dir() as d:
        lock_path = os.path.join(d, "lock.json")
        fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(plain)
        del plain
        halt("spend-plaintext")
        raw, txid, pchecks = ctx.pqsb.spend(lock_path, m["outpoint"], value, to, fee, v.path("fund.hex"))
        decoded = parse_tx(raw, ctx.network)
        if decoded["txid"] != txid:
            raise Refusal("PQSB's reported txid differs from its transaction's")
        check_spend_tx(decoded, m["outpoint"], to, out_value)
        with open(lock_path, "rb") as f:
            changed = f.read()
        if json.loads(changed).get("spent_by") != txid:
            raise Refusal("PQSB did not record the spend in its lock file; not using the spend")
        # record the spend before anything can broadcast it, then re-encrypt the changed lock file
        v.write_file("spend.hex", (raw + "\n").encode())
        v.save(state="spent-pending", spend_txid=txid, spend_to=to, spend_fee=fee, spend_rate=rate,
               spend_to_vault=dest_vault.id if dest_vault else None, pqsb_checks=pchecks, lock_enc_has_spend=False)
        if dest_vault:
            dest_vault.save(state="funding", fund_txid=txid)
        v.store_lock(changed, passphrase)
        v.save(lock_enc_has_spend=True)
        del changed
    say(f"spend {txid} built and recorded (vault {v.id} is spent-pending)")
    if pchecks["cons"] != "accepted":
        warn("PQSB's consensus library check did not run (verifier/ not built)")
    halt("before-broadcast")
    return broadcast_and_finish(ctx, v, None)


def broadcast_and_finish(ctx, v, to):
    m = v.meta
    raw = v.read_file("spend.hex").decode().strip()
    check_resume_matches(m, parse_tx(raw, ctx.network)["txid"], to)
    txid = m["spend_txid"]
    if ctx.chain.tx(txid):
        say(f"spend {txid} is already in the mempool or a block")
    else:
        r = ctx.chain.test_accept(raw)
        if r is not None and not r["allowed"]:
            if m.get("sale"):
                raise Refusal(f"testmempoolaccept refused the deal: {r['reason']}. If the buyer spent their inputs, "
                              "the deal can never confirm; the asset is still in the lock, which has signed once. "
                              f"Vault {v.id} stays spent-pending; see docs/MARKETPLACE.md before moving it.")
            raise Refusal(f"testmempoolaccept refused the spend: {r['reason']}. Vault {v.id} stays "
                          f"spent-pending with the same transaction; run reliq out {v.id} again to retry.")
        ctx.chain.broadcast(raw)
        say(f"broadcast {txid}")
    tx = ctx.chain.wait_confirmed(txid, say)
    dest_op = f"{txid}:0"
    out_value = tx["vout"][0]["sats"]
    asset = m["asset"]
    offset = verify_asset_at(ctx, asset, dest_op, m["spend_to"],
                             expect_offset=m.get("spend_offset", m["offset"]) if asset["kind"] == "inscription" else None)
    v.save(state="spent", spend_outpoint=dest_op)
    say(f"spent: {asset_label(asset)} is in {dest_op} at {m['spend_to']} ({out_value:,} sat, offset {offset}), "
        "confirmed by the indexer")
    if m.get("spend_to_vault"):
        dv = ctx.home.find(m["spend_to_vault"])
        dv.write_file("fund.hex", (raw + "\n").encode())
        dv.save(state="funded", fund_txid=txid, outpoint=dest_op, value=out_value, offset=offset)
        rate = m.get("spend_rate") or 1.0
        say(f"vault {dv.id} funded; hops left at {rate:g} sat/vB: {hops_left(out_value, offset, rate)}")
    return 0


# ---------------------------------------------------------------- reliq market
def cmd_market(args, home):
    from . import market_cli as mc
    home.acquire()
    if args.mcmd == "buy":
        if args.resume:
            network = home.find(args.resume).network
        elif not args.listing:
            raise Refusal("give the listing to buy (or --resume VAULT)")
        else:
            network = args.network
        ctx = Ctx(home, network, args.mainnet_i_understand)
        return mc.cmd_buy(ctx, args, say, warn, make_lock, confirm_backup, wait_for_deposit, finish_funding,
                          verify_asset_at, check_level)
    v = home.find(args.vault)
    ctx = Ctx(home, v.network, args.mainnet_i_understand)
    if args.mcmd == "sell":
        return mc.cmd_sell(ctx, v, args, say, verify_asset_at)
    if args.mcmd == "offers":
        return mc.cmd_offers(ctx, v, args, say)
    if args.mcmd == "accept":
        return mc.cmd_accept(ctx, v, args, say, warn, broadcast_and_finish)
    return mc.cmd_unlist(ctx, v, args, say, warn)


# ---------------------------------------------------------------- reliq import
def cmd_import(args, home):
    from .importer import cmd_import as run, read_vault_file
    home.acquire()
    ctx = Ctx(home, read_vault_file(args.file)["network"], args.mainnet_i_understand)
    run(ctx, args.file, say)
    return 0


# ---------------------------------------------------------------- reliq list
LIST_FIELDS = ("id", "network", "state", "level", "address", "asset", "value", "offset", "outpoint", "reserve", "deposit",
               "listing", "spend_txid", "spend_to", "created", "updated", "made_by")


def cmd_list(args, home):
    vaults = home.vaults(args.network)
    if getattr(args, "json", False):            # for the desktop app: recorded state only, no network calls
        print(json.dumps({"home": home.path, "vaults": [{k: v.meta.get(k) for k in LIST_FIELDS if k in v.meta}
                                                         for v in vaults]}), flush=True)
        return 0
    if not vaults:
        say(f"no vaults in {home.path}")
        return 0
    issues = 0
    by_net = {}
    for v in vaults:
        by_net.setdefault(v.network, []).append(v)
    for net, vs in by_net.items():
        ctx = None
        rate = None
        try:
            ctx = Ctx(home, net, True)
            est = ctx.chain.estimate_rate()
            rate = max(est, 1.0) if est is not None else None
        except Refusal as e:
            warn(f"{net}: chain not reachable ({e}); showing recorded state only")
            ctx = None
            if args.check:
                issues += 1
        say(f"{net}" + (f"  (next-block {rate:g} sat/vB, {spend_fee(rate):,} sat a spend)" if rate else ""))
        say(f"  {'vault':<18} {'level':>5}  {'state':<13} {'value':>8} {'offset':>6} {'hops':>4}  asset / address")
        for v in vs:
            m = v.meta
            hops = hops_left(m["value"], m.get("offset", 0), rate) if (rate and m.get("value") and
                                                                       m["state"] == "funded") else "-"
            say(f"  {v.id:<18} {m.get('level', '?'):>5}  {m['state']:<13} {m.get('value', '-'):>8} "
                f"{m.get('offset', '-'):>6} {hops:>4}  {asset_label(m['asset'])}")
            say(f"  {'':<18} {'':>5}  {'':<13} {'':>8} {'':>6} {'':>4}  {m.get('address', '-')}")
            if args.check and ctx:
                for problem in check_vault(ctx, v):
                    issues += 1
                    say(f"    ! {problem}")
    if args.check:
        say(f"\n{issues} problem(s) found" if issues else "\nall vaults agree with the chain")
    return 1 if issues else 0


def check_vault(ctx, v):
    m = v.meta
    state = m["state"]
    out = []
    utxos = ctx.chain.utxos(m["address"]) if m.get("address") else []
    if state in ("created", "backed-up"):
        if utxos and not (m.get("deposit") == "external" and len(utxos) == 1):
            out.append(f"the lock address holds {len(utxos)} output(s) though reliq never funded it")
        elif utxos:
            out.append(f"a deposit is waiting: run reliq in --resume {v.id}")
        return out
    if state == "funding":
        return [f"funding not finished: run reliq in --resume {v.id}" if not m.get("funding_from")
                else f"funded by vault {m['funding_from']}'s spend, not finished: run reliq out {m['funding_from']}"]
    if state == "spent-pending":
        out.append(f"spend {m['spend_txid']} recorded but not confirmed: run reliq out {v.id}")
    if state == "funded":
        o = ctx.chain.outspent(m["outpoint"])
        if not o or not o["unspent"]:
            out.append(f"the lock's output {m['outpoint']} is spent or missing, but no spend is recorded")
        else:
            saved = ctx.cfg["index_timeout"]
            ctx.cfg["index_timeout"] = 0
            try:
                verify_asset_at(ctx, m["asset"], m["outpoint"], m["address"], expect_offset=m.get("offset"))
            except Refusal as e:
                out.append(str(e))
            finally:
                ctx.cfg["index_timeout"] = saved
    stranded = extra_utxos(utxos, m.get("outpoint", "")) if state != "spent" else utxos
    if stranded:
        total = sum(u["sats"] for u in stranded)
        out.append(f"{len(stranded)} extra output(s) at the lock address ({total:,} sat): "
                   + ("stranded, the lock is spent" if state == "spent" else "they cannot be spent with the lock's one spend"))
    return out


# ---------------------------------------------------------------- main
def build_parser():
    p = argparse.ArgumentParser(prog="reliq", description="Move inscriptions and runes into PQSB locks and out.")
    p.add_argument("--version", action="version", version=f"reliq {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--fee-rate", default="auto", help="sat/vB, or auto (the next-block estimate)")
        sp.add_argument("--allow-slow", action="store_true", help="allow a fee rate under the next-block estimate")
        sp.add_argument("--mainnet-i-understand", action="store_true", help="required on mainnet")
        sp.add_argument("--level", type=int, default=None, help=f"PQSB level of a new lock (default {DEFAULT_LEVEL})")

    a = sub.add_parser("in", help="make a lock and move an asset into it")
    a.add_argument("--asset", help="inscription id, AMOUNT:RUNE, AMOUNT@BLOCK:TX (an alkane, base units), "
                                   "or plain bitcoin such as 50000sat")
    a.add_argument("--reserve", type=int, default=None,
                   help=f"the lock output's value in sat (default {DEFAULT_RESERVE:,}; not for plain bitcoin)")
    a.add_argument("--network", default="regtest", choices=("regtest", "signet", "testnet", "mainnet"))
    a.add_argument("--resume", metavar="VAULT", help="finish a vault whose funding was interrupted")
    common(a)

    o = sub.add_parser("out", help="spend a lock to an address or a new lock")
    o.add_argument("vault")
    o.add_argument("--to", help="destination address, or new-lock")
    common(o)

    mk = sub.add_parser("market", help="sell a locked inscription or runes, or buy them into a new lock")
    ms = mk.add_subparsers(dest="mcmd", required=True)
    s = ms.add_parser("sell", help="list a vault's inscription or runes on the Nostr relays")
    s.add_argument("vault")
    s.add_argument("--price", type=int, help="in sats")
    s.add_argument("--payout", help="the address the price is paid to")
    s.add_argument("--mainnet-i-understand", action="store_true", help="required on mainnet")
    s = ms.add_parser("offers", help="show a listing's offers and whether each passes every check")
    s.add_argument("vault")
    s.add_argument("--json", action="store_true", help="one JSON object on stdout (for the desktop app)")
    s.add_argument("--mainnet-i-understand", action="store_true", help="required on mainnet")
    s = ms.add_parser("accept", help="sign one offer with the lock and broadcast the deal")
    s.add_argument("vault")
    s.add_argument("offer", nargs="?")
    s.add_argument("--mainnet-i-understand", action="store_true", help="required on mainnet")
    s = ms.add_parser("unlist", help="mark the listing withdrawn (or sold)")
    s.add_argument("vault")
    s.add_argument("--mainnet-i-understand", action="store_true", help="required on mainnet")
    s = ms.add_parser("buy", help="make a new lock and the page link to buy a listing into it")
    s.add_argument("listing", nargs="?", help="the listing's id, or 30402:<pubkey>:<lock address>")
    s.add_argument("--network", default="regtest", choices=("regtest", "signet", "testnet", "mainnet"))
    s.add_argument("--resume", metavar="VAULT", help="keep waiting for a purchase's deal")
    s.add_argument("--level", type=int, default=None, help=f"PQSB level of your new lock (default {DEFAULT_LEVEL})")
    s.add_argument("--mainnet-i-understand", action="store_true", help="required on mainnet")

    im = sub.add_parser("import", help="take in a vault file the page made (a purchase without reliq)")
    im.add_argument("file")
    im.add_argument("--mainnet-i-understand", action="store_true", help="required on mainnet")

    lst = sub.add_parser("list", help="show vaults")
    lst.add_argument("--network", default=None, choices=("regtest", "signet", "testnet", "mainnet"))
    lst.add_argument("--check", action="store_true", help="compare each vault with the chain and the indexer")
    lst.add_argument("--json", action="store_true", help="the recorded vaults as JSON (for the desktop app)")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    home = Home(config.home_path())
    try:
        if args.cmd == "in":
            return cmd_in(args, home)
        if args.cmd == "out":
            return cmd_out(args, home)
        if args.cmd == "market":
            return cmd_market(args, home)
        if args.cmd == "import":
            return cmd_import(args, home)
        return cmd_list(args, home)
    except Refusal as e:
        print(f"refused: {e}", file=sys.stderr, flush=True)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted; nothing half-done is left behind. Re-run the same command to continue.",
              file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
