# Decisions

Add a dated line when something is decided or reversed. Keep the reason.

## Decided

| Date | Decision | Reason |
|---|---|---|
| 2026-12-04 | Build the migration tool first, the marketplace later | A marketplace has nothing to trade until assets are in locks |
| 2026-12-04 | The core is open source | Nobody trusts closed code to move their assets through experimental cryptography; open code gets free review |
| 2026-12-04 | Use SegWit PQSB, not Legacy | Standard P2WSH address, relayed by ordinary nodes, any wallet can deposit |
| 2026-12-04 | Call PQSB as an external program from `PQSB_HOME`; do not copy its source | Their repository had no license file (MIT since 2026-12-07, `4fac166`; we keep calling it as a program) |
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
| 2026-12-05 | Default level 80 | Signs in about 6 s on the RTX 4070 and in a minute or two on a CPU with SHA extensions (E0); 87 and 88 need a GPU |
| 2026-12-05 | Mainnet runs without a node: chain from mempool.space (Esplora API), asset location from the Xverse and UniSat indexers | Winch has no node; most holders will not run one. A local node + ord stays available (`backend`/`indexer` = `node`/`ord`) |
| 2026-12-05 | Indexer rule: at least one indexer shows the asset where expected and none shows it elsewhere | UniSat's keyless API is often rate-limited, so requiring both would block; a disagreement still stops every step |
| 2026-12-05 | The deposit is made by the user's own wallet (UniSat or Xverse) on a static page; reliq prints the link and watches the lock | The asset never has to be in an ord wallet; the page sees no secret of the lock, the wallet sees none either |
| 2026-12-05 | The page is static on GitHub Pages and talks only to the wallet, mempool.space, Xverse and UniSat | Nothing of ours to run or trust between the user and the chain |
| 2026-12-05 | ordinals.com, Hiro and Ordiscan are not used | ordinals.com sits behind a Cloudflare challenge; Hiro and Ordiscan need a key |
| 2026-12-07 | Marketplace is P2P: the deal is one transaction from the seller's lock to the buyer's new lock, our fee is one of its outputs | We hold nothing; the asset never leaves a lock |
| 2026-12-07 | In a deal the buyer signs first (`SIGHASH_SINGLE`), the seller's lock signs last, once | A one-time signature can not be pre-signed for an open listing (docs/MARKETPLACE.md) |
| 2026-12-07 | Tested PQSB commit is `4fac166` (MIT); `944bc932` stays for locks already made with it | 44 tests on regtest pass; the old checkout is not updated while a mainnet lock made with it is in use |
| 2026-12-07 | The marketplace's PQSB changes live in our fork, winchxyz/PQSB branch `market` (solver mode 9, `p2wsh sign-deal`) | Winch chose a fork over asking upstream; PQSB is MIT |
| 2026-12-07 | No servers of ours: listings and offers on public Nostr relays, the page on GitHub Pages | Winch does not want to pay for or run servers |
| 2026-12-07 | Listings are NIP-99 (kind 30402) signed by reliq's own Nostr key; offers are kind 8580 events signed by a throwaway key, content = the deal's raw hex | The seller's reliq can find offers by the listing's coordinate; a buyer needs no Nostr identity |
| 2026-12-07 | The buyer's reliq makes the new lock first (`reliq market buy`); the page only builds and signs the offer | The buyer's lock secrets never touch the page, as with deposits |
| 2026-12-08 | The page may make the buyer's lock too (`web/src/pqsblock.js`), as a vault file for `reliq import`; `reliq market buy` stays | A buyer without a terminal can buy. The lock is PQSB's own layout, checked by PQSB on import and in a regtest spend; the risk (trusting the served page) is in MARKETPLACE.md |
| 2026-12-08 | A desktop app (`desktop/`, Tauri) runs reliq rather than reimplementing it | One implementation of every check; the app only collects answers and shows output |
| 2026-12-08 | Runes sell in the same deal layout with no runestone | Without a runestone every rune goes to the first non-`OP_RETURN` output, the buyer's new lock; no second `OP_RETURN`, no PQSB change |
| 2026-12-08 | Plain bitcoin vaults (`--asset 50000sat`): the amount is the lock output, fees come out of it; not sold on the market | Holders asked to protect plain bitcoin too; selling bitcoin for bitcoin is no trade |
| 2026-12-08 | BRC-20 transfer inscriptions are refused at `reliq in` (content read from ord, or ord.xverse.app on mainnet) | Sending one to a lock is the transfer itself; the balance would sit at the lock's address, out of reach of a lock that signs once |
| 2026-12-08 | No BRC-20 balances in locks | The balance sits at the address; anyone can inscribe transfers to the lock's address and split it into pieces a one-spend lock cannot all move. No keyless indexer to watch for it either |
| 2026-12-08 | Alkanes as whole outputs (`AMOUNT@BLOCK:TX`), no protostone: one UTXO holding exactly the amount, spent with no runestone | alkanes-rs settles such a spend to output 0; no protostone code to get wrong, and the deal layout works unchanged. Splitting is the user's alkanes wallet's job |
| 2026-12-08 | reliq reads alkanes from a metashrew indexer (`metashrew_view protorunesbyoutpoint`, default sandshrew); the page from UniSat's alkanes API | The public metashrew endpoints send no CORS header on POST, so a page cannot read them; UniSat runs the same metashrew and alkanes-rs versions and answers keyless with CORS |
| 2026-12-07 | Market fee: 1% of the price (min 1,000 sat) to `bc1pv36szn00n502s0nn5d0zjfntgs367ph7pw2s6575yvlhsf273qlsnh7dan`; the market is open on mainnet | Winch gave the address; the size is the proposed default |

## Open

1. ~~License of PQSB~~: MIT since commit `4fac166` (2026-12-07). All suites (units, regtest, public, deposit page) pass against it. The marketplace's PQSB changes went into our fork (winchxyz/PQSB, branch `market`).
2. **Name.** Working name `reliquary`, command `reliq`. Not checked for conflicts on GitHub, PyPI or with existing crypto projects. Alternatives considered: `permafrost`, `amber`.
3. ~~Default level for mainnet~~: decided 2026-12-05 (80).
4. ~~Who verifies on mainnet~~: decided 2026-12-05 (public indexers under the rule above; a local ord server remains an option).
