// The browser's PQSB lock (src/pqsblock.js). tests/test_market.py has PQSB itself rebuild these locks and spend one;
// here: the layout, the setup rules, and the lock.enc round trip.
import test from "node:test";
import assert from "node:assert/strict";
import { generateLock, lockFrom, lockAddress, lockJson, encryptLock, decryptLock, countOps, bounds, N, LEVELS,
  newVaultId, vaultFile } from "../src/pqsblock.js";

test("a level-80 lock: PQSB's layout, 201 operations, one P2WSH address", () => {
  const L = generateLock(80);
  assert.deepEqual([L.limits, L.scalars.length, L.k], LEVELS[80]);
  assert.equal(countOps(L.script), 201);
  assert.equal(L.script.length, 1985);
  assert.match(lockAddress(L, "mainnet"), /^bc1q[0-9a-z]{58}$/);
  const d = JSON.parse(lockJson(L, "mainnet"));
  assert.deepEqual(Object.keys(d), ["lock", "network", "limits", "pins", "scalars", "key", "script", "spent_by"]);
  assert.equal(d.network, "main");
});

test("two locks never share a secret", () => {
  const a = generateLock(80);
  const b = generateLock(80);
  assert.notEqual(a.key, b.key);
  assert.equal(new Set([...a.scalars, ...b.scalars].map(String)).size, a.scalars.length * 2);
});

test("the setup rules refuse bad secrets", () => {
  const L = generateLock(80);
  const [, lim] = bounds(59);
  const bad = [...L.scalars];
  bad[1] = bad[0] + 1n;                                       // two windows overlap
  assert.throws(() => lockFrom(bad, L.key, L.limits, L.k), /overlap/);
  const small = [...L.scalars];
  small[0] = lim;                                             // at or under L
  assert.throws(() => lockFrom(small, L.key, L.limits, L.k), /outside/);
  const high = [...L.scalars];
  high[0] = (N - 1n) / 2n + 1n;
  assert.throws(() => lockFrom(high, L.key, L.limits, L.k), /outside/);
});

test("lock.enc: reliq's format, opens only with the passphrase, vault and network", async () => {
  const L = generateLock(80);
  const plain = lockJson(L, "mainnet");
  const id = newVaultId();
  const enc = await encryptLock(plain, "a long passphrase", id, "mainnet");
  const doc = JSON.parse(enc);
  assert.deepEqual(doc.kdf, { name: "scrypt", n: 131072, r: 8, p: 1, dklen: 32 });
  assert.equal(doc.cipher, "aes-256-gcm");
  assert.equal(await decryptLock(enc, "a long passphrase", id, "mainnet"), plain);
  await assert.rejects(decryptLock(enc, "another passphrase", id, "mainnet"), /wrong passphrase/);
  await assert.rejects(decryptLock(enc, "a long passphrase", "20260101-00000000", "mainnet"), /wrong passphrase/);
  await assert.rejects(decryptLock(enc, "a long passphrase", id, "regtest"), /wrong passphrase/);
  const f = JSON.parse(vaultFile({ vaultId: id, network: "mainnet", address: lockAddress(L, "mainnet"), level: 80, meta: {}, lockEnc: enc }));
  assert.equal(f.reliquary_vault, 1);
  assert.match(f.id, /^\d{8}-[0-9a-f]{8}$/);
});
