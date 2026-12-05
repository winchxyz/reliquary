# Decisions

Add a dated line when something is decided or reversed. Keep the reason.

## Decided

| Date | Decision | Reason |
|---|---|---|
| 2026-12-04 | Build the migration tool first, the marketplace later | A marketplace has nothing to trade until assets are in locks |
| 2026-12-04 | The core is open source | Nobody trusts closed code to move their assets through experimental cryptography; open code gets free review |
| 2026-12-04 | Use SegWit PQSB, not Legacy | Standard P2WSH address, relayed by ordinary nodes, any wallet can deposit |
| 2026-12-04 | Call PQSB as an external program from `PQSB_HOME`; do not copy its source | Their repository has no license file |
| 2026-12-04 | Python 3.12+ | PQSB is Python with no packages; same toolchain |
| 2026-12-04 | One asset per lock | A lock is spent once |
| 2026-12-04 | Default reserve 10,000 sat | Covers about four lock-to-lock hops at 2 sat/vB; matches ord's default postage and the reference deposit |
| 2026-12-04 | Default network regtest; mainnet behind an explicit flag | The scheme is unaudited |
| 2026-12-04 | No vault product for plain BTC | Espresso and at least two others are already there |
| 2026-12-04 | Our `meta.json` is the one-spend guard, not PQSB's `spent_by`; never pass `--force` | A backup of `lock.json` taken before funding has `spent_by: null` (E5.2) |
| 2026-12-04 | Price every spend at 1,089 vB (1,077 to P2WPKH + 12) | Largest size in PQSB's `pins.py` across levels; a little overpaid fee is safer than a refused spend |
| 2026-12-04 | Count fees from the usable reserve `value - offset - 1` | The fee comes off the end of the output (E5.4) |
| 2026-12-04 | Record a spend (spend.hex, txid, state `spent-pending`) before broadcasting; resume only re-broadcasts it | A crash between building and broadcasting must never lead to a second, different spend |
| 2026-12-04 | lock.enc: scrypt (N 2^17, r 8, p 1) + AES-256-GCM, AAD = vault id and network | One dependency (`cryptography`); a file copied to another vault does not decrypt |
| 2026-12-04 | On regtest only, fall back to 1 sat/vB when the node has no fee estimate | A fresh regtest node has none; other networks still refuse without one |
| 2026-12-04 | License: Apache-2.0 (Winch) | Permissive like MIT, plus an explicit patent grant and patent-retaliation clause |
| 2026-12-04 | Destinations must be segwit addresses | Address checks stay in our own small bech32 code |

## Open

1. **License of PQSB.** No license file in `EspressoSystems/PQSB` at commit `944bc932`. Until they answer, we depend on it at arm's length and do not redistribute it. If they decline or stay silent, the alternative is to write the lock builder and search ourselves from the paper. A draft message is in `OUTREACH.md`.
2. **Name.** Working name `reliquary`, command `reliq`. Not checked for conflicts on GitHub, PyPI or with existing crypto projects. Alternatives considered: `permafrost`, `amber`.
3. **Default level for mainnet.** 80 is PQSB's default and signs in about a minute on a laptop. 87 or 88 needs a GPU. Decide after measuring in Stage 0 (E0).
4. **Who verifies on mainnet.** A local ord server is the honest answer and a heavy requirement. A public API is convenient and a trust assumption.
