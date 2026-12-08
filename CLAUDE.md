# Reliquary

Open-source CLI that moves Bitcoin assets (inscriptions, runes, later BRC-20 and Alkanes) from ordinary addresses into quantum-safe PQSB locks and back out.

Working name: `reliquary`, command `reliq`. Owner: Winch (github.com/winchxyz).

## Where the project stands

Stage 0 passed on regtest (4 December 2026, `docs/STAGE0-RESULTS.md`). Stage 1, the MVP CLI, is built and its regtest tests pass. Since 5 December 2026 mainnet runs without a node (mempool.space + the Xverse and UniSat indexers) and the deposit is made by the user's wallet on the page (`web/` → `site/`, GitHub Pages). On 7 December 2026 the peer-to-peer market was built and tested on regtest (`reliq market`, the page's `#market` and `#buy`, Nostr relays, `docs/MARKETPLACE.md`); open on mainnet since the same day (fee 1%, min 1,000 sat). Next is the gate in `docs/PLAN.md` (ten mainnet round trips with cheap assets, an outsider repeating one from the README). `docs/SPEC-MVP.md` describes what the code does; keep the two in step.

Read before doing anything:

1. `docs/RESEARCH.md` — how PQSB works and what it forces on us
2. `docs/STAGE0.md` — the runbook for today
3. `docs/SPEC-MVP.md` — what Stage 1 builds
4. `docs/PLAN.md` — all stages and their exit gates
5. `docs/DECISIONS.md` — what is decided and what is open

## Hard rules

These exist because a mistake here loses someone's asset permanently.

1. **One lock, one deposit, one spend.** A PQSB lock is a one-time signature. Never build a second, different spend for a lock. Never send a second UTXO to a lock address. The tool must refuse both.
2. **Back up before funding.** A lock's secrets must be encrypted, written to disk, read back and checked (the address re-derived from the decrypted file) before the lock address is shown to the user.
3. **Never lose the asset to fees.** Before any spend, confirm the inscribed sat's offset inside the lock UTXO is lower than the output value after the fee. Refuse otherwise.
4. **Verify with an indexer, not by assumption.** After every deposit and every spend, ask where the asset is: ord, or the public indexers (at least one shows it where expected, none shows it elsewhere). A step is done only when they agree.
5. **Mainnet is opt-in and loud.** Default network is regtest. Mainnet needs an explicit flag and prints the "unaudited, experimental" warning every time.
6. **Never log or print secrets.** Not the lock file, not the passphrase, not decrypted temp paths.
7. **Do not vendor Espresso's code.** PQSB is MIT since commit `4fac166` (its paper and some explorer files excluded), but we still call it as an external program from a path the user provides (`PQSB_HOME`) and keep its source out of this repo. Changes we need (the marketplace's search, `docs/MARKETPLACE.md`) live in our fork, winchxyz/PQSB branch `market`; reliq still runs it as an external program. See `docs/DECISIONS.md`.

## How to work

- A stage ends only when its gate in `docs/PLAN.md` is met. Do not start the next stage early.
- Record every Stage 0 experiment in `docs/STAGE0-RESULTS.md`: command, output that matters, pass or fail. A failed experiment is a result; write it down and stop to discuss if it breaks an assumption in `docs/RESEARCH.md`.
- Facts in `docs/RESEARCH.md` marked "not tested" are assumptions. When an experiment confirms or refutes one, update that file.
- Check tool flags with `--help` before relying on them. `ord` changes between versions and the commands in these docs were written from memory of its CLI.
- Run the tests with `python3 -m unittest` (no pytest). The regtest suite needs `RELIQ_TEST_STAND` or `tests/stand.json` (git-ignored).
- The one-spend guard is our `meta.json`, never PQSB's `spent_by` (a restored backup has `spent_by: null`). Never pass PQSB's hidden `--force`.
- Prefer small, boring code. Python 3.12+, standard library where possible. One dependency is expected: `cryptography` for secret encryption.
- Tests run against regtest. Anything touching money paths gets a regtest test before it gets a mainnet run.

