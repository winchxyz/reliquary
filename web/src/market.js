// The market on the page: listings and offers on Nostr, and the buyer's half of a deal (docs/MARKETPLACE.md).
//
// A deal is one transaction:
//   in  0  the buyer's padding UTXO     signed SIGHASH_SINGLE -> out 0
//   in  1  the seller's lock            signed last, by the seller's reliq (the PQSB fork's sign-deal)
//   in  2  the buyer's payment UTXO     signed SIGHASH_SINGLE -> out 2
//   out 0  the buyer's new lock: padding + the lock's whole value (the inscription lands at padding + its offset;
//          runes land here too, since the deal has no runestone and every rune goes to the first output)
//   out 1  the seller: the price
//   out 2  the buyer's change
//   out 3  the market fee
//   out 4  OP_RETURN, 8 bytes: the nonce the lock's search varies
//
// SIGHASH_SINGLE (without ANYONECANPAY) covers every input, the paired output and the locktime, so the seller can
// change nothing but output 4, which is how the lock's one-time signature gets found. Pure functions here; the
// relays and the wallet are reached from app.js.
import * as btc from "@scure/btc-signer";
import { base64, hex } from "@scure/base";
import { schnorr } from "@noble/curves/secp256k1";
import { sha256 } from "@noble/hashes/sha256";
import { NETWORKS, addressType, estimateVsize, outScript } from "./deposit.js";

export const LISTING_KIND = 30402;
export const OFFER_KIND = 8580;
export const TOPIC = "reliquary";
export const SIGHASH_SINGLE = 3;
export const LOCK_INPUT_VB = 41 + 1000;   // the lock's input: 41 vB outside the witness, the witness at most 1,000
export const PADDING_MIN = 546;
export const PADDING_MAX = 10_000;

// The market fee. Same numbers in reliq/market.py (tests/test_units.py checks they match).
export const FEE_BPS = 100;               // 1% of the price
export const FEE_MIN = 1_000;             // sats
export const FEE_ADDRESS = { mainnet: "bc1pv36szn00n502s0nn5d0zjfntgs367ph7pw2s6575yvlhsf273qlsnh7dan", signet: null, testnet: null, regtest: null };
export const marketFee = (price) => Math.max(FEE_MIN, Math.floor((price * FEE_BPS) / 10_000));

export const DEFAULT_RELAYS = ["wss://relay.damus.io", "wss://nos.lol", "wss://relay.primal.net", "wss://relay.nostr.band"];

// ---------------------------------------------------------------- Nostr events (NIP-01)
const enc = new TextEncoder();

export function eventId(ev) {
  return hex.encode(sha256(enc.encode(JSON.stringify([0, ev.pubkey, ev.created_at, ev.kind, ev.tags, ev.content]))));
}

export function validEvent(ev) {
  try {
    if (typeof ev?.content !== "string" || !Array.isArray(ev.tags) || !Number.isInteger(ev.kind)) return false;
    if (eventId(ev) !== ev.id) return false;
    return schnorr.verify(hex.decode(ev.sig), hex.decode(ev.id), hex.decode(ev.pubkey));
  } catch {
    return false;
  }
}

export function signEvent(seckey, kind, tags, content, createdAt) {
  const ev = { pubkey: hex.encode(schnorr.getPublicKey(seckey)), created_at: createdAt ?? Math.floor(Date.now() / 1000),
    kind, tags, content };
  ev.id = eventId(ev);
  ev.sig = hex.encode(schnorr.sign(hex.decode(ev.id), seckey));
  return ev;
}

export const tag = (ev, name) => ev.tags.find((t) => t[0] === name && t.length > 1)?.[1];

// What a listing sells, in words: "the inscription", or "100 SOMERUNE".
export const assetWhat = (l) => (l.kind === "rune" ? `${l.amount} ${l.rune}`
  : l.kind === "alkane" ? `${l.amount} of alkane ${l.alkane}` : "the inscription");
export const assetLabel = (l) => (l.kind === "rune" ? `${l.amount} ${l.rune}`
  : l.kind === "alkane" ? `${l.amount} of ${l.alkane}` : l.asset);

