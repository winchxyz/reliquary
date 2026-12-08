// Find what the deposit spends: the asset's UTXO(s) and clean payment UTXOs, from the public indexers and the chain.
// Returns the builder's options (without the fee rate) and the findings to show; throws Refusal when it should stop.
import { runeKey, toBaseUnits, fromBaseUnits } from "./api.js";
import { parseAlkane, sheetIsExactly } from "./alkanes.js";

export class Refusal extends Error {}

const INSCRIPTION_RE = /^[0-9a-f]{64}i\d+$/;
const RUNE_RE = /^(\d+(?:\.\d+)?):([A-Za-z•.]+)$/;
const BTC_RE = /^(\d+)sat$/;

export function parseAsset(text) {
  const t = String(text || "").trim();
  if (INSCRIPTION_RE.test(t)) return { kind: "inscription", id: t };
  const m = RUNE_RE.exec(t);
  if (m) return { kind: "rune", amount: m[1], rune: runeKey(m[2]) };
  const b = BTC_RE.exec(t);
  if (b && Number(b[1]) > 0) return { kind: "btc", sats: Number(b[1]) };
  const k = parseAlkane(t);
  if (k) return k;
  throw new Refusal(`the link's asset is not an inscription id, AMOUNT:RUNE, AMOUNT@BLOCK:TX (alkane) or an amount of bitcoin (${t})`);
}

// One line per check, for the screen: [state, text] with state "ok" | "warn" | "info".
class Findings {
  constructor(log) {
    this.lines = [];
    this.log = log || (() => {});
  }
  add(state, text) {
    this.lines.push([state, text]);
    this.log(state, text);
  }
}

