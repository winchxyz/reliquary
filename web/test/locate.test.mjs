// Offline: how the page reads the indexers and decides what the deposit spends.
import test from "node:test";
import assert from "node:assert/strict";
import { parseJSONKeepAmounts, toBaseUnits, fromBaseUnits, normalizeXverseUtxo, runeKey } from "../src/api.js";
import { locate, parseAsset, Refusal } from "../src/locate.js";

const ORD = "bc1pmzfrwwndsqmk5yh69yjr5lfgfg4ev8c0tsc06e";   // shapes only; never used on chain
const PAY = "3Kn3W3CWj4hqpcwHHNHmBmXNbR7Mo1DTfU";
const LOCK = "bc1q4lf2kjrmxqfgz57y9l3fy4exl9q4ly5sdfr86y3na5zyyz9asf4q6axyld";
const T = (c) => c.repeat(64);
const IID = T("a") + "i0";

test("rune amounts beyond 2^53 survive JSON", () => {
  const d = parseJSONKeepAmounts('{"runes":[["X",{"amount":96500000000000000000000,"divisibility":18}]]}');
  assert.equal(d.runes[0][1].amount, "96500000000000000000000");
});

test("display amounts and base units", () => {
  assert.equal(toBaseUnits("1.5", 5), 150000n);
  assert.equal(toBaseUnits("7", 0), 7n);
  assert.throws(() => toBaseUnits("0.001", 2));
  assert.equal(fromBaseUnits(150000n, 5), "1.5");
  assert.equal(fromBaseUnits(5n, 2), "0.05");
  assert.equal(runeKey("DOG•GO•TO•THE•MOON"), "DOGGOTOTHEMOON");
  assert.equal(runeKey("DOGâ€¢GO"), "DOGGO");   // Xverse sometimes sends the spacer double-encoded
});

test("asset text", () => {
  assert.deepEqual(parseAsset(IID), { kind: "inscription", id: IID });
  assert.deepEqual(parseAsset("7:RELIQUARYTESTRUNE"), { kind: "rune", amount: "7", rune: "RELIQUARYTESTRUNE" });
  assert.throws(() => parseAsset("hello"), Refusal);
  assert.deepEqual(parseAsset("50000sat"), { kind: "btc", sats: 50000 });
  assert.throws(() => parseAsset("0sat"), Refusal);
});

test("an Xverse UTXO", () => {
  const u = normalizeXverseUtxo({ txid: T("b"), vout: 1, value: 546, block_height: null,
    sat_ranges: [{ offset: 0, inscriptions: [{ id: IID }] }], runes: [["A•B", { amount: "5", divisibility: 0, rune_id: "1:2" }]] });
  assert.deepEqual(u, { txid: T("b"), vout: 1, value: 546, confirmed: false,
    inscriptions: [{ id: IID, offset: 0 }], runes: [{ key: "AB", id: "1:2", amount: "5", divisibility: 0 }] });
});

// ---------------------------------------------------------------- locate with stand-in services
function world({ lockTxs = 0, xv, us, utxos }) {
  const all = utxos;
  return {
    chain: {
      txCount: async () => lockTxs,
      utxos: async (a) => all.filter((u) => u.address === a).map((u) => ({ txid: u.txid, vout: u.vout, value: u.value })),
    },
    xverse: {
      utxos: async (a) => all.filter((u) => u.address === a),
      inscription: async () => xv,
      rune: async () => ({ id: "840000:3", divisibility: 0, spaced: "R•R" }),
    },
    unisat: {
      inscription: async () => us,
      runesAt: async () => ({ unavailable: "rate-limited" }),
    },
  };
}
const wallet = { ordinals: { address: ORD, publicKey: "" }, payment: { address: PAY, publicKey: "02" + "11".repeat(32) } };
const insUtxo = { txid: T("c"), vout: 0, value: 10000, address: ORD, confirmed: true, inscriptions: [{ id: IID, offset: 0 }], runes: [] };
const payUtxo = { txid: T("d"), vout: 2, value: 50000, address: PAY, confirmed: true, inscriptions: [], runes: [] };
const here = { found: true, address: ORD, outpoint: `${T("c")}:0`, offset: 0 };
const link = { lock: LOCK, asset: IID, reserve: 10000 };

test("inscription: one indexer is enough when the other is rate-limited", async () => {
  const w = world({ xv: here, us: { unavailable: "rate-limited" }, utxos: [insUtxo, payUtxo] });
  const r = await locate({ network: "mainnet", link, wallet, ...w });
  assert.equal(r.opts.asset.utxo.txid, T("c"));
  assert.equal(r.opts.asset.offset, 0);
  assert.equal(r.opts.payment.length, 1);
  assert.ok(r.findings.some(([s, t]) => s === "warn" && /unisat: unavailable/.test(t)));
});

test("inscription: indexers that disagree stop it", async () => {
  const w = world({ xv: here, us: { ...here, outpoint: `${T("e")}:0`, others: [] }, utxos: [insUtxo, payUtxo] });
  await assert.rejects(locate({ network: "mainnet", link, wallet, ...w }), /disagree/);
});

