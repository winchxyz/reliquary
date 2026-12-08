// What the buy page does to make a buyer's lock, from the command line, for tests/test_market.py:
// node web/test/make-vault.mjs OUT.json NETWORK LEVEL ASSET_JSON BUY_JSON   (the passphrase on stdin)
import { readFileSync, writeFileSync } from "node:fs";
import { generateLock, lockAddress, lockJson, encryptLock, newVaultId, vaultFile } from "../src/pqsblock.js";

const [out, network, level, asset, buy] = process.argv.slice(2);
const passphrase = readFileSync(0, "utf8").split(/\r?\n/)[0];
const lock = generateLock(Number(level));
const vaultId = newVaultId();
const address = lockAddress(lock, network);
const lockEnc = await encryptLock(lockJson(lock, network), passphrase, vaultId, network);
const meta = { asset: JSON.parse(asset), reserve: 0, level: Number(level), deposit: "deal", buy: JSON.parse(buy) };
writeFileSync(out, vaultFile({ vaultId, network, address, level: Number(level), meta, lockEnc }));
console.log(JSON.stringify({ id: vaultId, address }));
