// Public services the page reads from, straight from the browser (all send Access-Control-Allow-Origin: *).
//
//   chain     mempool.space (Esplora API): UTXOs, fee rates, transactions, broadcast
//   indexers  Xverse (api-3.xverse.app): every UTXO of an address with its inscriptions and runes, one inscription
//             UniSat open API: one inscription, the runes in one UTXO. Keyless, so it is often rate-limited;
//             when it does not answer the page says so and goes on with Xverse alone.
//             Its alkanes API (same keyless limits) tells the alkanes in an output (alkanes.js).
//
// Rule for the indexers (the same one reliq uses): at least one shows the asset where we expect it and none shows
// it anywhere else.

export const SERVICES = {
  mainnet: {
    esplora: "https://mempool.space/api",
    explorer: "https://mempool.space",
    xverse: "https://api-3.xverse.app",
    unisat: "https://open-api.unisat.io",
  },
};

// Regtest is for tests only: the services are a local stand-in (tests/fake_public.py) named in the link.
export function services(network, base) {
  if (network === "regtest") {
    if (!base || !/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(base)) throw new Error("regtest needs a local api= base");
    return { esplora: base + "/esplora", explorer: null, xverse: base + "/xverse", unisat: base + "/unisat" };
  }
  const s = SERVICES[network];
  if (!s) throw new Error(`this page works on mainnet only (the link says ${network})`);
  return s;
}

// Big rune amounts do not fit a JS number: read every "amount" as a string before JSON.parse touches it.
export function parseJSONKeepAmounts(text) {
  return JSON.parse(text.replace(/"amount"\s*:\s*(-?\d+(?:\.\d+)?)/g, '"amount":"$1"'));
}

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function fetchText(url, { method = "GET", body, timeout = 20000, tries = 3 } = {}) {
  let last;
  for (let i = 0; i < tries; i++) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), timeout);
    try {
      const r = await fetch(url, { method, body, signal: ctl.signal });
      const text = await r.text();
      if (r.status < 500 && r.status !== 429) return { status: r.status, text };
      last = new Error(`${new URL(url).host} answered ${r.status}`);
    } catch (e) {
      last = new Error(`${new URL(url).host}: ${e.name === "AbortError" ? "timed out" : e.message}`);
    } finally {
      clearTimeout(t);
    }
    if (i + 1 < tries) await sleep(800 * (i + 1));
  }
  throw last;
}

// ---------------------------------------------------------------- chain (Esplora)
export class Chain {
  constructor(svc) {
    this.base = svc.esplora;
    this.explorer = svc.explorer;
  }

  async json(path) {
    const r = await fetchText(this.base + path);
    if (r.status !== 200) throw new Error(`${path}: ${r.status} ${r.text.slice(0, 120)}`);
    return JSON.parse(r.text);
  }

  fees() {
    return this.json("/v1/fees/recommended");   // { fastestFee, halfHourFee, hourFee, economyFee, minimumFee }
  }

  height() {
    return this.json("/blocks/tip/height");   // a bare number, which JSON.parse reads
  }

  utxos(address) {
    return this.json(`/address/${address}/utxo`);   // [{ txid, vout, value, status: { confirmed } }]
  }

  // How many transactions ever touched this address (confirmed and in the mempool).
  async txCount(address) {
    const a = await this.json(`/address/${address}`);
    return (a.chain_stats?.tx_count ?? 0) + (a.mempool_stats?.tx_count ?? 0);
  }

  tx(txid) {
    return this.json(`/tx/${txid}`);
  }

  outspend(txid, vout) {
    return this.json(`/tx/${txid}/outspend/${vout}`);
  }

  async broadcast(rawHex) {
    const r = await fetchText(this.base + "/tx", { method: "POST", body: rawHex, tries: 1, timeout: 30000 });
    if (r.status !== 200) throw new Error(`the network refused the transaction: ${r.text.slice(0, 300)}`);
    return r.text.trim();
  }

  txUrl(txid) {
    return this.explorer ? `${this.explorer}/tx/${txid}` : null;
  }

  addressUrl(address) {
    return this.explorer ? `${this.explorer}/address/${address}` : null;
  }
}

// ---------------------------------------------------------------- indexers
export const runeKey = (name) => String(name).toUpperCase().replace(/[^A-Z]/g, "");

export class Xverse {
  constructor(svc) {
    this.base = svc.xverse;
  }

  async get(path) {
    const r = await fetchText(this.base + path, { timeout: 30000 });
    return { status: r.status, data: r.status === 200 ? parseJSONKeepAmounts(r.text) : null };
  }

