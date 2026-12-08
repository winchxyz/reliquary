// The deposit transaction: an asset and a fee reserve into a PQSB lock, built as a PSBT for the user's wallet.
//
// Pure functions, no network, no wallet. Tested against regtest in tests/test_deposit_page.py.
//
// Inscription deposit                           Rune deposit
//   in  0  the inscription's UTXO               in  0..k  UTXOs holding the rune (no inscriptions on them)
//   in  1+ clean payment UTXOs                  in  k+1.. clean payment UTXOs
//   out 0  the lock, `reserve` sat              out 0  the lock, `reserve` sat
//   out 1  change to the payment address        out 1  rune change to the ordinals address (if any is left)
//                                               out .  change to the payment address
//                                               out .  OP_RETURN runestone: AMOUNT of the rune to output 0,
//                                                      everything else (pointer) to the rune change output
//
// Sats move first in, first out, so the inscribed sat of input 0 at offset o lands in output 0 at offset o as long
// as o < reserve. Payment UTXOs must carry no inscription and no rune: the caller checks that with an indexer.
import * as btc from "@scure/btc-signer";
import { base64, hex } from "@scure/base";

export const NETWORKS = {
  mainnet: btc.NETWORK,
  signet: btc.TEST_NETWORK,
  testnet: btc.TEST_NETWORK,
  regtest: { bech32: "bcrt", pubKeyHash: 0x6f, scriptHash: 0xc4, wif: 0xef },
};

export const DUST = 546;                 // change below this goes to the fee
export const SPEND_VSIZE_MAX = 1089;     // one lock spend, as reliq prices it (docs/SPEC-MVP.md)
export const MIN_OUT = 330;

// vbytes per input and output by address type (BIP 141 weights / 4, rounded up)
const IN_VB = { p2tr: 57.5, p2wpkh: 68.5, "p2sh-p2wpkh": 91.5 };
const OUT_VB = { p2tr: 43, p2wsh: 43, p2wpkh: 31, p2sh: 32, p2pkh: 34 };

export function addressType(address, network) {
  const d = btc.Address(NETWORKS[network]).decode(address);
  const t = { tr: "p2tr", wpkh: "p2wpkh", wsh: "p2wsh", sh: "p2sh", pkh: "p2pkh" }[d.type];
  if (!t) throw new Error(`unsupported address type ${d.type}`);
  return t;
}

export function outScript(address, network) {
  return btc.OutScript.encode(btc.Address(NETWORKS[network]).decode(address));
}

// ---------------------------------------------------------------- runestones (ord's runes specification)
export function leb128(n) {
  let v = BigInt(n);
  if (v < 0n) throw new Error("negative varint");
  const out = [];
  do {
    let byte = Number(v & 0x7fn);
    v >>= 7n;
    if (v > 0n) byte |= 0x80;
    out.push(byte);
  } while (v > 0n);
  return out;
}

export const TAG_BODY = 0;
export const TAG_POINTER = 22;

// One edict: `amount` (base units) of rune `block:tx` to output `output`; unallocated runes go to `pointer`.
export function runestone({ block, tx, amount, output, pointer }) {
  const payload = [];
  if (pointer !== undefined && pointer !== null) payload.push(...leb128(TAG_POINTER), ...leb128(pointer));
  payload.push(...leb128(TAG_BODY), ...leb128(block), ...leb128(tx), ...leb128(amount), ...leb128(output));
  if (payload.length > 75) throw new Error("runestone too long for this builder");
  return Uint8Array.from([0x6a, 0x5d, payload.length, ...payload]);   // OP_RETURN OP_13 <payload>
}

// ---------------------------------------------------------------- sizing
export function estimateVsize(inputTypes, outputs) {
  let vb = 10.5;
  for (const t of inputTypes) vb += IN_VB[t] ?? 148;
  for (const o of outputs) vb += o.opReturn ? 9 + o.opReturn.length : OUT_VB[o.type] ?? 43;
  return Math.ceil(vb + 1);
}

export const spendFee = (rate) => Math.ceil(rate * SPEND_VSIZE_MAX);
export const minReserve = (rate) => spendFee(rate) + MIN_OUT;
export const hopsLeft = (value, offset, rate) =>
  Math.max(0, Math.floor(Math.min(value - offset - 1, value - MIN_OUT) / spendFee(rate)));

