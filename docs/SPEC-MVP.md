# Stage 1 spec: the MVP

A terminal tool with three commands. It moves one inscription or one rune balance into a PQSB lock and out again, safely enough for cheap assets on mainnet.

Start this only after Stage 0's gate is met. Where Stage 0 results contradict this file, the results win; fix the spec first. This file was corrected from `STAGE0-RESULTS.md` on 4 December 2026 (E4, E5.1, E5.2, E5.4, the `pins.py` figures).

## Scope

In:

- Inscriptions and runes
- One asset per lock
- regtest, signet, mainnet
- Encrypted lock files with a verified backup
- Verification of every step against ord

Out (later stages): any UI, BRC-20, Alkanes, partial rune sends, several assets in one lock, batch moves, sales.

## Fee and size figures

- A spend's vsize is 1,060 to 1,077 vB to P2WPKH depending on level, 12 more to P2WSH or Taproot (`tests/pins.py`, E0, E2, E3). Reliquary prices every spend at the upper bound, **1,089 vB**: `fee = ceil(rate × 1089)`.
- The output must stay at least 330 sat (PQSB refuses below that, E5.3).
- The fee comes off the end of the single output, so an inscribed sat survives while `offset < value - fee`. The **usable reserve** of a lock is `value - offset - 1` (E5.4). Hops left are counted from it: each hop costs `fee`, and the output after the last hop must still be at least 330 sat.

## Commands

### `reliq in`

Creates a lock and moves an asset into it.

```
reliq in --asset <INSCRIPTION_ID | AMOUNT:RUNE> [--reserve 10000] [--level 80] [--network regtest] [--fee-rate auto]
reliq in --resume <VAULT_ID>
```

Steps, in order:

1. Create a vault folder with a new id.
2. Ask for a passphrase twice.
3. Call PQSB to make the lock (`p2wsh new`) into a temporary file. Read the address from its `fund once: <address>` line.
4. Encrypt the lock file with the passphrase and write `lock.enc`.
5. **Verify the backup:** decrypt `lock.enc` and compare it with PQSB's plaintext byte for byte; derive the P2WSH address from the decrypted file's `script` field (sha256, segwit v0 bech32, hrp `bc`/`tb`/`bcrt`) and compare it with the address PQSB printed. Abort on any mismatch. Remove the plaintext.
6. Tell the user to copy `lock.enc` somewhere else and confirm they did. Do not continue without the confirmation.
7. Show the lock address, the reserve, and how many lock-to-lock hops the reserve pays for at the current fee rate.
8. Check the lock address holds nothing yet (`scantxoutset`). Send the asset: call `ord wallet send --postage <reserve>sat` to the lock address. Record the funding txid at once.
9. Find the lock's output in the funding transaction **by address**, not by index (ord put it at vout 2 in E4). Wait for confirmation. Ask ord where the asset is. Record outpoint, value, offset and the raw funding transaction. Warn if the inscription's offset is not 0.
10. Mark the vault `funded`. Print the result.

`--resume` finishes steps 9 and 10 for a vault whose funding txid is recorded, for example after a crash right after the send. It never sends again.

Refuse when:

- `--reserve` is below the cost of one spend at the current next-block fee rate plus 330 sat.
- The asset is not in the ord wallet.
- The lock address already holds a UTXO, or a funding txid is already recorded.
- Network is mainnet and `--mainnet-i-understand` is absent.

### `reliq out`

Spends a lock to an ordinary address or to a new lock.

```
reliq out <VAULT_ID> --to <ADDRESS | new-lock> [--fee-rate auto] [--allow-slow]
```

Steps:

1. Load the vault. It must be `funded`, with no spend recorded. If it is `spent-pending`, only the recorded `spend.hex` is broadcast again (resume); nothing new is built.
2. Re-check with ord and the node: the UTXO is unspent, the asset is still in it, and it is the **only** UTXO at the lock address (`scantxoutset`). If there are others, warn that they will be stranded after this spend (E5.1) and ask for confirmation.
3. If `--to new-lock`: run steps 1 to 7 of `reliq in` for a new vault and use its address.
4. Pick the fee: next-block rate from the node, times 1,089 vB.
5. **Asset safety check.** `value - fee` must be at least 330, and for an inscription its offset must be lower than `value - fee`. Abort otherwise.
6. Decrypt the lock file to a temporary location. Refuse if the decrypted file's `spent_by` is set while our vault records no spend. Call PQSB `p2wsh spend` (never with `--force`).
7. Check the built transaction with `decoderawtransaction`: one input, our outpoint; one output, to the destination, of `value - fee`.
8. PQSB has written `spent_by` into the temporary `lock.json`. Re-encrypt `lock.enc` from it, then record `spend.hex`, the spend txid and the destination and mark the vault `spent-pending` (one atomic `meta.json` write). Remove the plaintext whatever the outcome.
9. Run `testmempoolaccept`. Broadcast.
10. Wait for confirmation. Ask ord where the asset is. Mark `spent`.
11. If the destination was a new lock, mark that vault `funded` with the new outpoint.

