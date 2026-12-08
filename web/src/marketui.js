// The market screens: #market (listings) and #buy?… (one offer, one step per screen). docs/MARKETPLACE.md.
//
// The page never holds anything: listings and offers are Nostr events on public relays, the buyer's wallet signs,
// and the seller's reliq checks the offer against the chain before its lock signs.
import { addressType, finalizeSigned } from "./deposit.js";
import { services, Chain, Xverse } from "./api.js";
import { WALLETS, walletError } from "./wallets.js";
import {
  DEFAULT_RELAYS, FEE_ADDRESS, LISTING_KIND, PADDING_MAX, PADDING_MIN, SIGHASH_SINGLE, TOPIC,
  buildCancel, buildOffer, buildPrep, latestListings, marketFee, offerEvent, offerFromSigned, publishRelays, queryRelays,
} from "./market.js";
import { app, sat, h, addressBlock, logView, screen, errorBox } from "./ui.js";
import * as btc from "@scure/btc-signer";
import { base64 } from "@scure/base";

const STEPS = ["listing", "wallet", "coins", "review", "sign", "offer"];
const short = (s) => (s.length > 20 ? `${s.slice(0, 10)}…${s.slice(-8)}` : s);

function relaysFor(p) {
  if (p.net === "regtest") {
    if (!/^ws:\/\/(127\.0\.0\.1|localhost):\d+$/.test(p.relay || "")) throw new Error("regtest needs a local relay= in the link");
    return [p.relay];
  }
  return DEFAULT_RELAYS;
}

function context(p) {
  const net = p.net || "mainnet";
  if (!["mainnet", "regtest"].includes(net)) throw new Error(`the market runs on mainnet; the link says ${net}`);
  const svc = services(net, p.api);
  return { net, p, relays: relaysFor({ ...p, net }), chain: new Chain(svc), xverse: new Xverse(svc) };
}

// A picture of the inscription: Xverse's thumbnail (a plain image whatever the content type, so no inscription
// script runs on this page), linking to the full inscription on ordinals.com. Mainnet only; nothing if it fails.
const THUMB = { mainnet: "https://ord.xverse.app/thumbnail/" };
function preview(ctx, id, big) {
  if (!THUMB[ctx.net] || !/^[0-9a-f]{64}i\d+$/.test(id || "")) return null;
  const box = h(big ? "a.preview.big" : "a.preview", { href: `https://ordinals.com/inscription/${id}`, target: "_blank",
    rel: "noopener", title: "open the inscription on ordinals.com" });
  box.append(h("img", { src: THUMB[ctx.net] + id, alt: `inscription ${id}`, loading: "lazy", referrerpolicy: "no-referrer",
    onerror: () => box.remove() }));
  return box;
}

const keep = (p) => ["api", "relay"].filter((k) => p[k]).map((k) => `&${k}=${encodeURIComponent(p[k])}`).join("");

// Is the listing still real? Its lock output unspent, and the indexer shows the inscription in it.
async function verifyListing(ctx, L) {
  const [txid, vout] = L.outpoint.split(":");
  const spent = await ctx.chain.outspend(txid, Number(vout));
  if (spent.spent) return { ok: false, why: "sold or moved: the lock's output is spent" };
  const t = await ctx.chain.tx(txid);
  const out = t.vout[Number(vout)];
  if (!out || out.value !== L.value || out.scriptpubkey_address !== L.lock) return { ok: false, why: "the lock's output differs from the listing" };
  const i = await ctx.xverse.inscription(L.asset);
  if (i.unavailable) return { ok: true, out, note: `indexer unavailable (${i.unavailable}); reliq checks again` };
  if (!i.found || i.outpoint !== L.outpoint || i.offset !== L.offset) return { ok: false, why: "the indexer shows the inscription elsewhere" };
  return { ok: true, out };
}