// A listing, read and checked for shape. Anything odd: null (the page shows only listings it can read).
export function parseListing(ev) {
  if (!validEvent(ev) || ev.kind !== LISTING_KIND || tag(ev, "t") !== TOPIC) return null;
  const n = (k) => Number(tag(ev, k));
  const l = {
    id: ev.id, pubkey: ev.pubkey, createdAt: ev.created_at, network: tag(ev, "network"), status: tag(ev, "status"),
    lock: tag(ev, "d"), asset: tag(ev, "asset"), outpoint: tag(ev, "outpoint"), value: n("value"), offset: n("offset"),
    level: n("level"), price: n("price"), payout: tag(ev, "payout"), fee: n("fee"),
    kind: tag(ev, "kind") || "inscription", rune: tag(ev, "rune"), amount: tag(ev, "amount"), alkane: tag(ev, "alkane"),
  };
  l.coordinate = `${LISTING_KIND}:${l.pubkey}:${l.lock}`;
  if (!/^[0-9a-f]{64}:\d+$/.test(l.outpoint || "")) return null;
  if (l.kind === "inscription") {
    if (!/^[0-9a-f]{64}i\d+$/.test(l.asset || "")) return null;
  } else if (l.kind === "rune") {
    if (!/^[A-Z]{1,28}$/.test(l.rune || "") || !/^\d+(\.\d+)?$/.test(l.amount || "")) return null;
    if (l.asset !== `${l.amount}:${l.rune}` || l.offset !== 0) return null;
  } else if (l.kind === "alkane") {
    if (!/^\d+:\d+$/.test(l.alkane || "") || !/^[1-9]\d*$/.test(l.amount || "")) return null;
    if (l.asset !== `${l.amount}@${l.alkane}` || l.offset !== 0) return null;
  } else return null;
  if (![l.value, l.offset, l.price].every(Number.isSafeInteger) || l.price < 1000 || l.offset >= l.value) return null;
  if (l.fee !== marketFee(l.price)) return null;
  try {
    if (addressType(l.lock, l.network) !== "p2wsh") return null;
    addressType(l.payout, l.network);
  } catch {
    return null;
  }
  return l;
}

// The newest event per coordinate (a relay may hold older versions of a replaceable listing).
export function latestListings(events) {
  const by = new Map();
  for (const ev of events) {
    const l = parseListing(ev);
    if (!l) continue;
    const old = by.get(l.coordinate);
    if (!old || old.createdAt < l.createdAt || (old.createdAt === l.createdAt && old.id > l.id)) by.set(l.coordinate, l);
  }
  return [...by.values()];
}

