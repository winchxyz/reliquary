// A new PQSB lock in the browser: SegWit PQSB's P2WSH lock with pins (PQSB qsb2/p2wsh_pins.py, PinLock.level), and its
// lock file encrypted as reliq's lock.enc (reliq/vault.py). Only the making of a lock lives here: spending one needs
// PQSB's solver, which stays in reliq. tests/test_browser_lock.py checks every lock this file makes against PQSB itself.
import { secp256k1 } from "@noble/curves/secp256k1";
import { sha256 } from "@noble/hashes/sha256";
import { ripemd160 } from "@noble/hashes/ripemd160";
import { scryptAsync } from "@noble/hashes/scrypt";
import { hex, base64 } from "@scure/base";
import * as btc from "@scure/btc-signer";

export const N = secp256k1.CURVE.n;
// predicate.py: k = (q + 1) / 2, R = kG, r = X(R): the r of every opening (21 bytes in DER)
export const R_OPENING = 0x3b78ce563f89a0ed9414f5aa28ad0d96d6795f9c63n;

// p2wsh_pins.LEVELS: level -> (lengths of T by position, commitments, pinned positions)
export const LEVELS = {
  64: [[58, 59, 59, 59, 59, 59, 59, 59, 59], 79, 4],
  72: [[57, 59, 59, 59, 59, 59, 59, 59, 59], 79, 4],
  80: [[56, 59, 59, 59, 59, 59, 59, 59, 59], 79, 4],
  88: [[55, 59, 59, 59, 59, 59, 59, 59, 59], 79, 4],
};
const PQSB_NETWORK = { mainnet: "main", signet: "signet", testnet: "test", regtest: "regtest" };

// ---------------------------------------------------------------- randomness (secrets.randbelow, SystemRandom.shuffle)
function randBits(bits) {
  const bytes = new Uint8Array(Math.ceil(bits / 8));
  crypto.getRandomValues(bytes);
  let v = 0n;
  for (const b of bytes) v = (v << 8n) | BigInt(b);
  return v >> BigInt(bytes.length * 8 - bits);
}

export function randBelow(n) {
  if (n <= 0n) throw new Error("randBelow of a non-positive bound");
  const bits = n.toString(2).length;
  for (;;) {
    const v = randBits(bits);
    if (v < n) return v;
  }
}