// ---------------------------------------------------------------- #market
export async function startMarket(p) {
  document.body.classList.add("in-app");
  let ctx;
  try {
    ctx = context(p);
  } catch (e) {
    return screen({ title: "Market", body: [errorBox(e.message)], actions: [h("a.btn", { href: "#" }, "back")] });
  }
  const log = logView();
  const list = h("div.listings");
  screen({
    title: "Market",
    body: [
      h("p", "Inscriptions for sale in PQSB locks. A purchase moves the inscription straight from the seller's lock into a new lock of yours, in one transaction: the seller is paid in the same transaction, or nothing happens."),
      FEE_ADDRESS[ctx.net] ? null : errorBox(`The market is not open on ${ctx.net} yet.`),
      log.el, list,
    ],
  });
  const busy = log.add("busy", `reading ${ctx.relays.length} relay(s) …`);
  try {
    const f = p.listing ? { ids: [p.listing], kinds: [LISTING_KIND] } : { kinds: [LISTING_KIND], "#t": [TOPIC], limit: 200 };
    const all = latestListings(await queryRelays(ctx.relays, [f]))
      .filter((l) => l.network === ctx.net && (p.listing || l.status === "active"))
      .sort((a, b) => b.createdAt - a.createdAt);
    busy.remove();
    if (!all.length) return log.add("info", p.listing ? "listing not found on the relays" : "no listings yet");
    log.add("ok", `${all.length} listing(s)`);
    for (const L of all) list.append(listingCard(ctx, L));
  } catch (e) {
    busy.remove();
    log.add("err", e.message);
  }
}

function listingCard(ctx, L) {
  const state = h("span.t", "checking …");
  const card = h("div.listing",
    preview(ctx, L.asset),
    h("dl.kv",
      h("dt", "inscription"), h("dd", L.asset),
      h("dt", "price"), h("dd", `${sat(L.price)} + market fee ${sat(L.fee)}`),
      h("dt", "lock"), h("dd", `${short(L.lock)} · level ${L.level} · ${L.status}`),
      h("dt", "state"), h("dd", state)),
    h("p", { style: "color:var(--dim)" }, "To buy, make your own lock first. reliq prints the link that continues here:"),
    h("pre.block", `reliq market buy ${L.id} --network ${ctx.net}${ctx.net === "mainnet" ? " --mainnet-i-understand" : ""}`));
  verifyListing(ctx, L).then((v) => { state.textContent = v.ok ? (v.note || "the lock holds it") : v.why; })
    .catch((e) => { state.textContent = `could not check: ${e.message}`; });
  return card;
}

// ---------------------------------------------------------------- #buy
export async function startBuy(p) {
  document.body.classList.add("in-app");
  let ctx;
  try {
    ctx = context(p);
    if (!/^[0-9a-f]{64}$/.test(p.listing || "")) throw new Error("this link has no listing. Use the link reliq market buy printed.");
    if (addressType(p.lock || "", ctx.net) !== "p2wsh") throw new Error("the lock in this link is not a P2WSH address");
    if (!FEE_ADDRESS[ctx.net] && !(ctx.net === "regtest" && p.fee)) throw new Error(`the market is not open on ${ctx.net} yet`);
    ctx.feeAddress = FEE_ADDRESS[ctx.net] || p.fee;
  } catch (e) {
    return screen({ title: "This link does not work", body: [errorBox(e.message)], actions: [h("a.btn", { href: "#" }, "back")] });
  }
  ctx.newLock = p.lock;
  stepListing(ctx);
}