// ---------------------------------------------------------------- the offer
//
// o = { network, listing, lockOut: { script (hex), value }, newLock, padding: utxo, payment: utxo, changeAddress,
//       feeAddress, feeRate }
// utxo = { txid, vout, value, address, publicKey? }  (the same shape deposit.js takes)
export function buildOffer(o) {
  const net = NETWORKS[o.network];
  const L = o.listing;
  const rate = Number(o.feeRate);
  if (!net) throw new Error(`unknown network ${o.network}`);
  if (!(rate >= 1)) throw new Error("fee rate must be at least 1 sat/vB");
  if (!o.feeAddress) throw new Error(`the market has no fee address on ${o.network} yet`);
  if (addressType(o.newLock, o.network) !== "p2wsh") throw new Error("your new lock must be a P2WSH address (the one reliq printed)");
  if (o.newLock === L.lock) throw new Error("the new lock is the seller's lock");
  if (Number(o.lockOut.value) !== L.value) throw new Error("the listed lock's output holds another value than the listing says");
  const pad = o.padding;
  const pay = o.payment;
  if (pad.value < PADDING_MIN || pad.value > PADDING_MAX) throw new Error(`the padding UTXO must hold ${PADDING_MIN} to ${PADDING_MAX} sat`);
  if (`${pad.txid}:${pad.vout}` === `${pay.txid}:${pay.vout}`) throw new Error("padding and payment must be two UTXOs");
  const fee = marketFee(L.price);
  const receive = pad.value + L.value;
  const types = [pad, pay].map((u) => utxoType(u, o.network));
  const outs = [{ type: "p2wsh" }, { type: addressType(L.payout, o.network) }, { type: addressType(o.changeAddress, o.network) },
    { type: addressType(o.feeAddress, o.network) }, { opReturn: new Uint8Array(10) }];
  const vsize = estimateVsize(types, outs) + LOCK_INPUT_VB;
  const minerFee = Math.ceil(vsize * rate);
  // what comes in: padding + lock + payment; what goes out: receive + price + change + fee + miner fee
  const change = pay.value - L.price - fee - minerFee;
  if (change < 546) throw new Error(`the payment UTXO is too small: it needs at least ${(L.price + fee + minerFee + 546).toLocaleString("en-US")} sat`);

  const tx = new btc.Transaction({ allowUnknownOutputs: true, version: 2, lockTime: 0 });
  tx.addInput({ ...inputFor(pad, o.network), sequence: 0xfffffffd, sighashType: SIGHASH_SINGLE });
  const [ltxid, lvout] = L.outpoint.split(":");
  tx.addInput({ txid: ltxid, index: Number(lvout), sequence: 0xfffffffd,
    witnessUtxo: { script: hex.decode(o.lockOut.script), amount: BigInt(L.value) } });
  tx.addInput({ ...inputFor(pay, o.network), sequence: 0xfffffffd, sighashType: SIGHASH_SINGLE });
  tx.addOutputAddress(o.newLock, BigInt(receive), net);
  tx.addOutputAddress(L.payout, BigInt(L.price), net);
  tx.addOutputAddress(o.changeAddress, BigInt(change), net);
  tx.addOutputAddress(o.feeAddress, BigInt(fee), net);
  tx.addOutput({ script: Uint8Array.from([0x6a, 0x08, 0, 0, 0, 0, 0, 0, 0, 0]), amount: 0n });
  const psbt = tx.toPSBT();
  return {
    psbtBase64: base64.encode(psbt), psbtHex: hex.encode(psbt), minerFee, vsize, fee, change, receive,
    landsAt: pad.value + L.offset,
    toSign: [{ index: 0, address: pad.address }, { index: 2, address: pay.address }],
  };
}

function utxoType(u, network) {
  const t = addressType(u.address, network);
  return t === "p2sh" ? "p2sh-p2wpkh" : t;
}

function inputFor(u, network) {
  const t = addressType(u.address, network);
  if (!["p2tr", "p2wpkh", "p2sh"].includes(t)) throw new Error("the market takes taproot, native segwit or nested segwit inputs only");
  const input = { txid: u.txid, index: u.vout, witnessUtxo: { script: outScript(u.address, network), amount: BigInt(u.value) } };
  if (t === "p2tr" && u.publicKey) {
    const pk = hex.decode(u.publicKey);
    input.tapInternalKey = pk.length === 33 ? pk.slice(1) : pk;
  }
  if (t === "p2sh") {
    if (!u.publicKey) throw new Error("a P2SH input needs its public key");
    input.redeemScript = btc.p2wpkh(hex.decode(u.publicKey), NETWORKS[network]).script;
  }
  return input;
}

// The wallet's PSBT back: same inputs and outputs as built, inputs 0 and 2 signed SIGHASH_SINGLE, input 1 not.
// Returns the offer as a raw transaction (hex), input 1's witness empty, for the seller's reliq.
export function offerFromSigned(signedB64OrHex, builtB64) {
  const decode = (s) => (/^[0-9a-f]+$/i.test(s) ? hex.decode(s) : base64.decode(s));
  const tx = btc.Transaction.fromPSBT(decode(signedB64OrHex), { allowUnknownOutputs: true });
  const ours = btc.Transaction.fromPSBT(decode(builtB64), { allowUnknownOutputs: true });
  const sig = (t) => [
    Array.from({ length: t.inputsLength }, (_, i) => { const x = t.getInput(i); return `${hex.encode(x.txid)}:${x.index}:${x.sequence}`; }).join(","),
    Array.from({ length: t.outputsLength }, (_, i) => { const x = t.getOutput(i); return `${hex.encode(x.script)}/${x.amount}`; }).join(","),
    t.lockTime, t.version,
  ].join("|");
  if (sig(tx) !== sig(ours)) throw new Error("the wallet changed the transaction; not making the offer");
  for (const i of [0, 2]) {
    const x = tx.getInput(i);
    if (!x.finalScriptWitness) {
      if (x.tapKeySig && x.tapKeySig.length !== 65) throw new Error(`the wallet signed input ${i} with SIGHASH_DEFAULT, not SINGLE: this wallet cannot make offers`);
      tx.finalizeIdx(i);
    }
  }
  const raw = serialize(tx);
  checkSighashes(raw);
  return raw;
}

