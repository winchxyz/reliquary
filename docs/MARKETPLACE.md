# Marketplace

Status: built and tested on regtest (`reliq market`, the page's `#market` and `#buy`, Nostr). Inscriptions and
runes (runes since 8 December 2026), alkanes (since 8 December 2026).
Open on mainnet since 7 December 2026. The market fee is 1% of the price, at least 1,000 sat, to
`bc1pv36szn00n502s0nn5d0zjfntgs367ph7pw2s6575yvlhsf273qlsnh7dan` (`FEE_ADDRESS` in `reliq/market.py` and `web/src/market.js`).

First mainnet deal, 8 December 2026: inscription `c871…b450i524` sold for 1,000 sat from a level-80 lock into a
new level-80 lock, deal `9164a278bdf1de6d31629cd6fc56b047f9324a77a9d6b9311985724dd2c41aad` (block 979,228,
1,416 sat at 1 sat/vB, 1,390 vB). The buyer paid from Xverse's nested segwit (`3…`) payment address: Xverse signs
`SIGHASH_SINGLE` on mainnet. Not yet checked: UniSat. Found on the way: the fork needs its consensus verifier built
(`verifier/`, `cargo build --release`) to sign a mainnet deal, now checked at `market sell`; Xverse hands back
nested segwit inputs with an empty final field, which the page now finalizes; when the buyer and seller share one
`$RELIQ_HOME`, `market buy` holds its lock, so stop it (Ctrl-C) before `market accept`.

Goal: holders trade locked inscriptions and runes with each other. The asset goes from the seller's lock straight
into the buyer's new lock in one transaction. We hold nothing and run no server. Our fee is one output of that
transaction.

## Using it

The seller (the lock's owner, with reliq and the PQSB fork):

```
reliq market sell <vault> --price <sats> --payout <address>    # publishes the listing to the relays
reliq market offers <vault>                                    # every offer, checked against the chain
reliq market accept <vault> <offer id>                         # the lock signs that deal; broadcast; wait
reliq market unlist <vault>                                    # mark the listing withdrawn
```

The buyer, two ways:

- **On the page alone.** `#market` → buy. The page makes the buyer's lock in the browser (`web/src/pqsblock.js`: the
  same level-80 lock PQSB makes, secrets from `crypto.getRandomValues`), encrypts it with the buyer's passphrase exactly
  as reliq does (scrypt N=2^17, AES-256-GCM, the vault id and network as associated data), and saves it as a vault file
  (`reliquary-vault-<id>.json`). The buyer must download it before the wallet step. To move the inscription later:
  `reliq import <file>` (checks the passphrase, has PQSB rebuild the lock from its secrets and compare the script,
  re-derives the address), then `reliq market buy --resume <id>` marks the vault funded, and `reliq out` works as for
  any vault. Or the desktop app's "import a vault file".
- **With reliq.** `reliq market buy <listing id>` makes the lock in reliq and prints the page link with `lock=`.

```
reliq market buy <listing id>      # makes the buyer's new lock (backup, as for reliq in), prints the page link
reliq import <vault file>          # a lock the page made, into $RELIQ_HOME
```

On the page (`#buy?…`) the buyer checks the new lock address against the terminal, connects UniSat or Xverse, and
signs an offer. The page publishes it to the relays and waits; the buyer's reliq waits for the deal to confirm and
marks the new vault funded. Until the seller accepts, the page can withdraw the offer (it spends the buyer's two
inputs back to the wallet). `#market` lists what is for sale.

Configuration (`$RELIQ_HOME/config.json`): `pqsb_market_home` is the fork's `implementation-app` folder (default
`pqsb_home`); `market_relays` replaces the default relays; on regtest only, `market_fee_address`.

What the seller's reliq checks before the passphrase is asked (`reliq/market.py`, `check_deal`): three inputs and
five outputs in the layout below; version 2, locktime 0, no time-locked sequences; input 1 is this vault's outpoint
and unsigned; output 1 pays the price to the payout address, output 3 at least the fee to the fee address, output 4
is the 8-byte nonce; output 0 is big enough for the inscription to land in it; the buyer's two signatures are valid
`SIGHASH_SINGLE` signatures (P2TR key path, P2WPKH or P2SH-P2WPKH) over those prevouts; the buyer's inputs are
confirmed and unspent; the miner fee is at least 1 sat/vB once the lock's witness is in. Right before the lock signs
it checks the buyer's inputs again; after signing, that the signed deal is the offer with only the lock's witness and
the nonce filled in.