## Layout

```
reliq/            the package
  cli.py          argument parsing, in / out / list / market
  vault.py        vault folders, state, encrypted lock files
  pqsb.py         thin wrapper that shells out to PQSB_HOME (python3 -m qsb2 ...)
  ordx.py         ord wallet and ord server calls
  btc.py          bitcoin-cli / RPC calls, fee estimation
  checks.py       the hard rules above, as functions that raise
  addr.py         bech32/bech32m and the P2WSH address of a script (backup check)
  config.py       where the external tools are ($RELIQ_HOME/config.json)
  chain.py        the chain: bitcoin-cli (NodeChain) or mempool.space's Esplora API (EsploraChain)
  indexer.py      where an asset is: ord (OrdIndexer) or UniSat + Xverse (PublicIndexer)
  tx.py           raw transaction parsing (the public backend checks what it fetches)
  market.py       the market: listing tags, offers, check_deal (what the seller's reliq checks before signing)
  market_cli.py   reliq market sell / offers / accept / unlist / buy
  rawtx.py        whole transactions with witnesses, BIP 143 and BIP 341 sighashes, the buyer's signature check
  secp.py         secp256k1: BIP 340 Schnorr, ECDSA verify (pure Python, for Nostr and the buyer's signatures)
  nostr.py        Nostr events and a minimal WebSocket client for public relays
  importer.py     reliq import: a vault file the page made (its lock checked by PQSB itself)
tests/            test_units.py (offline), test_regtest.py (SPEC tests 1-5), test_public.py (public backend,
                  fake_public.py plays the services), test_deposit_page.py (the page's PSBT, real wallet),
                  test_page_e2e.py (the built page in Chromium), test_market.py (the market on regtest, with
                  fake_relay.py as the Nostr relay and the PQSB fork)
web/              the page: src/ (deposit.js builds the PSBT, locate.js finds the asset, api.js, wallets.js,
                  market.js + marketui.js the market, pqsblock.js a buyer's PQSB lock made in the browser,
                  ui.js, app.js), test/ (node --test), build.mjs -> site/
desktop/          the desktop app (Tauri v2): src-tauri/src/main.rs runs reliq (WSL on Windows), ui/ the screens;
                  npm run build syncs the site's style.css and fonts into ui/ first
site/             the built page, served by GitHub Pages; rebuild with npm --prefix web run build, never edit by hand
scripts/          regtest-stand.sh: a local regtest node + ord + wallet + test rune
docs/             this documentation
```

## External tools

| Tool | Used for | Notes |
|---|---|---|
| PQSB (`github.com/EspressoSystems/PQSB`, path `pqai-btc-everything/implementation-app`) | making locks, finding spends | Pin the commit you tested. Research used `944bc932` (4 Dec 2026); all suites pass at `4fac166` (7 Dec 2026). |
| PQSB fork (`github.com/winchxyz/PQSB`, branch `market`) | signing market deals (`p2wsh sign-deal`) | config key `pqsb_market_home`; reads locks made by `944bc932` and `4fac166` |
| Bitcoin Core | regtest node, broadcast | `-txindex` on regtest |
| ord | inscribing, sending assets into a lock, verifying location | run with `--index-runes` |
| mempool.space, Xverse API, UniSat open API | mainnet without a node (reliq and the page) | UniSat keyless is rate-limited and often refuses; Xverse's `/v2/address/<a>/ordinal-utxo` lists every UTXO with inscriptions and runes |

On Windows everything runs inside WSL2 (Ubuntu 24.04 or later); PQSB's build expects Linux or macOS. With an NVIDIA GPU, install the CUDA toolkit inside WSL2 as PQSB's README describes so its GPU solver builds.

## Language

Code, comments, README and docs are in English (public repo). Talk to Winch in Russian.
