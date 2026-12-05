# Research: PQSB and Bitcoin assets

Written 4 December 2026. Sources: the PQSB repository at commit `944bc932` (README, `docs/security.md`, `docs/pins.md`, `docs/pqsb-app.md`, `qsb2/cli.py`, `qsb2/tx.py`), the ord runes documentation, the BRC-20 documentation, and mempool.space.

The PQSB code was first read, not run. Stage 0 (4 December 2026, regtest, PQSB commit `944bc932`, Bitcoin Core 32.1, ord 0.29.1) then ran it; results are in `STAGE0-RESULTS.md` and the facts below are updated from them. The paper itself was not read; its claims are taken from the repository's README and notes. Anything still marked "not tested" is an assumption.

## What PQSB is

A way to lock bitcoin under a hash-based one-time signature using only today's Script rules. No soft fork. Published by Espresso Systems on 4 December 2026. It follows Binohash (Robin Linus), QSB (StarkWare) and PQB (Fireblocks).

Two variants:

- **SegWit PQSB**: the lock is an ordinary P2WSH address. Any wallet can pay it. The spend fits standard relay limits, so any node relays it. **This is the one we use.**
- **Legacy PQSB**: a bare script of about 10,000 bytes. Both transactions are nonstandard and go to a miner directly. Higher security levels. Not used in the MVP.

## Facts that shape the product

| Property | Fact | Source |
|---|---|---|
| Lock address | Ordinary P2WSH | README |
| Spend shape in their tool | One input, one output, fee taken from the lock, output at least 330 sat. Confirmed: a 1,500 sat lock with a 1,200 sat fee is refused (E5.3) | `qsb2/cli.py`, `p2wsh_build_spend` |
| Spend shape the scheme allows | Any outputs and extra inputs: the search hashes input 0's BIP 143 preimage of the whole transaction. Confirmed on regtest with two outputs (destination + OP_RETURN) and with a second wallet input signed after the search (E6). Needs PQSB's modules, not its CLI | `qsb2/solver.py` `job`, `qsb2/tx.py` |
| Spend size | Measured: 1,061 vB to P2WPKH (demo), 1,073 vB to P2WSH and to Taproot (E2, E3); 1,096 vB with an extra OP_RETURN; 1,173 vB with a second P2TR input and two outputs | E0, E2, E3, E6 |
| What the signature covers | The whole transaction: all inputs, all outputs, amounts, locktime (SIGHASH_ALL, BIP 143 digest) | `qsb2/tx.py` |
| How the signer searches | Varies locktime and sequence number until the signatures come out short | `qsb2/solver.py` |
| Spends per lock | One. A second, different spend reveals more secrets | README, `docs/security.md` |
| Security levels | 64, 72, 80, 87, 88, 95 bits; default 80; "for real value choose 80 or more" | README |
| Signing time at 80 bits | Under 1 s on an RTX 5090, about 73 s on a MacBook M3 GPU, about 88 s on 4 x86 cores with SHA extensions | README |
| Signing time at 88 bits | 4 min, 5.2 hours, 6.3 hours on the same machines | README |
| Signing time measured here | RTX 4070 Laptop GPU, 598 million tries/s: level 80 about 6 s, 87 about 7 min, 88 about 26 min | E0, `p2wsh rate` |
| Secrets | `lock.json`, plaintext, mode 600. Holds N scalars `s_j` (the openings are `DER(r, s_j)`) and the ordinary key `key` | README, `qsb2/p2wsh.py` |
| One-spend guard | After writing a spend PQSB sets `spent_by` inside `lock.json` and refuses later spends; a hidden `--force` skips the check. A copy of `lock.json` from before the spend has `spent_by: null` and is not guarded | E5.2, `qsb2/cli.py` lines 177, 191, 463 |
| Solver job | Holds every secret scalar of the lock, not `key` | E7, `qsb2/solver.py` `job` |
| Networks | `main`, `test`, `signet`, `regtest` | `qsb2/tx.py` |
| Commands | `python3 -m qsb2 p2wsh new LOCK.json --level 80 --network regtest`; `python3 -m qsb2 p2wsh spend LOCK.json --outpoint TXID:VOUT --amount SATS --to ADDRESS --fee SATS --funding FUND.hex` | README, `qsb2/cli.py` |
| Refuses | A second spend of the same lock; a fee under 1 sat/vB (unless `--low-fee`) | `qsb2/cli.py` |
| Audit | None. "Nothing here has been audited." | README |

## What the protection actually is

- **While the asset sits in the lock:** the script is hidden behind the address hash. No public key is on chain. Nothing for a quantum computer to attack.
- **After the spend is broadcast, before it confirms:** the secrets of one spend are visible. Forging a different spend succeeds with chance at most 2^-80 per try at level 80.
- **The figures are classical.** `docs/security.md` says a quantum search (Grover) is not covered.
- **The attack window** is broadcast to block. The SegWit lock also ends with an ordinary ECDSA signature from a per-lock key; a quantum attacker can recover that key once the spend is visible, and must then still forge the hash-based part.
- **The authors' own caveats:** no machine-checked proof for the scripts; a mistake in a script, key generation or `lock.json` handling loses the coins for good.