// version | 0001 | inputs | outputs | witnesses (input 1 empty) | locktime
export function serialize(tx) {
  const parts = [];
  const u32 = (n) => { const b = new Uint8Array(4); new DataView(b.buffer).setUint32(0, n, true); return b; };
  const u64 = (n) => { const b = new Uint8Array(8); new DataView(b.buffer).setBigUint64(0, BigInt(n), true); return b; };
  const vi = (n) => (n < 0xfd ? Uint8Array.of(n) : Uint8Array.of(0xfd, n & 0xff, n >> 8));
  const bytes = (b) => [vi(b.length), b];
  parts.push(u32(tx.version), Uint8Array.of(0, 1), vi(tx.inputsLength));
  for (let i = 0; i < tx.inputsLength; i++) {
    const x = tx.getInput(i);
    parts.push(Uint8Array.from(x.txid).reverse(), u32(x.index), ...bytes(x.finalScriptSig || new Uint8Array(0)), u32(x.sequence));
  }
  parts.push(vi(tx.outputsLength));
  for (let i = 0; i < tx.outputsLength; i++) {
    const o = tx.getOutput(i);
    parts.push(u64(o.amount), ...bytes(o.script));
  }
  for (let i = 0; i < tx.inputsLength; i++) {
    const w = tx.getInput(i).finalScriptWitness || [];
    parts.push(vi(w.length), ...w.flatMap((x) => bytes(x)));
  }
  parts.push(u32(tx.lockTime));
  const len = parts.reduce((s, p) => s + p.length, 0);
  const out = new Uint8Array(len);
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.length; }
  return hex.encode(out);
}

// Read the witnesses of inputs 0 and 2 back from the raw offer: their sighash byte must be SINGLE (3).
export function checkSighashes(rawHex) {
  const t = btc.Transaction.fromRaw(hex.decode(rawHex), { allowUnknownOutputs: true, allowUnknownInputs: true, disableScriptCheck: true });
  for (const i of [0, 2]) {
    const w = t.getInput(i).finalScriptWitness;
    if (!w?.length) throw new Error(`input ${i} is not signed`);
    const sig = w[0];
    const type = w.length === 1 ? (sig.length === 65 ? sig[64] : 0) : sig[sig.length - 1];
    if (type !== SIGHASH_SINGLE) {
      throw new Error(`the wallet signed input ${i} with sighash type ${type}, not SINGLE (3). The seller could not complete this deal; this wallet cannot make offers.`);
    }
  }
  if (t.getInput(1).finalScriptWitness?.length) throw new Error("input 1 (the seller's lock) is already signed");
}

export function offerEvent(seckey, listing, rawHex) {
  return signEvent(seckey, OFFER_KIND, [["a", listing.coordinate], ["network", listing.network], ["t", TOPIC]],
    JSON.stringify({ tx: rawHex }));
}

