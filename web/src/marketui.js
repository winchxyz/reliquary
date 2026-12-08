// The market screens: #market (listings) and #buy?… (one offer, one step per screen). docs/MARKETPLACE.md.
//
// The page never holds anything: listings and offers are Nostr events on public relays, the buyer's wallet signs,
// and the seller's reliq checks the offer against the chain before its lock signs.
import { addressType, finalizeSigned } from "./deposit.js";
import { services, Chain, Xverse, toBaseUnits } from "./api.js";
import { Alkanes, sheetIsExactly } from "./alkanes.js";
import { WALLETS, walletError } from "./wallets.js";
import {
  DEFAULT_RELAYS, FEE_ADDRESS, LISTING_KIND, PADDING_MAX, PADDING_MIN, SIGHASH_SINGLE, TOPIC,
  assetLabel, assetWhat, buildCancel, buildOffer, buildPrep, latestListings, marketFee, offerEvent, offerFromSigned,
  publishRelays, queryRelays,
} from "./market.js";
import { app, sat, h, addressBlock, logView, screen, errorBox } from "./ui.js";
import { generateLock, lockAddress, lockJson, encryptLock, decryptLock, newVaultId, vaultFile } from "./pqsblock.js";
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
  return { net, p, relays: relaysFor({ ...p, net }), chain: new Chain(svc), xverse: new Xverse(svc), alkanes: new Alkanes(svc) };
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

const assetFacts = (L) => [h("dt", L.kind === "rune" ? "runes" : L.kind === "alkane" ? "alkane" : "inscription"), h("dd", assetLabel(L))];

const keep = (p) => ["api", "relay"].filter((k) => p[k]).map((k) => `&${k}=${encodeURIComponent(p[k])}`).join("");

// Is the listing still real? Its lock output unspent, and the indexer shows the inscription (or the runes) in it.
async function verifyListing(ctx, L) {
  const [txid, vout] = L.outpoint.split(":");
  const spent = await ctx.chain.outspend(txid, Number(vout));
  if (spent.spent) return { ok: false, why: "sold or moved: the lock's output is spent" };
  const t = await ctx.chain.tx(txid);
  const out = t.vout[Number(vout)];
  if (!out || out.value !== L.value || out.scriptpubkey_address !== L.lock) return { ok: false, why: "the lock's output differs from the listing" };
  if (L.kind === "rune") return verifyRunes(ctx, L, out);
  if (L.kind === "alkane") return verifyAlkane(ctx, L, out);
  const i = await ctx.xverse.inscription(L.asset);
  if (i.unavailable) return { ok: true, out, note: `indexer unavailable (${i.unavailable}); reliq checks again` };
  if (!i.found || i.outpoint !== L.outpoint || i.offset !== L.offset) return { ok: false, why: "the indexer shows the inscription elsewhere" };
  return { ok: true, out };
}

async function verifyAlkane(ctx, L, out) {
  let sheet;
  try {
    const [txid, vout] = L.outpoint.split(":");
    sheet = await ctx.alkanes.at(txid, Number(vout));
  } catch (e) {
    return { ok: false, why: `alkanes indexer unavailable (${e.message})` };
  }
  if (sheet[L.alkane] === undefined) return { ok: false, why: "the alkanes indexer shows no such alkane in the lock" };
  if (!sheetIsExactly(sheet, L.alkane, L.amount)) {
    if (sheet[L.alkane] !== BigInt(L.amount)) return { ok: false, why: "the alkanes indexer shows another amount in the lock" };
    return { ok: true, out, note: "the lock holds other alkanes too; they move with these" };
  }
  return { ok: true, out };
}