function shuffle(a) {
  for (let i = a.length - 1; i > 0; i--) {
    const j = Number(randBelow(BigInt(i + 1)));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

// ---------------------------------------------------------------- script pieces (script.py, ecc.py)
const OP = { OP_0: 0x00, PUSHDATA1: 0x4c, PUSHDATA2: 0x4d, OP_1: 0x51, DROP: 0x75, TWODROP: 0x6d, OVER: 0x78, PICK: 0x79,
  ROLL: 0x7a, SIZE: 0x82, EQUALVERIFY: 0x88, ADD: 0x93, RIPEMD160: 0xa6, HASH160: 0xa9, CODESEPARATOR: 0xab,
  CHECKSIG: 0xac, CHECKSIGVERIFY: 0xad };

export const hash160 = (b) => ripemd160(sha256(b));

function push(data) {
  const n = data.length;
  if (n === 0) return [OP.OP_0];
  if (n <= 75) return [n, ...data];
  if (n <= 255) return [OP.PUSHDATA1, n, ...data];
  if (n <= 520) return [OP.PUSHDATA2, n & 0xff, n >> 8, ...data];
  throw new Error("a push of more than 520 bytes");
}

function encodeNum(v) {
  if (v === 0) return [];
  const out = [];
  let a = Math.abs(v);
  while (a) { out.push(a & 0xff); a = Math.floor(a / 256); }
  if (out[out.length - 1] & 0x80) out.push(v < 0 ? 0x80 : 0);
  else if (v < 0) out[out.length - 1] |= 0x80;
  return out;
}

function num(v) {
  if (v === 0) return [OP.OP_0];
  if (v >= 1 && v <= 16) return [OP.OP_1 + v - 1];
  return push(encodeNum(v));
}

function bigBytes(v) {
  let h = v.toString(16);
  if (h.length % 2) h = "0" + h;
  return hex.decode(h);
}

function derInt(v) {
  const b = bigBytes(v);
  return b[0] & 0x80 ? [0, ...b] : [...b];
}

export function der(r, s, hashtype = 1) {
  const a = derInt(r);
  const b = derInt(s);
  const body = [0x02, a.length, ...a, 0x02, b.length, ...b];
  return Uint8Array.from([0x30, body.length, ...body, hashtype]);
}

// predicate.bounds: (a, L), T of exactly D bytes when a <= u <= L
export function bounds(D) {
  const b = BigInt(D - 28);
  if (b < 2n) throw new Error("D below 30");
  return [1n << (8n * b - 9n), (1n << (8n * b - 1n)) - 1n];
}

// ---------------------------------------------------------------- the lock (p2wsh_pins.script_of, PinLock)
export function scriptOf(coms, pub, limits, k) {
  const n = coms.length;
  const h = limits.length;
  const below = [];
  for (let i = h - 1; i >= 0; i--) {
    if (i < k) below.push(`tag${i}`);
    below.push(`T${i}`, `A${i}`, `H${i}`, `B${i}`, `idx${i}`);
  }
  let pool = n;
  let top = 0;
  const depth = (label) => {
    const at = below.indexOf(label);
    if (at < 0) throw new Error(`no ${label} below`);
    return top + pool + below.length - 1 - at;
  };
  const drop = (label) => below.splice(below.indexOf(label), 1);
  const s = [];
  for (let j = n; j >= 1; j--) s.push(...push(coms[j - 1]));
  for (let i = 0; i < h; i++) {
    if (i < k) s.push(...num(depth(`idx${i}`)), OP.PICK);
    else { s.push(...num(depth(`idx${i}`)), OP.ROLL); drop(`idx${i}`); }
    s.push(OP.ROLL); pool -= 1; top = 1;
    s.push(...num(depth(`H${i}`)), OP.PICK, OP.HASH160, OP.EQUALVERIFY); top = 0;
    if (i < k) {
      s.push(...num(depth(`idx${i}`)), OP.ROLL); drop(`idx${i}`);
      if (i) s.push(...num(i), OP.ADD);
      s.push(OP.ROLL); pool -= 1; top = 1;
      s.push(...num(depth(`tag${i}`)), OP.ROLL, OP.RIPEMD160, OP.EQUALVERIFY); drop(`tag${i}`); top = 0;
    }
  }
  for (let i = 0; i < Math.floor(pool / 2); i++) s.push(OP.TWODROP);
  if (pool % 2) s.push(OP.DROP);
  for (let i = 0; i < h; i++) {
    s.push(OP.OVER, ...num(3), OP.PICK, OP.CHECKSIGVERIFY);
    s.push(...num(3), OP.PICK, OP.SIZE, ...num(limits[i]), OP.EQUALVERIFY, OP.OVER, OP.CHECKSIGVERIFY);
    s.push(OP.CODESEPARATOR, OP.CHECKSIGVERIFY, OP.CHECKSIGVERIFY);
  }
  s.push(...push(pub), OP.CHECKSIG);
  return Uint8Array.from(s);
}

// script.count_ops for the scripts above: every opcode above OP_16 (no CHECKMULTISIG here)
export function countOps(script) {
  let n = 0;
  for (let i = 0; i < script.length;) {
    const o = script[i];
    if (o >= 1 && o <= 75) i += 1 + o;
    else if (o === OP.PUSHDATA1) i += 2 + script[i + 1];
    else if (o === OP.PUSHDATA2) i += 3 + (script[i + 1] | (script[i + 2] << 8));
    else { if (o > 0x60) n++; i++; }
  }
  return n;
}

// PinLock(scalars, key, limits, k): the public parts, and the checks of p2wsh.Lock.check_setup
export function lockFrom(scalars, key, limits, k) {
  const openings = scalars.map((s) => der(R_OPENING, s));
  const coms = openings.map(hash160);
  const pub = secp256k1.getPublicKey(bigBytes32(key), true);
  const script = scriptOf(coms, pub, limits, k);
  const [, L] = bounds(Math.max(...limits));
  const half = (N - 1n) / 2n;
  if (!scalars.every((x) => L < x && x <= half)) throw new Error("a scalar outside L < s <= (q - 1) / 2");
  if (new Set(coms.map((c) => hex.encode(c))).size !== coms.length) throw new Error("two commitments are the same");
  const signed = scalars.flatMap((x) => [x, N - x]).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
  let minGap = signed[0] + N - signed[signed.length - 1];
  for (let i = 1; i < signed.length; i++) if (signed[i] - signed[i - 1] < minGap) minGap = signed[i] - signed[i - 1];
  if (minGap <= 2n * L) throw new Error("two acceptance windows overlap");
  if (countOps(script) > 201) throw new Error("more than 201 operations");
  return { scalars, key, limits, k, script };
}

function bigBytes32(v) {
  return hex.decode(v.toString(16).padStart(64, "0"));
}

// p2wsh.Lock.generate then PinLock: each s_j in a cell of its own, the cells in a secret order
export function generateLock(level = 80) {
  const lv = LEVELS[level];
  if (!lv) throw new Error(`level ${level} is not one PQSB builds`);
  const [limits, n, k] = lv;
  const [, L] = bounds(Math.max(...limits));
  const lo = L + 1n;
  const hi = (N - 1n) / 2n - L;
  const width = (hi - lo + 1n) / BigInt(n);
  const spread = width - 2n * L - 1n;
  if (spread < 1n << 200n) throw new Error("the cells are too narrow");
  const cells = shuffle([...Array(n).keys()]);
  const scalars = cells.map((c) => lo + BigInt(c) * width + randBelow(spread));
  const key = 1n + randBelow(N - 1n);
  return lockFrom(scalars, key, limits, k);
}

export function lockAddress(lock, network) {
  const net = network === "mainnet" ? btc.NETWORK : network === "regtest" ? { ...btc.TEST_NETWORK, bech32: "bcrt" } : btc.TEST_NETWORK;
  return btc.p2wsh({ type: "wsh", script: lock.script }, net).address;
}

// p2wsh_pins.to_json, as PQSB writes it (json.dump with indent 1, keys in this order)
export function lockJson(lock, network) {
  const d = {
    lock: "p2wsh-pins", network: PQSB_NETWORK[network], limits: lock.limits, pins: lock.k,
    scalars: lock.scalars.map((x) => x.toString(16).padStart(64, "0")), key: lock.key.toString(16).padStart(64, "0"),
    script: hex.encode(lock.script), spent_by: null,
  };
  return JSON.stringify(d, null, 1);
}

// ---------------------------------------------------------------- lock.enc (reliq/vault.py encrypt)
export const KDF = { name: "scrypt", n: 2 ** 17, r: 8, p: 1, dklen: 32 };
const aad = (vaultId, network) => new TextEncoder().encode(`reliquary|${vaultId}|${network}`);

async function aesKey(passphrase, salt, kdf) {
  const raw = await scryptAsync(new TextEncoder().encode(passphrase), salt, { N: kdf.n, r: kdf.r, p: kdf.p, dkLen: kdf.dklen });
  return crypto.subtle.importKey("raw", raw, "AES-GCM", false, ["encrypt", "decrypt"]);
}

export async function encryptLock(plaintext, passphrase, vaultId, network) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const key = await aesKey(passphrase, salt, KDF);
  const ct = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce, additionalData: aad(vaultId, network) },
    key, new TextEncoder().encode(plaintext)));
  const doc = { v: 1, cipher: "aes-256-gcm", kdf: KDF, salt: base64.encode(salt), nonce: base64.encode(nonce), ct: base64.encode(ct) };
  return JSON.stringify(doc, null, 1) + "\n";
}

export async function decryptLock(blob, passphrase, vaultId, network) {
  const doc = JSON.parse(blob);
  const key = await aesKey(passphrase, base64.decode(doc.salt), doc.kdf);
  try {
    const pt = await crypto.subtle.decrypt({ name: "AES-GCM", iv: base64.decode(doc.nonce), additionalData: aad(vaultId, network) },
      key, base64.decode(doc.ct));
    return new TextDecoder().decode(pt);
  } catch {
    throw new Error("wrong passphrase");
  }
}

// reliq's vault id: YYYYMMDD-8 hex
export function newVaultId(now = new Date()) {
  const d = now.toISOString().slice(0, 10).replace(/-/g, "");
  return `${d}-${hex.encode(crypto.getRandomValues(new Uint8Array(4)))}`;
}

// The file the buyer keeps: reliq import reads it into $RELIQ_HOME (reliq/importer.py).
export function vaultFile({ vaultId, network, address, level, meta, lockEnc }) {
  return JSON.stringify({ reliquary_vault: 1, id: vaultId, network, address, level, meta, lock_enc: lockEnc }, null, 1) + "\n";
}