async function stepListing(ctx) {
  const log = logView();
  screen({ steps: STEPS, at: 0, title: "The listing and your new lock", body: [log.el] });
  const busy = log.add("busy", "reading the listing and the chain …");
  try {
    const [L] = latestListings(await queryRelays(ctx.relays, [{ ids: [ctx.p.listing], kinds: [LISTING_KIND] }]));
    if (!L) throw new Error("listing not found on the relays");
    if (L.network !== ctx.net) throw new Error(`the listing is for ${L.network}`);
    // the newest version of this listing, in case it was withdrawn or sold since
    const [now] = latestListings(await queryRelays(ctx.relays, [{ kinds: [LISTING_KIND], authors: [L.pubkey], "#d": [L.lock] }]));
    if (now && now.status !== "active") throw new Error(`the listing is ${now.status}`);
    const v = await verifyListing(ctx, L);
    if (!v.ok) throw new Error(v.why);
    busy.remove();
    ctx.listing = L;
    ctx.lockOut = { script: v.out.scriptpubkey, value: v.out.value };
    screen({
      steps: STEPS, at: 0,
      title: "Is this your new lock?",
      body: [
        h("p", "Compare it with the lock address reliq market buy printed, all of it. The inscription moves into it."),
        addressBlock(ctx.newLock),
        preview(ctx, L.asset, true),
        h("dl.kv",
          h("dt", "inscription"), h("dd", L.asset),
          h("dt", "price"), h("dd", `${sat(L.price)} to the seller`),
          h("dt", "market fee"), h("dd", sat(marketFee(L.price))),
          h("dt", "seller's lock"), h("dd", `${short(L.lock)} (level ${L.level})`),
          v.note ? [h("dt", "note"), h("dd", v.note)] : null),
      ],
      actions: [h("button.primary", { onclick: () => stepWallet(ctx) }, "it matches"), h("a.btn", { href: "#" }, "it does not")],
    });
  } catch (e) {
    busy.remove();
    log.add("err", e.message);
  }
}

function stepWallet(ctx, error) {
  const choices = Object.entries(WALLETS).map(([id, w]) =>
    w.installed()
      ? h("button", { onclick: () => connect(ctx, id) }, w.name, h("small", "installed"))
      : h("a.btn", { href: w.url, target: "_blank", rel: "noopener" }, w.name, h("small", "not found: install it")));
  screen({
    steps: STEPS, at: 1, title: "Connect the wallet that pays",
    body: [h("p", "It pays the price, the market fee and the miner fee, and adds a small padding UTXO in front of the inscription."),
      h("div.wallets", choices), error ? errorBox(error) : null],
    actions: [h("button", { onclick: () => stepListing(ctx) }, "back")],
  });
}

async function connect(ctx, id) {
  try {
    ctx.wallet = await WALLETS[id].connect(ctx.net);
    ctx.walletId = id;
    addressType(ctx.wallet.payment.address, ctx.net);
  } catch (e) {
    return stepWallet(ctx, walletError(e));
  }
  stepCoins(ctx);
}

const clean = (u) => u.confirmed && !u.inscriptions.length && !u.runes.length;

async function stepCoins(ctx) {
  const log = logView();
  const pay = ctx.wallet.payment;
  screen({ steps: STEPS, at: 2, title: "Your coins", body: [h("dl.kv", h("dt", "payment"), h("dd", pay.address)), log.el] });
  const busy = log.add("busy", "reading your UTXOs …");
  try {
    const [utxos, fees] = await Promise.all([ctx.xverse.utxos(pay.address), ctx.chain.fees().catch(() => null)]);
    busy.remove();
    ctx.fees = fees;
    const usable = utxos.filter(clean).map((u) => ({ ...u, address: pay.address, publicKey: pay.publicKey }));
    const pads = usable.filter((u) => u.value >= PADDING_MIN && u.value <= PADDING_MAX).sort((a, b) => a.value - b.value);
    if (!pads.length) return stepPrep(ctx, usable, log);
    ctx.padding = pads[0];
    const L = ctx.listing;
    const need = L.price + marketFee(L.price) + 3000;
    const payc = usable.filter((u) => u !== ctx.padding && u.value >= need).sort((a, b) => a.value - b.value);
    if (!payc.length) throw new Error(`no single confirmed UTXO of at least about ${sat(need)} without inscriptions or runes. A deal takes one payment input: consolidate in your wallet first.`);
    ctx.payment = payc[0];
    log.add("ok", `padding ${sat(ctx.padding.value)}, payment ${sat(ctx.payment.value)}`);
    setTimeout(() => stepReview(ctx), 500);
  } catch (e) {
    busy.remove();
    log.add("err", e.message);
  }
}