// ---------------------------------------------------------------- the builder
//
// opts = {
//   network, lock, reserve, feeRate, kind: "inscription" | "rune" | "alkane" | "btc",
//   asset:  inscription: { utxo, offset, othersInUtxo: bool, runesInUtxo: bool }
//           alkane:      { utxo } (holding exactly the alkanes to lock; every input's alkanes land in output 0)
//           rune:        { runeId: "block:tx", amount: base units (string), utxos: [utxo + runeAmount, otherRunes] }
//   payment: [utxo...], paymentAddress, ordinalsAddress,
// }
// utxo = { txid, vout, value, address, publicKey? (hex: x-only or compressed for p2tr, compressed for p2sh) }
export function buildDeposit(o) {
  const net = NETWORKS[o.network];
  if (!net) throw new Error(`unknown network ${o.network}`);
  const reserve = Number(o.reserve);
  const rate = Number(o.feeRate);
  if (!(rate >= 1)) throw new Error("fee rate must be at least 1 sat/vB");
  if (addressType(o.lock, o.network) !== "p2wsh") throw new Error("the lock address must be a P2WSH address");
  if (reserve < minReserve(rate)) {
    throw new Error(`reserve ${reserve} sat is below one lock spend at ${rate} sat/vB plus 330 (${minReserve(rate)} sat)`);
  }

  const assetInputs = [];
  const outputs = [{ address: o.lock, value: reserve, type: "p2wsh", role: "lock" }];
  let stone = null;

  if (o.kind === "inscription") {
    const a = o.asset;
    if (a.othersInUtxo) throw new Error("this inscription shares its UTXO with other inscriptions; split them first");
    if (a.runesInUtxo) throw new Error("this inscription's UTXO also holds runes; move them out first");
    if (!(a.offset >= 0) || a.offset >= reserve) {
      throw new Error(`the inscription sits at offset ${a.offset} of its UTXO, which must be below the reserve`);
    }
    if (hopsLeft(reserve, a.offset, rate) < 1) throw new Error("at this offset the reserve cannot pay even one spend");
    assetInputs.push(a.utxo);
  } else if (o.kind === "alkane") {
    // the whole UTXO, no runestone: alkanes-rs settles every alkane of the inputs to output 0, the lock
    assetInputs.push(o.asset.utxo);
  } else if (o.kind === "rune") {
    const a = o.asset;
    const [block, tx] = a.runeId.split(":").map((x) => BigInt(x));
    const want = BigInt(a.amount);
    if (want <= 0n) throw new Error("rune amount must be positive");
    let have = 0n;
    let otherRunes = false;
    for (const u of a.utxos) {
      if (u.inscriptions) continue;                       // never move an inscription by accident
      assetInputs.push(u);
      have += BigInt(u.runeAmount);
      if (u.otherRunes) otherRunes = true;
      if (have >= want) break;
    }
    if (have < want) throw new Error(`the wallet holds ${have} base units of this rune in usable UTXOs, less than ${want}`);
    const leftover = have > want || otherRunes;
    if (leftover) outputs.push({ address: o.ordinalsAddress, value: DUST, type: addressType(o.ordinalsAddress, o.network), role: "rune-change" });
    // indexes: 0 lock, 1 rune change (if any), then BTC change, then the runestone; the edict names output 0 only
    stone = runestone({ block, tx, amount: want, output: 0, pointer: leftover ? 1 : undefined });
  } else if (o.kind !== "btc") {                        // plain bitcoin: no asset input, the lock output is it
    throw new Error(`unknown asset kind ${o.kind}`);
  }

  // add payment UTXOs until the outputs and the fee are covered
  const typeOf = (u) => utxoType(u, o.network);
  const changeType = addressType(o.paymentAddress, o.network);
  const outsFor = (withChange) => [...outputs, ...(withChange ? [{ type: changeType }] : []), ...(stone ? [{ opReturn: stone }] : [])];
  const assetIn = assetInputs.reduce((s, u) => s + Number(u.value), 0);
  const fixedOut = outputs.reduce((s, x) => s + x.value, 0);
  const candidates = [...o.payment];
  const pay = [];
  let payIn = 0;
  let fee;
  let change;
  for (;;) {
    const types = [...assetInputs, ...pay].map(typeOf);
    const feeWith = Math.ceil(estimateVsize(types, outsFor(true)) * rate);
    const feeWithout = Math.ceil(estimateVsize(types, outsFor(false)) * rate);
    const left = assetIn + payIn - fixedOut;
    if (left - feeWith >= DUST) { fee = feeWith; change = left - feeWith; break; }
    if (left >= feeWithout) { fee = left; change = 0; break; }   // what is left is under dust: it joins the fee
    if (!candidates.length) throw new Error(`not enough bitcoin: about ${feeWith + DUST - left} sat more is needed`);
    const u = candidates.shift();
    pay.push(u);
    payIn += Number(u.value);
  }

  const tx = new btc.Transaction({ allowUnknownOutputs: true });
  const inputs = [...assetInputs, ...pay];
  for (const u of inputs) tx.addInput(inputFor(u, o.network));
  for (const x of outputs) tx.addOutputAddress(x.address, BigInt(x.value), net);
  if (change) tx.addOutputAddress(o.paymentAddress, BigInt(change), net);
  if (stone) tx.addOutput({ script: stone, amount: 0n });

  const psbt = tx.toPSBT();
  return {
    psbtBase64: base64.encode(psbt),
    psbtHex: hex.encode(psbt),
    fee,
    vsize: estimateVsize(inputs.map(typeOf), outsFor(change > 0)),
    change,
    inputs: inputs.map((u, i) => ({ index: i, address: u.address, txid: u.txid, vout: u.vout, value: Number(u.value) })),
    outputs: [
      ...outputs.map((x) => ({ address: x.address, value: x.value, role: x.role })),
      ...(change ? [{ address: o.paymentAddress, value: change, role: "change" }] : []),
      ...(stone ? [{ opReturn: hex.encode(stone), value: 0, role: "runestone" }] : []),
    ],
    runestone: stone ? hex.encode(stone) : null,
  };
}