**The one-spend guard is our `meta.json`, not PQSB.** PQSB guards itself with `spent_by` inside `lock.json`, but a backup taken before funding has `spent_by: null` (E5.2). Reliquary refuses to build a spend whenever its vault has a spend recorded, whatever the lock file says.

Refuse when:

- The vault is not `funded`, or a spend is already recorded. PQSB would not stop a restored backup; we refuse first and say why.
- The fee would leave the asset in the fee, or the output under 330 sat.
- The fee rate is below the node's next-block estimate, unless `--allow-slow` is given. The warning says a slow confirmation lengthens the forgery window.
- Network is mainnet and `--mainnet-i-understand` is absent.

### `reliq list`

```
reliq list [--check] [--network regtest]
```

Shows each vault: id, network, level, asset, address, state, value, offset, hops left from the usable reserve at the current fee rate. `--check` re-queries ord and the node and flags any vault whose recorded state disagrees with the chain, and any lock address that holds more than the recorded UTXO (`scantxoutset`).

## Vault folder

```
$RELIQ_HOME/<network>/<vault-id>/      ($RELIQ_HOME defaults to ~/.reliquary)
  lock.enc        encrypted PQSB lock file
  meta.json       no secrets: address, level, network, asset, state, outpoint, value, offset, txids, PQSB commit
  fund.hex        raw funding transaction
  spend.hex       raw spend, once built
```

States: `created` → `backed-up` → `funding` → `funded` → `spent-pending` → `spent`.

`meta.json` is rewritten atomically (write a temp file, then rename). State changes are written before the action they describe is irreversible: record the spend before broadcasting it, record the funding txid as soon as ord returns it.

## Encryption

- Key from the passphrase with scrypt (N = 2^17, r = 8, p = 1), random 16-byte salt.
- AES-256-GCM, random 12-byte nonce, the vault id and network as associated data.
- File format: one JSON object (version, KDF parameters, salt, nonce, ciphertext; binary fields base64).
- Library: `cryptography`.
- Plaintext lock files exist only in `$RELIQ_HOME/tmp/<random>/`, created with mode 700 and removed in a `finally` block. Every run wipes leftovers there first, which covers a killed process.

PQSB writes and reads `lock.json` as plaintext, so a plaintext window is unavoidable while their command runs. Keep it as short as the command.

## Wrapping PQSB

`pqsb.py` shells out to `python3 -m qsb2 ...` inside `$PQSB_HOME`. It does not import their modules.

- `new_lock(path, level, network) -> address`
- `spend(lock_path, outpoint, amount, to, fee, funding_hex_path) -> raw_tx_hex`
- `version() -> commit hash` (recorded in `meta.json`)

Parse their output defensively. If the format is not what we expect, fail closed. PQSB's output contains the temporary path; never show it unscrubbed.

## Verifying with ord

`ordx.py` talks to a local `ord server` over HTTP with `Accept: application/json`.

- `inscription_location(id) -> (outpoint, offset, address, value)`
- `output_runes(outpoint) -> {rune: amount}`
- `wallet_has(asset) -> bool`
- `send(asset, address, postage, fee_rate) -> txid`

On mainnet the user points the tool at their own ord server. A public-API fallback is a Stage 2 item.

## Tests

All on regtest, driven end to end:

1. Inscription: wallet → lock → lock → wallet. Location and offset checked at each step.
2. Rune: wallet → lock → wallet. Balance checked at each step.
3. Each refusal listed above triggers and leaves the vault state unchanged.
4. Kill the process between "spend built" and "broadcast"; restart; the tool resumes with the same transaction and never builds a second one.
5. Wrong passphrase leaves no plaintext behind.

## Done means

- The five tests pass on regtest.
- Ten round trips on mainnet with cheap assets, none lost.
- Someone other than the author completes a round trip from the README alone.