// No small clean UTXO: split one off first; it has to confirm before the offer.
function stepPrep(ctx, usable, log) {
  const rate = Math.max(1, Math.ceil(ctx.fees?.halfHourFee || 1));
  let built;
  try {
    built = buildPrep({ network: ctx.net, payment: usable.sort((a, b) => b.value - a.value), paymentAddress: ctx.wallet.payment.address, feeRate: rate });
  } catch (e) {
    return log.add("err", e.message);
  }
  log.add("warn", "a deal needs a small padding UTXO in front of the inscription; your wallet has none");
  app.querySelector(".screen").append(
    h("p", `Make one: a transaction to yourself, 600 sat plus change, fee ${sat(built.fee)} at ${rate} sat/vB. Come back to this page when it confirms.`),
    h("div.actions", h("button.primary", { onclick: async () => {
      try {
        const signed = await WALLETS[ctx.walletId].sign(built.psbtBase64, built.toSign);
        const raw = finalizeSigned(btc.Transaction.fromPSBT(base64.decode(signed)));
        const txid = await ctx.chain.broadcast(raw.hex);
        log.add("ok", `sent ${txid}; reload this page after it confirms`);
      } catch (e) {
        log.add("err", walletError(e));
      }
    } }, "make the padding UTXO")));
}

function stepReview(ctx, rateIn) {
  const L = ctx.listing;
  const rate = rateIn ?? Math.max(1, Math.ceil(ctx.fees?.fastestFee || 1));
  let built = null;
  let error = null;
  try {
    built = buildOffer({ network: ctx.net, listing: L, lockOut: ctx.lockOut, newLock: ctx.newLock, padding: ctx.padding,
      payment: ctx.payment, changeAddress: ctx.wallet.payment.address, feeAddress: ctx.feeAddress, feeRate: rate });
  } catch (e) {
    error = e.message;
  }
  const rateInput = h("input", { type: "number", min: 1, step: 1, value: rate, style: "max-width:120px" });
  rateInput.addEventListener("change", () => stepReview(ctx, Math.max(1, Math.round(Number(rateInput.value) || 1))));
  const row = (a, b, c, cls) => h(cls ? `tr.${cls}` : "tr", h("td", a), h("td.a", b), h("td.v", c));
  const rows = built ? [
    row("in 0", [`${short(ctx.padding.txid)}:${ctx.padding.vout}`, h("span.t", "padding, yours")], sat(ctx.padding.value)),
    row("in 1", [L.outpoint.slice(0, 16) + "…", h("span.t", "the seller's lock, with the inscription")], sat(L.value)),
    row("in 2", [`${short(ctx.payment.txid)}:${ctx.payment.vout}`, h("span.t", "payment, yours")], sat(ctx.payment.value)),
    row("out 0", [ctx.newLock, h("span.t", `your new lock; the inscription at offset ${built.landsAt}`)], sat(built.receive), "lock"),
    row("out 1", [L.payout, h("span.t", "the seller")], sat(L.price)),
    row("out 2", [ctx.wallet.payment.address, h("span.t", "your change")], sat(built.change)),
    row("out 3", [ctx.feeAddress, h("span.t", "market fee")], sat(built.fee)),
    row("out 4", ["OP_RETURN", h("span.t", "8 bytes the seller's lock fills in")], ""),
    row("fee", `about ${built.vsize} vB with the lock's signature × ${rate} sat/vB`, sat(built.minerFee)),
  ] : [];
  screen({
    steps: STEPS, at: 3, title: "Review the offer",
    body: [
      h("dl.kv", h("dt", "fee rate"), h("dd", h("span.row", { style: "align-items:center" }, rateInput,
        h("span", { style: "color:var(--faint)" }, ctx.fees ? `sat/vB · next block now: ${ctx.fees.fastestFee}` : "sat/vB")))),
      built ? h("table.tx", rows) : errorBox(error),
      h("p", { style: "color:var(--dim)" }, "Your wallet signs your two inputs with SIGHASH_SINGLE: each signature covers every input, its own output, and nothing the seller could use to pay themselves more or send the inscription elsewhere. The seller's reliq signs last; until then you can withdraw the offer."),
    ],
    actions: [
      h("button.primary", { disabled: !built, onclick: () => stepSign(ctx, built, rate) }, `sign in ${WALLETS[ctx.walletId].name}`),
      h("button", { onclick: () => stepCoins(ctx) }, "back"),
    ],
  });
}