  // Every UTXO of the address (confirmed and unconfirmed) with what is on it.
  async utxos(address, maxPages = 20) {
    const out = [];
    for (let page = 0; page < maxPages; page++) {
      const r = await this.get(`/v2/address/${address}/ordinal-utxo?offset=${page * 60}&limit=60`);
      if (r.status !== 200) throw new Error(`Xverse's indexer answered ${r.status} for ${address}`);
      for (const u of r.data.results) out.push(normalizeXverseUtxo(u));
      if (r.data.results.length < 60 || out.length >= r.data.total) return out;
    }
    throw new Error(`${address} has more than ${maxPages * 60} UTXOs; use a wallet account with fewer`);
  }

  async inscription(id) {
    let r;
    try {
      r = await this.get(`/v1/ordinals/inscriptions/${id}`);
    } catch (e) {
      return { unavailable: e.message };
    }
    if (r.status === 404) return { found: false };
    if (r.status !== 200) return { unavailable: `answered ${r.status}` };
    const d = r.data;
    return { found: true, address: d.address, outpoint: d.output, offset: Number(d.offset) };
  }

  async rune(name) {
    const r = await this.get(`/v1/runes/${runeKey(name)}`);
    if (r.status !== 200) return null;
    return { id: r.data.id, divisibility: Number(r.data.entry.divisibility), spaced: r.data.entry.spaced_rune };
  }
}

export function normalizeXverseUtxo(u) {
  const inscriptions = [];
  for (const s of u.sat_ranges || []) {
    for (const i of s.inscriptions || []) inscriptions.push({ id: i.id, offset: Number(s.offset) });
  }
  const runes = (u.runes || []).map(([name, r]) => ({
    key: runeKey(name), id: r.rune_id, amount: String(r.amount), divisibility: Number(r.divisibility),
  }));
  return {
    txid: u.txid, vout: Number(u.vout), value: Number(u.value),
    confirmed: u.block_height !== null && u.block_height !== undefined, inscriptions, runes,
  };
}

// UniSat keyless: about one request a second shared by everyone. Calls are spaced; a refusal is "unavailable".
export class UniSat {
  constructor(svc) {
    this.base = svc.unisat;
    this.next = 0;
  }

  async get(path) {
    const wait = this.next - Date.now();
    if (wait > 0) await sleep(wait);
    this.next = Date.now() + 1100;
    let r;
    try {
      r = await fetchText(this.base + path, { tries: 1, timeout: 15000 });
    } catch (e) {
      return { unavailable: e.message };
    }
    if (r.status !== 200) return { unavailable: `answered ${r.status}` };
    const d = parseJSONKeepAmounts(r.text);
    if (d.code === -2005) return { unavailable: "rate-limited" };
    return { code: d.code, data: d.data, msg: d.msg };
  }

  async inscription(id) {
    const r = await this.get(`/v1/indexer/inscription/info/${id}`);
    if (r.unavailable) return r;
    if (r.code !== 0 || !r.data) return { found: false };
    const u = r.data.utxo;
    const mine = (u.inscriptions || []).find((i) => i.inscriptionId === id);
    return {
      found: true, address: u.address, outpoint: `${u.txid}:${u.vout}`,
      offset: mine ? Number(mine.offset) : null,
      others: (u.inscriptions || []).map((i) => i.inscriptionId).filter((x) => x !== id),
    };
  }

  async runesAt(txid, vout) {
    const r = await this.get(`/v1/indexer/runes/utxo/${txid}/${vout}/balance`);
    if (r.unavailable) return r;
    if (r.code !== 0) return { unavailable: r.msg || `code ${r.code}` };
    return { runes: (r.data || []).map((x) => ({ key: runeKey(x.rune), amount: String(x.amount) })) };
  }
}

// ---------------------------------------------------------------- amounts
export function toBaseUnits(amount, divisibility) {
  const s = String(amount).trim();
  if (!/^\d+(\.\d+)?$/.test(s)) throw new Error(`bad amount ${s}`);
  const [i, f = ""] = s.split(".");
  if (f.replace(/0+$/, "").length > divisibility) {
    throw new Error(`${s} has more decimals than the rune allows (${divisibility})`);
  }
  return BigInt(i + f.padEnd(divisibility, "0").slice(0, divisibility));
}

export function fromBaseUnits(base, divisibility) {
  const s = BigInt(base).toString().padStart(divisibility + 1, "0");
  if (!divisibility) return s;
  const i = s.slice(0, -divisibility);
  const f = s.slice(-divisibility).replace(/0+$/, "");
  return f ? `${i}.${f}` : i;
}