Consequences:

1. Pay a fee that confirms in the next block. A spend that sits in the mempool for hours has a longer attack window.
2. Any flow that shows the spend to someone before it confirms (a sale to a counterparty) needs a level above 80. This is a Stage 4 problem.
3. Do not call the product "quantum-proof". "Hash-locked" or "quantum-resistant, experimental" is accurate.
4. The search cannot be handed to someone else with PQSB's job format: the job holds every secret scalar (E7). A rented GPU would reduce the lock to its ECDSA key.

## How each asset type fits a lock

| Asset | Into the lock | Out of the lock | Status |
|---|---|---|---|
| Inscription | Ordinary send of the inscribed sat to the lock address, with enough postage to cover the later spend fee | The single-output spend keeps every sat's offset; the fee comes off the end | Deposit confirmed on mainnet by ZK_shark's inscription (see below). **Confirmed on regtest**: wallet → lock → lock → wallet (E1–E3), and a deposit at offset 5,000 kept its offset through a spend (E5.4) |
| Rune | Ordinary rune send with the lock as destination output | A spend with no runestone moves all runes to the first non-OP_RETURN output, which is the only output | **Confirmed on regtest** (E4): 400 of a rune into a lock and out with a single-output spend, all 400 arrived. ord put the lock's output at vout 2 of the deposit, so find it by address |
| BRC-20 | Send a transfer inscription to the lock address; the balance is credited to that address | Inscribe one new transfer inscription for the whole balance to the lock address, then spend that UTXO with the lock's single spend | Mechanics from the BRC-20 docs. Whether indexers accept a P2WSH sender is **not tested** |
| Alkanes | Unknown | Unknown | Built on protorunes; transfers use protostones. Behaviour of a spend without a protostone is **not known** |

Limits that follow:

- **Runes move whole, for now.** A partial send needs a second output plus an OP_RETURN runestone. Their CLI builds one output; their signer handles more (E6). What blocks it is the license: we may only call their CLI.
- **A second deposit is stranded.** Nothing stops a second payment to a lock address, and ord does not warn (E5.1). Once the lock is spent, that UTXO cannot be spent without a second spend.
- **The usable reserve is `value - offset - 1`**, not `value`: the fee comes off the end of the output (E5.4).
- **BRC-20 leaves dust behind.** The incoming transfer inscription stays at the lock address as its own UTXO. It cannot be spent together with the new one (two signatures from one lock). It is abandoned.
- **BRC-20 moves once and whole.** One lock, one spend, so one transfer inscription.
- **The fee reserve drains per hop.** Each lock-to-lock move burns about 1,072 vB of fee from the UTXO. At 2 sat/vB a 10,000 sat reserve lasts about four hops. A lock cannot be topped up: a second deposit creates a second UTXO.

## Reference deposit on mainnet

- Reveal txid: `1edc2f5428e87b494fed5fb8e0553369b179c1eab5efaf487d20f914e75b8613`
- Inscription id: `1edc2f5428e87b494fed5fb8e0553369b179c1eab5efaf487d20f914e75b8613i0`
- Lock address: `bc1q4lf2kjrmxqfgz57y9l3fy4exl9q4ly5sdfr86y3na5zyyz9asf4q6axyld`
- State when checked on 4 December 2026: one output of 10,000 sat received, never spent.

The reveal itself was signed with an ordinary Taproot key. Protection starts at the output.

## Who else is building here

| Who | What | Bitcoin assets |
|---|---|---|
| Espresso Systems | PQSB scheme, builder, explorer; announced "Bunker Mode" accounts for wallets and custodians | Not mentioned |
| ZK_shark (OMB) | First inscription in a PQSB lock, 4 Dec; said "more solutions coming this January" | One inscription, deposit only |
| aaron_recompile | PQSB vault inside an unofficial Sparrow Wallet build, testnet4, no code released, mainnet disabled | Not mentioned |
| Fireblocks (PQB) | Research format, 1 Dec; nonstandard transactions via a miner | Not mentioned |
| Unknown author | Web vault on QSB with Xverse connect and encrypted backup | BTC only |
| StarkWare (QSB) | First quantum-safe transaction on mainnet, 26 Aug 2026 | Not mentioned |

Vaults for plain BTC are crowded. No tool for assets was found. That is the niche, and the window is short.

## Sources

- https://github.com/EspressoSystems/PQSB
- https://x.com/EspressoSys/status/2128882010231918709
- https://x.com/ZK_shark/status/2129021572308402582
- https://dev.to/aaron_recompile/pqsb-on-testnet4-a-quantum-safe-vault-inside-a-wallet-no-soft-fork-d37
- https://cointelegraph.com/news/fireblocks-signature-cuts-quantum-safe-bitcoin-computing-costs-95
- https://docs.ordinals.com/runes.html
- https://layer1.gitbook.io/layer1-foundation/protocols/brc-20/documentation
- https://alkanes-docs.vercel.app/docs/learn/background/glossary