async function stepSign(ctx, built, rate) {
  const log = logView();
  screen({ steps: STEPS, at: 4, title: `Sign in ${WALLETS[ctx.walletId].name}`,
    body: [h("p", "The wallet signs inputs 0 and 2 only. Check that output 0 goes to your new lock."), log.el] });
  try {
    log.add("busy", "waiting for the wallet …");
    const signed = await WALLETS[ctx.walletId].sign(built.psbtBase64, built.toSign.map((i) => ({ ...i, sighash: SIGHASH_SINGLE })));
    const raw = offerFromSigned(signed, built.psbtBase64);
    log.add("ok", "signed with SIGHASH_SINGLE; inputs and outputs exactly as built");
    const key = crypto.getRandomValues(new Uint8Array(32));
    const ev = offerEvent(key, ctx.listing, raw);
    log.add("busy", "sending the offer to the relays …");
    const ok = await publishRelays(ctx.relays, ev);
    if (!ok.length) throw new Error("no relay took the offer; try again");
    saveOffer(ctx, ev, rate);
    stepWaiting(ctx, ev.id);
  } catch (e) {
    log.add("err", walletError(e));
    app.querySelector(".screen").append(h("div.actions", h("button", { onclick: () => stepReview(ctx, rate) }, "back to review")));
  }
}

const STORE = "reliquary-offers";
function saveOffer(ctx, ev, rate) {
  const all = JSON.parse(localStorage.getItem(STORE) || "{}");
  all[ev.id] = { listing: ctx.listing.id, net: ctx.net, padding: ctx.padding, payment: ctx.payment, rate, at: Date.now() };
  localStorage.setItem(STORE, JSON.stringify(all));
}

async function stepWaiting(ctx, offerId) {
  const log = logView();
  const L = ctx.listing;
  const [txid, vout] = L.outpoint.split(":");
  screen({
    steps: STEPS, at: 5, title: "Offer sent. The seller decides.",
    body: [
      h("dl.kv", h("dt", "offer"), h("dd", offerId), h("dt", "your new lock"), h("dd", ctx.newLock)),
      h("p", "When the seller accepts, their reliq signs the deal and broadcasts it. Your reliq is watching your new lock: it confirms the inscription arrived and marks your vault funded."),
      log.el,
    ],
    actions: [h("button", { onclick: () => stepCancel(ctx) }, "withdraw the offer")],
  });
  const line = log.add("busy", "waiting for the seller …");
  for (;;) {
    try {
      const s = await ctx.chain.outspend(txid, Number(vout));
      if (s.spent) {
        line.remove();
        const t = await ctx.chain.tx(s.txid);
        if (t.vout[0]?.scriptpubkey_address === ctx.newLock) log.add("ok", `the seller accepted: ${s.txid}. Go back to your terminal.`);
        else log.add("err", "the seller's lock was spent by another transaction: the listing is gone. Withdraw your offer.");
        return;
      }
    } catch { /* keep waiting */ }
    await new Promise((r) => setTimeout(r, 15000));
    if (!document.body.contains(line)) return;
  }
}

async function stepCancel(ctx) {
  const log = logView();
  screen({ steps: STEPS, at: 5, title: "Withdraw the offer", body: [
    h("p", "This spends your padding and payment UTXOs back to your wallet. Once it confirms, the offer can never complete."), log.el] });
  try {
    const rate = Math.max(1, Math.ceil((await ctx.chain.fees()).fastestFee || 1));
    const built = buildCancel({ network: ctx.net, inputs: [ctx.padding, ctx.payment], to: ctx.wallet.payment.address, feeRate: rate });
    log.add("busy", "waiting for the wallet …");
    const signed = await WALLETS[ctx.walletId].sign(built.psbtBase64, built.toSign);
    const txid = await ctx.chain.broadcast(finalizeSigned(btc.Transaction.fromPSBT(base64.decode(signed))).hex);
    log.add("ok", `withdrawn: ${txid}`);
  } catch (e) {
    log.add("err", walletError(e));
  }
}