export async function locate({ network, link, wallet, chain, xverse, unisat, alkanes, log }) {
  const f = new Findings(log);
  const asset = parseAsset(link.asset);
  const lock = link.lock;

  // 1. the lock is untouched: a lock takes exactly one deposit
  const used = await chain.txCount(lock);
  if (used) {
    throw new Refusal(`the lock address already has ${used} transaction(s). A lock takes one deposit; ` +
      `nothing will be sent. Check it with reliq list --check.`);
  }
  f.add("ok", "lock address unused");

  // 2. what the wallet holds, by address, as the indexer and the chain see it
  const addrs = [...new Set([wallet.ordinals.address, wallet.payment.address])];
  const keyOf = { [wallet.ordinals.address]: wallet.ordinals.publicKey, [wallet.payment.address]: wallet.payment.publicKey };
  const held = {};
  const unspent = new Set();
  for (const a of addrs) {
    held[a] = await xverse.utxos(a);
    for (const u of await chain.utxos(a)) unspent.add(`${u.txid}:${u.vout}`);
  }
  const live = (a, u) => unspent.has(`${u.txid}:${u.vout}`);
  const asUtxo = (a, u) => ({ txid: u.txid, vout: u.vout, value: u.value, address: a, publicKey: keyOf[a] });

  const opts = {
    network, lock, reserve: Number(link.reserve), kind: asset.kind,
    paymentAddress: wallet.payment.address, ordinalsAddress: wallet.ordinals.address,
  };
  const assetOutpoints = new Set();
  let summary;

  if (asset.kind === "btc") {
    if (opts.reserve !== asset.sats) throw new Refusal("the link's reserve differs from its amount of bitcoin");
    opts.asset = {};
    summary = { label: `${asset.sats.toLocaleString("en-US")} sat of plain bitcoin` };
    f.add("ok", "plain bitcoin: the lock output holds the amount itself, and its fees come out of it");
  } else if (asset.kind === "alkane") {
    // one whole UTXO that holds exactly this alkane and amount, and no inscription or rune
    const [ih, ch] = await Promise.all([alkanes.height(), chain.height()]);
    // a block or two behind is fine: the UTXO it finds is checked unspent and confirmed against the chain below
    if (ih < ch - 2) throw new Refusal(`the alkanes indexer is at block ${ih}, the chain at ${ch}; try again in a few minutes`);
    const a = wallet.ordinals.address;
    const mine = await alkanes.utxosOf(a, asset.id);
    const fit = mine.filter((o) => sheetIsExactly(o.sheet, asset.id, asset.amount));
    let pick = null;
    for (const o of fit) {
      const u = held[a].find((x) => x.txid === o.txid && x.vout === o.vout);
      if (!u || !live(a, u) || !u.confirmed || u.inscriptions.length || u.runes.length) continue;
      const again = await alkanes.at(o.txid, o.vout);           // the output itself, not just the address list
      if (!sheetIsExactly(again, asset.id, asset.amount)) continue;
      pick = u;
      break;
    }
    if (!pick) {
      const some = mine
        .map((o) => `${o.sheet[asset.id]} in ${o.txid.slice(0, 12)}…:${o.vout}`);
      throw new Refusal(`the wallet's ordinals address has no confirmed UTXO holding exactly ${asset.amount} of alkane ` +
        `${asset.id} and nothing else` + (some.length ? ` (it holds ${some.join(", ")}). Split it to that amount in your alkanes wallet first.` : "."));
    }
    opts.asset = { utxo: asUtxo(a, pick) };
    assetOutpoints.add(`${pick.txid}:${pick.vout}`);
    summary = { label: `${asset.amount} of alkane ${asset.id}`, utxo: `${pick.txid}:${pick.vout}`, value: pick.value };
    f.add("ok", `alkanes indexer: ${asset.amount} of ${asset.id} in ${pick.txid.slice(0, 12)}…:${pick.vout}, nothing else`);
  } else if (asset.kind === "inscription") {
    const votes = { xverse: await xverse.inscription(asset.id), unisat: await unisat.inscription(asset.id) };
    const found = Object.entries(votes).filter(([, v]) => v.found);
    for (const [name, v] of Object.entries(votes)) {
      if (v.unavailable) f.add("warn", `${name}: unavailable (${v.unavailable})`);
      else if (!v.found) f.add("warn", `${name}: does not know this inscription`);
    }
    if (!found.length) throw new Refusal("no indexer shows this inscription yet. A new one can take a few minutes; try again.");
    const [, first] = found[0];
    for (const [name, v] of found) {
      if (v.outpoint !== first.outpoint || (v.offset !== null && v.offset !== first.offset)) {
        throw new Refusal(`the indexers disagree about where the inscription is (${found.map(([n, x]) => `${n}: ${x.outpoint}`).join(", ")}). ` +
          "Wait for them to catch up.");
      }
      f.add("ok", `${name}: inscription at ${v.outpoint}, offset ${v.offset ?? first.offset}`);
    }
    const [txid, vout] = first.outpoint.split(":");
    const a = addrs.find((x) => x === first.address);
    if (!a) throw new Refusal(`the inscription is at ${first.address}, which is not an address of the connected wallet`);
    const u = held[a].find((x) => x.txid === txid && x.vout === Number(vout));
    if (!u || !live(a, u)) throw new Refusal("the inscription's UTXO is not unspent in the wallet as the chain sees it");
    if (!u.confirmed) throw new Refusal("the inscription's UTXO is not confirmed yet; wait for a block and try again");
    const others = new Set([...u.inscriptions.map((i) => i.id), ...(votes.unisat.others || [])]);
    others.delete(asset.id);
    let runesIn = u.runes.length > 0;
    const us = await unisat.runesAt(txid, Number(vout));
    if (us.runes?.length) runesIn = true;
    opts.asset = { utxo: asUtxo(a, u), offset: first.offset, othersInUtxo: others.size > 0, runesInUtxo: runesIn };
    assetOutpoints.add(first.outpoint);
    summary = { label: asset.id, utxo: first.outpoint, value: u.value, offset: first.offset };
  } else {
    const info = await xverse.rune(asset.rune);
    if (!info) throw new Refusal(`no indexer knows a rune named ${asset.rune}`);
    const want = toBaseUnits(asset.amount, info.divisibility);
    const a = wallet.ordinals.address;
    const holding = held[a]
      .map((u) => ({ u, r: u.runes.find((r) => r.key === asset.rune) }))
      .filter(({ u, r }) => r && u.confirmed && live(a, u))
      .sort((x, y) => (x.u.inscriptions.length - y.u.inscriptions.length) || (x.u.runes.length - y.u.runes.length) ||
        (BigInt(y.r.amount) > BigInt(x.r.amount) ? 1 : -1));
    const utxos = [];
    let have = 0n;
    for (const { u, r } of holding) {
      if (u.inscriptions.length) continue;
      const us = await unisat.runesAt(u.txid, u.vout);
      if (us.runes) {
        const theirs = us.runes.find((x) => x.key === asset.rune);
        if (!theirs || BigInt(theirs.amount) !== BigInt(r.amount)) {
          throw new Refusal(`the indexers disagree about ${u.txid}:${u.vout}; wait for them to catch up`);
        }
      }
      utxos.push({ ...asUtxo(a, u), runeAmount: r.amount, otherRunes: u.runes.length > 1 });
      assetOutpoints.add(`${u.txid}:${u.vout}`);
      f.add("ok", `${fromBaseUnits(r.amount, info.divisibility)} ${info.spaced} in ${u.txid.slice(0, 12)}…:${u.vout}` +
        (us.runes ? " (xverse and unisat agree)" : ` (xverse; unisat ${us.unavailable})`));
      have += BigInt(r.amount);
      if (have >= want) break;
    }
    if (have < want) {
      throw new Refusal(`the wallet's ordinals address holds ${fromBaseUnits(have, info.divisibility)} ${info.spaced} ` +
        `in confirmed UTXOs without inscriptions; the lock needs ${asset.amount}`);
    }
    opts.asset = { runeId: info.id, amount: want.toString(), utxos };
    summary = { label: `${asset.amount} ${info.spaced}`, runeId: info.id };
  }

  // 3. payment: confirmed UTXOs with nothing on them
  const pay = held[wallet.payment.address]
    .filter((u) => u.confirmed && live(wallet.payment.address, u) && !u.inscriptions.length && !u.runes.length &&
      u.value >= 600 && !assetOutpoints.has(`${u.txid}:${u.vout}`))
    .sort((x, y) => y.value - x.value)
    .map((u) => asUtxo(wallet.payment.address, u));
  if (!pay.length) throw new Refusal("the wallet's payment address has no confirmed bitcoin free of inscriptions and runes to pay with");
  if (asset.kind === "alkane") {
    // with no runestone every alkane in the inputs lands in the lock: pay only with outputs that hold none
    const kept = [];
    for (const u of pay.slice(0, 6)) {                     // largest first: the builder rarely needs more
      if (!Object.keys(await alkanes.at(u.txid, u.vout)).length) kept.push(u);
    }
    if (!kept.length) throw new Refusal("the wallet's payment UTXOs hold alkanes; the lock would take them too");
    pay.splice(0, pay.length, ...kept);
  }
  opts.payment = pay;
  f.add("ok", `${pay.length} clean payment UTXO(s), ${pay.reduce((s, u) => s + u.value, 0).toLocaleString("en-US")} sat`);

  return { opts, findings: f.lines, summary };
}
