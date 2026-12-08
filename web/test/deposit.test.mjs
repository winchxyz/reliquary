import test from "node:test";
import assert from "node:assert/strict";
import { hex } from "@scure/base";
import { buildDeposit, hopsLeft, inscriptionLandsAt, leb128, minReserve, runestone, spendFee } from "../src/deposit.js";

const LOCK = "bc1q4lf2kjrmxqfgz57y9l3fy4exl9q4ly5sdfr86y3na5zyyz9asf4q6axyld";
const TR = "bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7vqzk5jj0";
const PAY = "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq";
const TXID = "1edc2f5428e87b494fed5fb8e0553369b179c1eab5efaf487d20f914e75b8613";

test("leb128", () => {
  assert.deepEqual(leb128(0), [0]);
  assert.deepEqual(leb128(127), [127]);
  assert.deepEqual(leb128(128), [0x80, 0x01]);
  assert.deepEqual(leb128(840000), [0xc0, 0xa2, 0x33]);
  assert.deepEqual(leb128(2n ** 64n), [0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x02]);
});

test("runestone bytes, computed by hand", () => {
  // pointer 1; body; edict 840000:3, 1000 to output 0
  assert.equal(hex.encode(runestone({ block: 840000n, tx: 3n, amount: 1000n, output: 0, pointer: 1 })),
    "6a5d0a160100c0a23303e80700");
  assert.equal(hex.encode(runestone({ block: 1n, tx: 0n, amount: 5n, output: 0 })), "6a5d050001000500");
});

test("fees and hops match reliq's checks.py", () => {
  assert.equal(spendFee(1), 1089);
  assert.equal(spendFee(1.5), 1634);
  assert.equal(minReserve(2), 2178 + 330);
  assert.equal(hopsLeft(10000, 0, 1), 8);
  assert.equal(hopsLeft(10000, 0, 2), 4);
  assert.equal(hopsLeft(14800, 5000, 1), 8);
});

test("inscription lands first in, first out", () => {
  assert.deepEqual(inscriptionLandsAt([546, 20000], [10000, 10000], 0, 0), { output: 0, offset: 0 });
  assert.deepEqual(inscriptionLandsAt([20000], [10000, 9000], 0, 12000), { output: 1, offset: 2000 });
  assert.equal(inscriptionLandsAt([1000], [500], 0, 900), null);
});

const base = (over = {}) => ({
  network: "mainnet", lock: LOCK, reserve: 10000, feeRate: 2, kind: "inscription",
  asset: { utxo: { txid: TXID, vout: 0, value: 546, address: TR, publicKey: "79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798" },
    offset: 0, othersInUtxo: false, runesInUtxo: false },
  payment: [{ txid: TXID, vout: 1, value: 50000, address: PAY }],
  paymentAddress: PAY, ordinalsAddress: TR, ...over,
});

test("inscription deposit: lock first, change last, fee covers the estimate", () => {
  const r = buildDeposit(base());
  assert.equal(r.outputs[0].address, LOCK);
  assert.equal(r.outputs[0].value, 10000);
  assert.equal(r.outputs[1].address, PAY);
  assert.equal(546 + 50000 - 10000 - r.change, r.fee);
  assert.ok(r.fee >= r.vsize * 2);
  assert.equal(r.inputs[0].txid, TXID);
  assert.equal(r.inputs[0].vout, 0);
});

test("plain bitcoin deposit: the lock output is the amount, no asset input", () => {
  const r = buildDeposit(base({ kind: "btc", asset: {}, reserve: 40000 }));
  assert.equal(r.outputs[0].address, LOCK);
  assert.equal(r.outputs[0].value, 40000);
  assert.equal(r.inputs.length, 1);
  assert.equal(r.inputs[0].vout, 1);
  assert.equal(50000 - 40000 - r.change, r.fee);
  assert.equal(r.runestone, null);
});

test("refusals", () => {
  assert.throws(() => buildDeposit(base({ reserve: 2000 })), /below one lock spend/);
  assert.throws(() => buildDeposit(base({ lock: PAY })), /P2WSH/);
  assert.throws(() => buildDeposit(base({ feeRate: 0.5 })), /at least 1/);
  assert.throws(() => buildDeposit(base({ asset: { ...base().asset, othersInUtxo: true } })), /other inscriptions/);
  assert.throws(() => buildDeposit(base({ asset: { ...base().asset, runesInUtxo: true } })), /runes/);
  assert.throws(() => buildDeposit(base({ asset: { ...base().asset, offset: 10000 } })), /offset/);
  assert.throws(() => buildDeposit(base({ payment: [] })), /not enough bitcoin/);
});

test("rune deposit: edict to the lock, pointer to the rune change", () => {
  const r = buildDeposit(base({
    kind: "rune",
    asset: { runeId: "840000:3", amount: "300", utxos: [{ txid: TXID, vout: 2, value: 546, address: TR, runeAmount: "1000" }] },
  }));
  assert.deepEqual(r.outputs.map((o) => o.address ?? "op_return"), [LOCK, TR, PAY, "op_return"]);
  assert.equal(r.runestone, hex.encode(runestone({ block: 840000n, tx: 3n, amount: 300n, output: 0, pointer: 1 })));
  const exact = buildDeposit(base({
    kind: "rune",
    asset: { runeId: "840000:3", amount: "1000", utxos: [{ txid: TXID, vout: 2, value: 546, address: TR, runeAmount: "1000" }] },
  }));
  assert.deepEqual(exact.outputs.map((o) => o.address ?? "op_return"), [LOCK, PAY, "op_return"]);
  assert.throws(() => buildDeposit(base({
    kind: "rune",
    asset: { runeId: "840000:3", amount: "5000", utxos: [{ txid: TXID, vout: 2, value: 546, address: TR, runeAmount: "1000" }] },
  })), /less than/);
});

test("alkane deposit: the asset UTXO first, the lock output 0, no runestone", () => {
  const utxo = { txid: "ab".repeat(32), vout: 4, value: 546, address: TR, publicKey: "79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798" };
  const r = buildDeposit(base({ kind: "alkane", asset: { utxo } }));
  assert.equal(r.inputs[0].txid, "ab".repeat(32));
  assert.equal(r.inputs[0].vout, 4);
  assert.equal(r.outputs[0].address, LOCK);
  assert.equal(r.runestone, null);
  assert.ok(r.outputs.every((o) => !o.opReturn));
});
