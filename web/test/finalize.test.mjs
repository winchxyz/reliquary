// finalizeSigned: a wallet's signed PSBT whose input carries an empty finalScriptWitness or finalScriptSig
// (seen from Xverse on a nested segwit input) must still finalize from the partial signature.
import test from "node:test";
import assert from "node:assert/strict";
import * as btc from "@scure/btc-signer";
import { secp256k1 } from "@noble/curves/secp256k1";
import { finalizeSigned } from "../src/deposit.js";

function signedNested() {
  const priv = secp256k1.utils.randomPrivateKey();
  const inner = btc.p2wpkh(secp256k1.getPublicKey(priv, true));
  const outer = btc.p2sh(inner);
  const t = new btc.Transaction();
  t.addInput({ txid: "11".repeat(32), index: 0, witnessUtxo: { script: outer.script, amount: 20000n },
    redeemScript: inner.script });
  t.addOutputAddress(outer.address, 19000n);
  t.sign(priv);
  return btc.Transaction.fromPSBT(t.toPSBT());
}

for (const [name, patch] of [["no final fields", {}], ["empty finalScriptWitness", { finalScriptWitness: [] }],
  ["empty finalScriptSig", { finalScriptSig: new Uint8Array() }]]) {
  test(`finalizeSigned: ${name}`, () => {
    const t = signedNested();
    Object.assign(t.inputs[0], patch);
    const r = finalizeSigned(t);
    const back = btc.Transaction.fromRaw(Buffer.from(r.hex, "hex"));
    assert.equal(back.getInput(0).finalScriptSig.length, 23);
    assert.equal(back.getInput(0).finalScriptWitness.length, 2);
  });
}