function utxoType(u, network) {
  const t = addressType(u.address, network);
  return t === "p2sh" ? "p2sh-p2wpkh" : t;   // the only P2SH addresses wallets give us are nested segwit
}

function inputFor(u, network) {
  const t = addressType(u.address, network);
  if (t === "p2pkh") throw new Error("legacy (1...) addresses are not supported");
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

// Where does the inscribed sat land? (first in, first out)
export function inscriptionLandsAt(inputValues, outputValues, inputIndex, offset) {
  let pos = offset;
  for (let i = 0; i < inputIndex; i++) pos += inputValues[i];
  let start = 0;
  for (let n = 0; n < outputValues.length; n++) {
    if (pos < start + outputValues[n]) return { output: n, offset: pos - start };
    start += outputValues[n];
  }
  return null;   // into the fee
}

// Check a PSBT the wallet gave back (or any PSBT) still has the lock output we built, before broadcasting.
// With expected.psbt (what we built), every input and output must be unchanged too.
export function checkSigned(psbtBase64OrHex, expected, network) {
  const decode = (s) => (/^[0-9a-f]+$/i.test(s) ? hex.decode(s) : base64.decode(s));
  const tx = btc.Transaction.fromPSBT(decode(psbtBase64OrHex));
  const out0 = tx.getOutput(0);
  if (hex.encode(out0.script) !== hex.encode(outScript(expected.lock, network)) || Number(out0.amount) !== Number(expected.reserve)) {
    throw new Error("the signed transaction does not pay the lock as built; not broadcasting");
  }
  if (expected.psbt) {
    const ours = btc.Transaction.fromPSBT(decode(expected.psbt));
    const outs = (t) => Array.from({ length: t.outputsLength }, (_, i) => {
      const o = t.getOutput(i);
      return `${hex.encode(o.script)}/${o.amount}`;
    }).join(",");
    const ins = (t) => Array.from({ length: t.inputsLength }, (_, i) => {
      const x = t.getInput(i);
      return `${hex.encode(x.txid)}:${x.index}`;
    }).join(",");
    if (outs(tx) !== outs(ours) || ins(tx) !== ins(ours)) {
      throw new Error("the wallet changed the transaction's inputs or outputs; not broadcasting");
    }
  }
  return tx;
}

// Finalize what the wallet left unfinalized and return the raw transaction.
export function finalizeSigned(tx) {
  for (let i = 0; i < tx.inputsLength; i++) {
    // A wallet may hand back an input with an empty finalScriptWitness or finalScriptSig (Xverse does for nested
    // segwit): not final. Drop the empty field and finalize from the partial signature.
    if (tx.inputStatus(i) === "finalized") continue;
    const x = tx.getInput(i);
    const clear = {};
    if (x.finalScriptWitness && !x.finalScriptWitness.length) clear.finalScriptWitness = undefined;
    if (x.finalScriptSig && !x.finalScriptSig.length) clear.finalScriptSig = undefined;
    if (Object.keys(clear).length) tx.updateInput(i, clear, true);
    tx.finalizeIdx(i);
  }
  return { hex: hex.encode(tx.extract()), txid: tx.id };
}