async function verifyRunes(ctx, L, out) {
  let utxos;
  let info;
  try {
    [utxos, info] = await Promise.all([ctx.xverse.utxos(L.lock), ctx.xverse.rune(L.rune)]);
  } catch (e) {
    return { ok: true, out, note: `indexer unavailable (${e.message}); reliq checks again` };
  }
  if (!info) return { ok: false, why: `no indexer knows a rune named ${L.rune}` };
  const u = utxos.find((x) => `${x.txid}:${x.vout}` === L.outpoint);
  const r = u?.runes.find((x) => x.key === L.rune);
  if (!r) return { ok: false, why: "the indexer shows no such runes in the lock" };
  if (BigInt(r.amount) !== toBaseUnits(L.amount, info.divisibility)) return { ok: false, why: "the indexer shows another amount in the lock" };
  if (u.runes.length > 1) return { ok: true, out, note: "the lock holds other runes too; they move with these" };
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
      h("p", "Inscriptions, runes and alkanes for sale in PQSB locks. A purchase moves them straight from the seller's lock into a new lock of yours, in one transaction: the seller is paid in the same transaction, or nothing happens."),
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
      ...assetFacts(L),
      h("dt", "price"), h("dd", `${sat(L.price)} + market fee ${sat(L.fee)}`),
      h("dt", "lock"), h("dd", `${short(L.lock)} · level ${L.level} · ${L.status}`),
      h("dt", "state"), h("dd", state)),
    h("div.actions", h("a.btn.primary", { href: `#buy?net=${ctx.net}&listing=${L.id}${keep(ctx.p)}` }, "buy")),
    h("details",
      h("summary", "or buy with reliq in a terminal"),
      h("pre.block", `reliq market buy ${L.id} --network ${ctx.net}${ctx.net === "mainnet" ? " --mainnet-i-understand" : ""}`)));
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
    if (!/^[0-9a-f]{64}$/.test(p.listing || "")) throw new Error("this link has no listing. Pick one on the market page.");
    if (p.lock && addressType(p.lock, ctx.net) !== "p2wsh") throw new Error("the lock in this link is not a P2WSH address");
    if (!FEE_ADDRESS[ctx.net] && !(ctx.net === "regtest" && p.fee)) throw new Error(`the market is not open on ${ctx.net} yet`);
    ctx.feeAddress = FEE_ADDRESS[ctx.net] || p.fee;
  } catch (e) {
    return screen({ title: "This link does not work", body: [errorBox(e.message)], actions: [h("a.btn", { href: "#" }, "back")] });
  }
  ctx.newLock = p.lock || null;           // none: the page makes the buyer's lock (stepMakeLock)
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
    if (!ctx.newLock) return stepMakeLock(ctx, v);
    screen({
      steps: STEPS, at: 0,
      title: "Is this your new lock?",
      body: [
        h("p", "Compare it with the lock address reliq market buy printed, all of it. What you buy moves into it."),
        addressBlock(ctx.newLock),
        preview(ctx, L.asset, true),
        h("dl.kv",
          ...assetFacts(L),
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

// ---------------------------------------------------------------- the buyer's lock, made here
// A level-80 PQSB lock made in this tab (web/src/pqsblock.js, the same lock PQSB makes), encrypted with the buyer's
// passphrase as reliq encrypts it, and handed over as a vault file. The page keeps nothing but an encrypted copy in
// this browser. Spending the lock later needs reliq and PQSB's solver: reliq import <the file>.
const VAULTS = "reliquary-vaults";
const MIN_PASSPHRASE = 8;

function download(name, text) {
  const a = h("a", { href: URL.createObjectURL(new Blob([text], { type: "application/json" })), download: name });
  document.body.append(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

function listingFacts(L) {
  return h("dl.kv",
    ...assetFacts(L),
    h("dt", "price"), h("dd", `${sat(L.price)} to the seller`),
    h("dt", "market fee"), h("dd", sat(marketFee(L.price))),
    h("dt", "seller's lock"), h("dd", `${short(L.lock)} (level ${L.level})`));
}

function stepMakeLock(ctx, v, error) {
  const L = ctx.listing;
  const p1 = h("input", { type: "password", autocomplete: "new-password", placeholder: "passphrase, 8 characters or more" });
  const p2 = h("input", { type: "password", autocomplete: "new-password", placeholder: "the same again" });
  screen({
    steps: STEPS, at: 0, title: "A new post-quantum lock for it",
    body: [
      preview(ctx, L.asset, true),
      listingFacts(L),
      v?.note ? h("p.t", v.note) : null,
      h("p", "What you buy moves into a PQSB lock of your own, made here in this tab. The lock file is encrypted with your passphrase and saved as a file. Keep the file and the passphrase: without either, it can never move again. Nobody can reset it."),
      error ? errorBox(error) : null,
      h("div.fields", p1, p2),
    ],
    actions: [
      h("button.primary", { onclick: () => makeLock(ctx, p1.value, p2.value) }, "make my lock"),
      h("a.btn", { href: "#market" }, "back"),
    ],
  });
  p1.focus();
}

async function makeLock(ctx, pass1, pass2) {
  if (pass1.length < MIN_PASSPHRASE) return stepMakeLock(ctx, null, `the passphrase needs at least ${MIN_PASSPHRASE} characters`);
  if (pass1 !== pass2) return stepMakeLock(ctx, null, "the two passphrases differ");
  const log = logView();
  screen({ steps: STEPS, at: 0, title: "Making your lock", body: [log.el] });
  const busy = log.add("busy", "making a level-80 lock and encrypting it (a few seconds) …");
  try {
    const L = ctx.listing;
    const lock = generateLock(80);
    const vaultId = newVaultId();
    const address = lockAddress(lock, ctx.net);
    const plain = lockJson(lock, ctx.net);
    const lockEnc = await encryptLock(plain, pass1, vaultId, ctx.net);
    if (await decryptLock(lockEnc, pass1, vaultId, ctx.net) !== plain) throw new Error("the encrypted lock does not read back");
    const asset = L.kind === "rune" ? { kind: "rune", rune: L.rune, amount: L.amount }
      : L.kind === "alkane" ? { kind: "alkane", id: L.alkane, amount: L.amount } : { kind: "inscription", id: L.asset };
    const meta = { asset, reserve: 0, level: 80, deposit: "deal",
      buy: { listing: L.id, price: L.price, lock: L.lock, outpoint: L.outpoint } };
    const file = vaultFile({ vaultId, network: ctx.net, address, level: 80, meta, lockEnc });
    const all = JSON.parse(localStorage.getItem(VAULTS) || "{}");
    all[vaultId] = { file, address, at: Date.now() };
    localStorage.setItem(VAULTS, JSON.stringify(all));
    busy.remove();
    ctx.vault = { id: vaultId, file, name: `reliquary-vault-${vaultId}.json` };
    ctx.newLock = address;
    stepSaveLock(ctx);
  } catch (e) {
    busy.remove();
    log.add("err", e.message);
  }
}

function stepSaveLock(ctx) {
  const ok = h("input", { type: "checkbox", id: "saved" });
  const go = h("button.primary", { disabled: true, onclick: () => stepWallet(ctx) }, "continue");
  ok.addEventListener("change", () => { go.disabled = !ok.checked; });
  screen({
    steps: STEPS, at: 0, title: "Save your lock file",
    body: [
      h("p", "Your new lock. What you buy moves here:"),
      addressBlock(ctx.newLock),
      h("p", "Download the file and keep a copy somewhere off this computer (a USB stick, your cloud). It is encrypted with your passphrase; this browser keeps an encrypted copy too, but do not count on it."),
      h("div.actions", h("button", { onclick: () => download(ctx.vault.name, ctx.vault.file) }, `download ${ctx.vault.name}`)),
      h("label.check", ok, " I saved the file, and I know my passphrase"),
    ],
    actions: [go],
  });
}

function stepWallet(ctx, error) {
  const choices = Object.entries(WALLETS).map(([id, w]) =>
    w.installed()
      ? h("button", { onclick: () => connect(ctx, id) }, w.name, h("small", "installed"))
      : h("a.btn", { href: w.url, target: "_blank", rel: "noopener" }, w.name, h("small", "not found: install it")));
  screen({
    steps: STEPS, at: 1, title: "Connect the wallet that pays",
    body: [h("p", "It pays the price, the market fee and the miner fee, and adds a small padding UTXO as the deal's first input."),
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

async function noAlkanes(ctx, u, log) {
  try {
    return !Object.keys(await ctx.alkanes.at(u.txid, u.vout)).length;
  } catch (e) {
    if (ctx.listing.kind === "alkane") throw new Error(`the alkanes indexer did not answer (${e.message}); try again`);
    if (!ctx.alkanesWarned) log.add("warn", `alkanes indexer unavailable (${e.message}); your UTXOs were not checked for alkanes`);
    ctx.alkanesWarned = true;
    return true;
  }
}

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
    // a deal has no runestone: alkanes in any input land in your new lock. Keep them out of the deal.
    const pads = usable.filter((u) => u.value >= PADDING_MIN && u.value <= PADDING_MAX).sort((a, b) => a.value - b.value);
    if (!pads.length) return stepPrep(ctx, usable, log);
    // a deal has no runestone: alkanes in any input would land in your new lock. Keep them out of the deal.
    const L = ctx.listing;
    const free = (u) => noAlkanes(ctx, u, log);
    ctx.padding = null;
    for (const u of pads) if (await free(u)) { ctx.padding = u; break; }
    if (!ctx.padding) throw new Error("every small UTXO of yours holds alkanes; split off a clean one first");
    const need = L.price + marketFee(L.price) + 3000;
    const payc = usable.filter((u) => u !== ctx.padding && u.value >= need).sort((a, b) => a.value - b.value);
    if (!payc.length) throw new Error(`no single confirmed UTXO of at least about ${sat(need)} without inscriptions or runes. A deal takes one payment input: consolidate in your wallet first.`);
    ctx.payment = null;
    for (const u of payc) if (await free(u)) { ctx.payment = u; break; }
    if (!ctx.payment) throw new Error(`every UTXO of yours of at least ${sat(need)} holds alkanes; the deal would move them into your lock`);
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
  log.add("warn", "a deal needs a small padding UTXO as its first input; your wallet has none");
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
    row("in 1", [L.outpoint.slice(0, 16) + "…", h("span.t", `the seller's lock, with ${assetWhat(L)}`)], sat(L.value)),
    row("in 2", [`${short(ctx.payment.txid)}:${ctx.payment.vout}`, h("span.t", "payment, yours")], sat(ctx.payment.value)),
    row("out 0", [ctx.newLock, h("span.t", L.kind !== "inscription" ? `your new lock; ${assetWhat(L)} land here` : `your new lock; the inscription at offset ${built.landsAt}`)], sat(built.receive), "lock"),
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
      h("p", { style: "color:var(--dim)" }, "Your wallet signs your two inputs with SIGHASH_SINGLE: each signature covers every input, its own output, and nothing the seller could use to pay themselves more or send what you buy elsewhere. The seller's reliq signs last; until then you can withdraw the offer."),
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
      h("p", ctx.vault
        ? "When the seller accepts, their reliq signs the deal and broadcasts it. Keep this tab open to see it, or come back to the market later: it lands in your lock either way."
        : "When the seller accepts, their reliq signs the deal and broadcasts it. Your reliq is watching your new lock: it confirms the purchase arrived and marks your vault funded."),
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
        if (t.vout[0]?.scriptpubkey_address === ctx.newLock) {
          log.add("ok", `the seller accepted: ${s.txid}`);
          app.querySelector(".screen .actions")?.remove();             // nothing to withdraw any more
          if (ctx.vault) {
            app.querySelector(".screen").append(
              h("p", "It is in your post-quantum lock once this confirms. To move it later, install reliq and take the vault in:"),
              h("pre.block", `reliq import ${ctx.vault.name}${ctx.net === "mainnet" ? " --mainnet-i-understand" : ""}\nreliq market buy --resume ${ctx.vault.id}${ctx.net === "mainnet" ? " --mainnet-i-understand" : ""}`),
              h("div.actions", h("button", { onclick: () => download(ctx.vault.name, ctx.vault.file) }, "download the lock file again")));
          } else log.add("ok", "Go back to your terminal.");
        }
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