test("a used lock stops it before anything else", async () => {
  const w = world({ lockTxs: 1, xv: here, us: here, utxos: [insUtxo, payUtxo] });
  await assert.rejects(locate({ network: "mainnet", link, wallet, ...w }), /one deposit/);
});

test("inscription in someone else's address", async () => {
  const w = world({ xv: { ...here, address: "bc1qother" }, us: { unavailable: "x" }, utxos: [payUtxo] });
  await assert.rejects(locate({ network: "mainnet", link, wallet, ...w }), /not an address of the connected wallet/);
});

test("payment UTXOs with inscriptions or runes are never used", async () => {
  const dirty = [{ ...payUtxo, inscriptions: [{ id: T("f") + "i0", offset: 0 }] }, { ...payUtxo, vout: 3, runes: [{ key: "X" }] }];
  const w = world({ xv: here, us: { unavailable: "x" }, utxos: [insUtxo, ...dirty] });
  await assert.rejects(locate({ network: "mainnet", link, wallet, ...w }), /no confirmed bitcoin free of inscriptions and runes/);
});

test("rune: picks UTXOs without inscriptions until the amount is covered", async () => {
  const r1 = { txid: T("1"), vout: 0, value: 546, address: ORD, confirmed: true, inscriptions: [], runes: [{ key: "RR", id: "840000:3", amount: "4" }] };
  const r2 = { ...r1, txid: T("2"), runes: [{ key: "RR", id: "840000:3", amount: "5" }] };
  const r3 = { ...r1, txid: T("3"), inscriptions: [{ id: IID, offset: 0 }], runes: [{ key: "RR", id: "840000:3", amount: "100" }] };
  const w = world({ utxos: [r1, r2, r3, payUtxo] });
  const r = await locate({ network: "mainnet", link: { ...link, asset: "7:RR" }, wallet, ...w });
  assert.equal(r.opts.asset.amount, "7");
  assert.deepEqual(r.opts.asset.utxos.map((u) => u.txid), [T("2"), T("1")]);
});

// ---------------------------------------------------------------- alkanes
test("alkane asset text", () => {
  assert.deepEqual(parseAsset("1000@2:0"), { kind: "alkane", id: "2:0", amount: "1000" });
  assert.throws(() => parseAsset("0@2:0"), Refusal);
  assert.throws(() => parseAsset("1.5@2:0"), Refusal);
});

function alkWorld(utxos, sheets, { ih = 100, ch = 100 } = {}) {
  const w = world({ utxos });
  w.chain.height = async () => ch;
  w.alkanes = {
    height: async () => ih,
    at: async (txid, vout) => sheets[`${txid}:${vout}`] || {},
    utxosOf: async (a, id) => utxos.filter((u) => u.address === a && sheets[`${u.txid}:${u.vout}`]?.[id] !== undefined)
      .map((u) => ({ txid: u.txid, vout: u.vout, value: u.value, sheet: sheets[`${u.txid}:${u.vout}`] })),
  };
  return w;
}
const alkLink = { ...link, asset: "1000@2:0" };
const a1 = { txid: T("a"), vout: 0, value: 546, address: ORD, confirmed: true, inscriptions: [], runes: [] };

test("alkane: the one UTXO holding exactly the amount and nothing else", async () => {
  const a2 = { ...a1, txid: T("b") };                       // the right amount next to another alkane
  const a3 = { ...a1, txid: T("e") };                       // more than the amount
  const sheets = { [`${T("a")}:0`]: { "2:0": 1000n }, [`${T("b")}:0`]: { "2:0": 1000n, "2:9": 1n }, [`${T("e")}:0`]: { "2:0": 5000n } };
  const r = await locate({ network: "mainnet", link: alkLink, wallet, ...alkWorld([a3, a2, a1, payUtxo], sheets) });
  assert.equal(r.opts.kind, "alkane");
  assert.equal(r.opts.asset.utxo.txid, T("a"));
  assert.equal(r.opts.payment.length, 1);
});

test("alkane: no exact UTXO, a lagging indexer, or alkanes on the payment UTXO stop it", async () => {
  const s = { [`${T("a")}:0`]: { "2:0": 999n } };
  await assert.rejects(locate({ network: "mainnet", link: alkLink, wallet, ...alkWorld([a1, payUtxo], s) }), /exactly 1000.*holds 999/s);
  const ok = { [`${T("a")}:0`]: { "2:0": 1000n } };
  await assert.rejects(locate({ network: "mainnet", link: alkLink, wallet, ...alkWorld([a1, payUtxo], ok, { ih: 97 }) }), /indexer is at block 97/);
  const insc = { ...a1, inscriptions: [{ id: IID, offset: 0 }] };
  await assert.rejects(locate({ network: "mainnet", link: alkLink, wallet, ...alkWorld([insc, payUtxo], ok) }), /no confirmed UTXO/);
  const dirtyPay = { ...ok, [`${T("d")}:2`]: { "2:7": 1n } };
  await assert.rejects(locate({ network: "mainnet", link: alkLink, wallet, ...alkWorld([a1, payUtxo], dirtyPay) }), /payment UTXOs hold alkanes/);
});