// ---------------------------------------------------------------- relays (browser WebSocket)
export function queryRelays(urls, filters, { timeout = 6000, WS = globalThis.WebSocket } = {}) {
  return Promise.all(urls.map((url) => new Promise((resolve) => {
    const got = [];
    let ws;
    const done = () => { try { ws?.close(); } catch { /* closed */ } resolve(got); };
    const t = setTimeout(done, timeout);
    try {
      ws = new WS(url);
    } catch {
      clearTimeout(t);
      return resolve(got);
    }
    const sid = Math.random().toString(16).slice(2, 10);
    ws.onopen = () => ws.send(JSON.stringify(["REQ", sid, ...filters]));
    ws.onerror = () => { clearTimeout(t); done(); };
    ws.onmessage = (m) => {
      let d;
      try { d = JSON.parse(m.data); } catch { return; }
      if (d[0] === "EVENT" && d[1] === sid && validEvent(d[2])) got.push(d[2]);
      if (d[0] === "EOSE" && d[1] === sid) { clearTimeout(t); done(); }
    };
  }))).then((lists) => {
    const seen = new Map();
    for (const ev of lists.flat()) seen.set(ev.id, ev);
    return [...seen.values()];
  });
}

export function publishRelays(urls, ev, { timeout = 8000, WS = globalThis.WebSocket } = {}) {
  return Promise.all(urls.map((url) => new Promise((resolve) => {
    let ws;
    const t = setTimeout(() => { try { ws?.close(); } catch { /* closed */ } resolve(null); }, timeout);
    try {
      ws = new WS(url);
    } catch {
      clearTimeout(t);
      return resolve(null);
    }
    ws.onopen = () => ws.send(JSON.stringify(["EVENT", ev]));
    ws.onerror = () => { clearTimeout(t); resolve(null); };
    ws.onmessage = (m) => {
      let d;
      try { d = JSON.parse(m.data); } catch { return; }
      if (d[0] === "OK" && d[1] === ev.id) { clearTimeout(t); try { ws.close(); } catch { /* closed */ } resolve(d[2] ? url : null); }
    };
  }))).then((r) => r.filter(Boolean));
}

// ---------------------------------------------------------------- padding
// A deal needs a small clean UTXO first (input 0). Without one, this splits one off: clean payment UTXOs in, 600 sat
// and the change out, both to the payment address. It must confirm before the offer (the seller checks).
export const PADDING_VALUE = 600;

export function buildPrep({ network, payment, paymentAddress, feeRate }) {
  const rate = Number(feeRate);
  if (!(rate >= 1)) throw new Error("fee rate must be at least 1 sat/vB");
  const net = NETWORKS[network];
  const t = addressType(paymentAddress, network);
  const pay = [];
  let have = 0;
  let fee = 0;
  for (const u of payment) {
    pay.push(u);
    have += Number(u.value);
    fee = Math.ceil(estimateVsize(pay.map((x) => utxoType(x, network)), [{ type: t }, { type: t }]) * rate);
    if (have - PADDING_VALUE - fee >= 546) break;
  }
  const change = have - PADDING_VALUE - fee;
  if (change < 546) throw new Error("not enough bitcoin to split off a padding UTXO");
  const tx = new btc.Transaction();
  for (const u of pay) tx.addInput(inputFor(u, network));
  tx.addOutputAddress(paymentAddress, BigInt(PADDING_VALUE), net);
  tx.addOutputAddress(paymentAddress, BigInt(change), net);
  const psbt = tx.toPSBT();
  return { psbtBase64: base64.encode(psbt), fee, change, toSign: pay.map((u, index) => ({ index, address: u.address })) };
}

// Withdraw an offer: spend its two inputs back to the payment address (SIGHASH_ALL). Once this confirms, the
// offer can never complete; the seller's reliq sees the inputs spent and refuses it.
export function buildCancel({ network, inputs, to, feeRate }) {
  const rate = Number(feeRate);
  if (!(rate >= 1)) throw new Error("fee rate must be at least 1 sat/vB");
  const t = addressType(to, network);
  const fee = Math.ceil(estimateVsize(inputs.map((u) => utxoType(u, network)), [{ type: t }]) * rate);
  const value = inputs.reduce((s, u) => s + Number(u.value), 0) - fee;
  if (value < 546) throw new Error("the inputs do not cover the fee");
  const tx = new btc.Transaction();
  for (const u of inputs) tx.addInput(inputFor(u, network));
  tx.addOutputAddress(to, BigInt(value), NETWORKS[network]);
  return { psbtBase64: base64.encode(tx.toPSBT()), fee, value, toSign: inputs.map((u, index) => ({ index, address: u.address })) };
}
