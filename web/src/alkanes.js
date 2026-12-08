// Alkanes, read from UniSat's keyless alkanes API (it runs metashrew v9.1 + alkanes-rs v3.0, as reliq's indexer
// does, and sends Access-Control-Allow-Origin: *; the public metashrew JSON-RPC endpoints do not, so a page cannot
// read them). reliq on the computer asks a metashrew indexer itself (reliq/alkanes.py).
//
// Alkanes balances live in outputs, as runes do. A spend with no runestone sends every alkane in its inputs to the
// first output that is not OP_RETURN (alkanes-rs protorune, mainnet from block 972,000). The page moves alkanes only
// that way: one whole UTXO into output 0, no protostone.
//
//   v1/indexer/alkanes/status                           { bestHeight, ... }
//   v1/indexer/alkanes/utxo/<txid>/<vout>/balance       [{ alkaneid, amount, tokenData }]
//   v1/indexer/address/<a>/alkanes/<id>/utxo            { total, utxo: [{ txid, vout, satoshi, alkanes: [...] }] }
import { fetchText, sleep } from "./api.js";

export const ALKANE_RE = /^(\d+)@(\d+):(\d+)$/;

export function parseAlkane(text) {
  const m = ALKANE_RE.exec(String(text || "").trim());
  if (!m || BigInt(m[1]) <= 0n) return null;
  return { kind: "alkane", id: `${BigInt(m[2])}:${BigInt(m[3])}`, amount: BigInt(m[1]).toString() };
}

// [{ alkaneid, amount }] -> { "block:tx": BigInt }
export function sheetOf(list) {
  const sheet = {};
  for (const x of list || []) {
    if (!/^\d+:\d+$/.test(x.alkaneid || "") || !/^\d+$/.test(String(x.amount))) throw new Error("odd alkanes answer");
    sheet[x.alkaneid] = (sheet[x.alkaneid] || 0n) + BigInt(x.amount);
  }
  return sheet;
}

// Exactly this alkane, this amount, nothing else.
export const sheetIsExactly = (sheet, id, amount) =>
  Object.keys(sheet).length === 1 && sheet[id] !== undefined && sheet[id] === BigInt(amount);

export class Alkanes {
  constructor(svc) {
    this.base = svc.unisat;
  }

  async json(path) {
    for (let i = 0; ; i++) {
      const r = await fetchText(this.base + path);
      let d;
      try {
        d = JSON.parse(r.text);
      } catch {
        throw new Error(`the alkanes indexer answered ${r.status}`);
      }
      if (r.status === 200 && d.code === 0) return d.data;
      if (i < 3 && (r.status === 429 || d.code === -2005)) {         // keyless: one request a second or so
        await sleep(1200 * (i + 1));
        continue;
      }
      throw new Error(`the alkanes indexer: ${d.msg || r.status}`);
    }
  }

  async height() {
    return Number((await this.json("/v1/indexer/alkanes/status")).bestHeight);
  }

  // { "block:tx": BigInt } in one output
  async at(txid, vout) {
    return sheetOf(await this.json(`/v1/indexer/alkanes/utxo/${txid}/${vout}/balance`));
  }

  // the outputs of an address that hold this alkane: [{ txid, vout, value, sheet }]
  async utxosOf(address, id) {
    const out = [];
    for (let start = 0; ; start += 100) {
      const d = await this.json(`/v1/indexer/address/${address}/alkanes/${id}/utxo?start=${start}&limit=100`);
      for (const u of d.utxo || []) out.push({ txid: u.txid, vout: u.vout, value: u.satoshi, sheet: sheetOf(u.alkanes) });
      if (!d.utxo?.length || out.length >= d.total || start >= 1000) return out;
    }
  }
}