Tests: `tests/test_market.py` on regtest (an offer from a Core wallet; one built by `web/src/market.js`; the whole
buy page in Chromium with a stand-in wallet, with reliq's lock and with the page's own; a page-made lock imported,
bought into and spent by PQSB's solver), the `check_deal` refusals offline in `tests/test_units.py`, and
`web/test/market.test.mjs`, `web/test/pqsblock.test.mjs`.

The desktop app (`desktop/`, Tauri) is a window over reliq for the seller's side and for imports: list, sell, offers,
accept, unlist, move out, import a vault file. It runs reliq in WSL on Windows and passes the passphrase to reliq's
stdin; it needs reliq and PQSB installed as the README says.

## Why an ordinary ordinals marketplace does not work here

An ordinary marketplace has the seller pre-sign half a transaction (`SIGHASH_SINGLE|ANYONECANPAY`: my input for my
price) and publish it; any buyer completes it later. A PQSB lock cannot do that:

- **The lock's signature is one-time.** Two different signatures of one lock let an attacker forge a third. A listing
  that is signed, cancelled and signed again, or two signed listings, break the lock.
- **The lock signs `SIGHASH_ALL`.** It covers the whole transaction, so there is no half to pre-sign.
- **Signing is a search.** PQSB varies a field of the transaction until the one-time signature fits: a minute or two
  on a CPU at level 80. So the lock signs only once the final transaction is known.

So the buyer signs first, and the seller signs the lock once, last, and broadcasts at once.

## The free field

The buyer signs before the seller's search. The field the search varies must therefore be one the buyer's
signature does not cover. PQSB's P2WSH search (solver mode 4) varies `nLockTime`, and every Bitcoin signature
covers `nLockTime`. **With today's PQSB the buyer cannot sign first.**

Experiment `scripts/market_sighash_spike.py` (regtest, 2026-12-07; a plain wpkh key stands in for the lock).
The buyer signs `SIGHASH_SINGLE` (without `ANYONECANPAY`), then one field is changed, then the seller signs `ALL`:

| changed after the buyer signed | taproot buyer | wpkh buyer |
|---|---|---|
| nothing | accepted | accepted |
| nonce in an `OP_RETURN` output | **accepted** | **accepted** |
| the lock input's `nSequence` | rejected | accepted |
| `nLockTime` | rejected | rejected |
| the seller's payment amount | accepted | accepted |
| the buyer's receive output | rejected | rejected |
| the buyer's change output | rejected | rejected |
| input order (lock and payment swapped) | rejected | rejected |

What this shows:

- **A nonce in an `OP_RETURN` output is free for every buyer.** `nSequence` is free only for a segwit v0 buyer:
  BIP 341 signatures cover all sequence numbers unless `ANYONECANPAY`, and most ordinals wallets are taproot.
- **The buyer is protected.** `SIGHASH_SINGLE` without `ANYONECANPAY` covers every input (so the lock and its
  inscription can not be swapped out) and the buyer's own outputs.

## The deal transaction

```
inputs                                   outputs
0  buyer padding (~600 sat)   SINGLE  ->  0  buyer's new lock: padding + the seller's lock value (asset at offset ~600)
1  seller's lock (PQSB)       ALL         1  seller: the price
2  buyer payment              SINGLE  ->  2  buyer change
                                          3  our fee
                                          4  OP_RETURN nonce (the PQSB search varies it)
```

- The buyer's inputs 0 and 2 sign `SIGHASH_SINGLE`, which ties them to outputs 0 and 2. The asset reaches the buyer's
  new lock because the buyer's padding input sits in front of the lock input. This padding trick is the usual one
  in ordinals trades.
- Outputs 1, 3 and 4 are not covered by the buyer, so the seller and the search may set them. The buyer's cost stays
  fixed: their inputs minus their outputs.
- The seller's lock signs `ALL` last. It covers everything.

## The PQSB fork

We keep our own fork: [winchxyz/PQSB](https://github.com/winchxyz/PQSB), branch `market` (commit `88ed71a`, on top
of upstream `4fac166`). Its doc is `implementation-app/docs/deals.md`. It adds two things:

1. **The lock can be any input** (`Lock.input`).
2. **Solver mode 9 and `p2wsh sign-deal`.** Mode 9 varies the last 4 bytes of the `OP_RETURN` nonce. Each try
   rehashes the outputs into `hashOutputs` and writes it into each digest's preimage, where mode 4 writes the
   locktime.

How it was checked:

- **Solver against Python.** Every build (CPU, CPU with SHA extensions, CUDA) reports every nonce that Python's
  check takes. The witness at input 1 passes the script model. The fork's own test tier still passes: 317 ok,
  4 skipped for the missing verifier.
- **A whole deal on regtest** (`scripts/market_deal_regtest.py`, Bitcoin Core 32.1). A real level-80 lock was funded
  with 10,000 sat. A taproot buyer signed `SIGHASH_SINGLE` first. The lock signed input 1 last. The node accepted
  the deal and mined it: vsize 1,312, five outputs.
- **Speed on one RTX 4070.** Mode 9 runs about 270 million tries a second, half of mode 4. A level-80 deal is
  about 14 s expected; this one took 37 s (2.6 times the expected tries).

## Without any server

- **Listings and offers go on Nostr.** Nostr has public relays and costs nothing to run. A listing is a NIP-99
  classified (kind 30402, replaceable by its `d` tag, the lock address) signed by a key reliq keeps in
  `$RELIQ_HOME/nostr.key`: the asset, the outpoint, value, offset, level, price, payout and fee. An offer is a kind
  8580 event (ours) with an `a` tag naming the listing, signed by a throwaway key the page makes; its content is the
  deal as raw hex, the buyer's two inputs signed and the lock's input empty. Default relays: relay.damus.io, nos.lol,
  relay.primal.net, relay.nostr.band. Every event read back is checked (id and signature).
- **The page stays on GitHub Pages.** It reads relays over WebSocket, and the buyer signs with UniSat or Xverse
  (`signPsbt` with `SIGHASH_SINGLE` on inputs 0 and 2; whether Xverse honours a PSBT input's sighash is [verify]).
- **The seller signs in the terminal.** Something like `reliq market accept <offer>`: it checks the offer (the buyer's
  signatures; outputs 0 and 2 as agreed; the price and the fee present; every buyer input unspent and confirmed),
  runs the search, and broadcasts.
- **Our fee.** The page and `reliq` add the fee output. It is not enforced on chain: two people with a modified
  client can leave it out. Every P2P market has this.

## Risks

- **A lock made by the page** is only as safe as the page's JavaScript that day: the secrets are made in the tab and
  encrypted before they leave it, but whoever can change the served page (GitHub Pages, this repository) could change
  how they are made. reliq's lock never depends on the page. Buyers who want that use `reliq market buy`.

- **The buyer spends their inputs during the seller's search.** The deal transaction is then invalid. If the
  seller's broadcast already reached a node or mempool.space, that party has seen one signature of the lock.
  Mitigation: re-check the buyer's inputs right before broadcasting; on a rejection, the next spend of that lock
  goes straight to a fresh lock. Whether that window matters needs PQSB's security notes on a seen-but-unconfirmed
  signature.
- **Fake listings.** Anyone can list a lock address they do not own. It costs a buyer nothing, because only the real
  owner can complete the deal, but it is spam. Possible proof of ownership: a BIP-322 message signed by the wallet
  that funded the lock.
- **The seller must be online to accept.** Offers wait on the relays until the seller runs `reliq`.
- **A failed deal leaves a lock that has signed once.** If the buyer's inputs are spent between the check and the
  broadcast, the node refuses the deal; reliq says so and leaves the vault spent-pending. The asset is still in the
  lock, and its next spend reveals a second set of openings. Move it to a fresh lock at once (`reliq out` cannot
  yet; a recovery command is open).

## Open

1. ~~PQSB changes upstream or in a fork~~: our fork, decided 2026-12-07 (above).
2. Whether Xverse and UniSat sign `SIGHASH_SINGLE` taproot inputs through `signPsbt`; test on mainnet with a few
   hundred sats.
3. ~~The fee size and the address~~: 1% (min 1,000 sat) to the address above, 7 December 2026.
5. Recovery after a failed deal (above): a `reliq out --after-failed-deal` that moves the asset to a fresh lock.
6. Proof that a listing's seller owns the lock (BIP-322 by the funding wallet), against spam listings.
4. ~~Runes deals~~: the same layout, no runestone at all (8 December 2026). A transaction without a runestone sends
   every rune in its inputs to the first output that is not `OP_RETURN`, which is output 0, the buyer's new lock.
   The nonce output (`6a 08 …`) is not a runestone (that starts `OP_RETURN OP_13`). reliq refuses an offer with a
   runestone in any output: one could send the lock's runes elsewhere, a malformed one would burn them. A rune
   listing carries `kind=rune`, `rune`, `amount`, and `asset` = `AMOUNT:RUNE`; a listing without `kind` is an
   inscription. Tested on regtest: an offer from a Core wallet, and the buy page in Chromium with the page's own
   lock, the runes checked in the buyer's lock by ord afterwards.
7. ~~Alkanes deals~~: the same layout again (8 December 2026). alkanes-rs (v3.0, protorune
   `settle_unmatched_protocol_inputs`) sends every alkane of a transaction without a runestone to the first output
   that is not `OP_RETURN`, on mainnet from block 972,000 and on regtest from genesis; the nonce output is not a
   runestone, so it changes nothing. The runestone refusal covers protostones too (they live in a runestone). The
   buyer's padding and payment inputs would also pour their alkanes into the new lock, so the page checks both with
   UniSat's alkanes API and skips any that hold alkanes. An alkane listing carries `kind=alkane`, `alkane`
   (`BLOCK:TX`), `amount` (base units) and `asset` = `AMOUNT@BLOCK:TX`. Tested on regtest against a real indexer
   (rockshrew-mono with the alkanes wasm, minting DIESEL): `reliq market buy` and the buy page in Chromium, the
   alkanes checked in the buyer's lock afterwards.
