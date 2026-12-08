# Reliquary

Move Bitcoin inscriptions, runes, alkanes and plain bitcoin into PQSB locks, and back out. Sell locked
inscriptions, runes and alkanes to each other, straight from lock to lock.

**Page: [winchxyz.github.io/reliquary](https://winchxyz.github.io/reliquary/)** · deposit with UniSat or Xverse, check a lock.

**Status: Stage 1.** Every flow passes on regtest, including the page in a real browser. Mainnet works without a node; it is new, so start with something cheap. See [`docs/PLAN.md`](docs/PLAN.md).

## Warning

This is experimental software on top of an experimental, unaudited scheme. Do not use it with anything you cannot afford to lose. A lost lock file or passphrase means a lost asset, permanently.

## What it does

A [PQSB](https://github.com/EspressoSystems/PQSB) lock is an ordinary P2WSH address whose coins can only be spent with a hash-based one-time signature. No public key is on chain while the asset sits there.

Reliquary handles the parts PQSB does not: which sat or rune balance is in the lock, how much fee reserve it needs, whether the asset survives the spend, where it is afterwards, and keeping the lock's secrets encrypted and backed up.

```
reliq in   --asset <inscription id | AMOUNT:RUNE | AMOUNT@BLOCK:TX | 50000sat> [--reserve 10000] [--level 80]
reliq out  <vault> --to <address | new-lock>                                        # lock -> address or next lock
reliq list [--check]                                                                # what is where
```

## What it does not do

- It does not make Bitcoin quantum-proof. PQSB's forgery bounds are classical and cover the window between broadcast and confirmation.
- It does not hold your secrets. They stay on your machine, encrypted with your passphrase.
- It does not include PQSB. You install that yourself; Reliquary calls it.

## Limits you should know

- One lock holds one asset and is spent once. Every move goes to a new lock or a normal address.
- Never send anything to a lock address yourself. A second payment to a lock is stranded for good: the lock can sign only one spend.
- Runes move as a whole: whatever runes are in the lock go out together.
- Each move pays about 1,089 vB of fee out of the lock's own output. A 10,000 sat reserve pays for about eight moves at 1 sat/vB, four at 2 sat/vB.
- Destinations must be segwit addresses (`bc1q…`, `bc1p…`).
- Plain bitcoin (`--asset 50000sat` or `0.0005btc`): the amount is the lock output itself, and each move's fee comes
  out of it. It cannot be sold on the market (bitcoin for bitcoin is no trade).
- BRC-20 transfer inscriptions are refused. Sending one to a lock is itself the transfer: the balance would go to
  the lock's address and the inscription would be left empty, and a lock that signs once cannot send that balance
  on. Other BRC-20 inscriptions (deploy, mint, spent transfers) carry no balance and move like any inscription.
- Alkanes (`--asset 5000000000@2:0`: the amount in base units, then the alkane id) move as whole outputs, never
  split: the deposit spends one UTXO that holds exactly that amount of that alkane and nothing else, with no
  runestone, so alkanes-rs sends all of it to the first output, the lock (on mainnet from block 972,000). Split your
  alkanes to the amount in your alkanes wallet first. ord's wallet does not know alkanes, so the deposit is always
  from your own wallet (the page, or any wallet that spends that one UTXO to the lock with no `OP_RETURN`). reliq
  reads a metashrew alkanes indexer (`alkanes_url`; default the public sandshrew endpoint), the page UniSat's
  alkanes API.
- BRC-20 balances are not supported, only BRC-20 inscriptions that carry none. A BRC-20 balance belongs to an
  address, not to an output: anyone can inscribe transfer inscriptions to a lock's address (the indexers only check
  who receives them) and split its balance into many pieces, while a lock signs one spend, so all but one would be
  stranded.

## Install

Everything runs on Linux or macOS (on Windows, inside WSL2).

1. Python 3.12+, then `pip install .` in this folder (gives you the `reliq` command; or use `python3 -m reliq` after `pip install cryptography`).
2. PQSB from [Espresso Systems](https://github.com/EspressoSystems/PQSB), with its solver built (`solver/build.sh`; see their README). Tested at commits `944bc932` and `4fac166`. Point `PQSB_HOME` at its `pqai-btc-everything/implementation-app` folder, or set `pqsb_home` in the config.
3. For mainnet that is all: reliq reads [mempool.space](https://mempool.space) and the Xverse and UniSat indexers, and your own wallet makes the deposit on the page.
4. Optional: your own Bitcoin Core (`-txindex`) and `ord` (`--index-runes`), with `"backend": "node", "indexer": "ord"` in `~/.reliquary/config.json`. regtest always uses them. See [`reliq/config.py`](reliq/config.py) for every key.

## A round trip on mainnet

```
export PQSB_HOME=~/PQSB/pqai-btc-everything/implementation-app
reliq in --asset <inscription id | AMOUNT:RUNE> --network mainnet --mainnet-i-understand
```

1. Choose a passphrase (twice). reliq makes the lock and writes `lock.enc`.
2. Copy `lock.enc` off the machine; type `copied`.
3. reliq prints the lock address and a link to the page. Open it, check the address matches the terminal, connect UniSat or Xverse, review, sign.
4. reliq waits for the confirmation and checks with the indexers that the asset is in the lock. The vault is `funded`.

Later:

```
reliq out <vault> --to <bc1q… | bc1p…> --mainnet-i-understand      # back to a wallet
reliq out <vault> --to new-lock --mainnet-i-understand              # into a fresh lock
reliq list --check
```

Keep `~/.reliquary` (it holds `lock.enc` and the vault state) and the passphrase. Either one alone is not enough to take the asset; both together are.

## A round trip on regtest

```
export BITCOIN_BIN=~/opt/bitcoin-32.1/bin ORD=~/opt/ord/ord PQSB_HOME=~/pqsb/pqai-btc-everything/implementation-app
scripts/regtest-stand.sh up                      # node, ord server, wallet, a test rune; writes ~/.reliquary-stand/config.json
export RELIQ_HOME=~/.reliquary-regtest
mkdir -p $RELIQ_HOME && cp ~/.reliquary-stand/config.json $RELIQ_HOME/

python3 -m reliq in --asset 100:RELIQUARYTESTRUNE --level 64
python3 -m reliq out <vault> --to new-lock       # into a second lock
python3 -m reliq out <next vault> --to <a wallet address>
python3 -m reliq list --check
```

`reliq in` asks for a passphrase twice, makes the lock, encrypts it to `lock.enc`, checks the encrypted copy (decrypted bytes match, address re-derived), and asks you to copy `lock.enc` off the machine before it sends anything. `reliq out` asks for the passphrase, checks the fee leaves the asset intact, has PQSB sign, records the spend, then broadcasts it. Every step is confirmed against ord.

If anything is interrupted: `reliq in --resume <vault>` finishes a deposit, and `reliq out <vault>` re-broadcasts a spend already built. Neither ever builds a second spend or sends a second deposit.

Mainnet needs `--mainnet-i-understand` on every command.

## Tests

```
python3 -m unittest tests.test_units                                   # offline
npm --prefix web install && npm --prefix web test                      # the page's logic, offline
export RELIQ_TEST_STAND=~/.reliquary-stand/config.json                  # a regtest stand (scripts/regtest-stand.sh)
python3 -m unittest tests.test_regtest tests.test_public tests.test_deposit_page -v
npm --prefix web run build                                             # site/, then the page in Chromium:
PLAYWRIGHT_CORE=/path/to/playwright-core/index.mjs python3 -m unittest tests.test_page_e2e -v
RELIQ_LIVE=1 python3 -m unittest tests.test_public.Live -v              # read-only checks against the real services
```

The alkanes tests need an alkanes indexer on the stand, else they are skipped: build
[alkanes-rs](https://github.com/kungfuflex/alkanes-rs) v3.0.0-rc.4 with
`cargo build --release --target wasm32-unknown-unknown --features regtest -p alkanes` and
[metashrew](https://github.com/kungfuflex/metashrew) v9.1.0-rc.6's `rockshrew-mono` (both need `clang` and `protoc`;
rockshrew also OpenSSL headers), run it from block 0:

```
rockshrew-mono --daemon-rpc-url http://127.0.0.1:<rpc port> --auth "$(cat <datadir>/regtest/.cookie)" --db-path <dir> --indexer alkanes.wasm --start-block 0 --host 127.0.0.1 --port 8790
```

and add `"alkanes_url": "http://127.0.0.1:8790"` to the stand config's `regtest` section. The tests mint DIESEL
(`tests/alkanes_stand.py`).

## The page

`web/` holds the source, `site/` the built page that GitHub Pages serves. `npm --prefix web run build` rebuilds it. The page talks only to your wallet, mempool.space, Xverse and UniSat (inscriptions, runes and alkanes); it never sees the lock's secrets.

## The market

Locked inscriptions, runes and alkanes can be sold peer to peer: the asset moves from the seller's lock straight into a new lock
of the buyer's in one transaction that also pays the seller. Listings and offers sit on public Nostr relays; there is
no server. `reliq market sell / offers / accept / unlist / buy`, and the page's `#market` and `#buy`. It needs the
winchxyz fork of PQSB (`pqsb_market_home`). The market fee is 1% of the price, at least 1,000 sat, paid by the buyer. See [`docs/MARKETPLACE.md`](docs/MARKETPLACE.md).

A buyer needs no terminal: on [`#market`](https://winchxyz.github.io/reliquary/#market) the page makes the buyer's lock
in the browser and saves it as an encrypted vault file. `reliq import <file>` takes it in later.

## The desktop app

`desktop/` is a window over reliq: your vaults with their inscriptions, sell, offers, accept, unlist, move out, and
import a vault file from the page. It runs reliq (in WSL on Windows), so reliq and PQSB must be installed as above.
Installers are on the [releases page](https://github.com/winchxyz/reliquary/releases). Build it yourself with
`npm --prefix desktop install` and `npm --prefix desktop run build`.

## Docs

- [`docs/RESEARCH.md`](docs/RESEARCH.md) — how PQSB works and what follows from it
- [`docs/STAGE0-RESULTS.md`](docs/STAGE0-RESULTS.md) — the regtest proof
- [`docs/SPEC-MVP.md`](docs/SPEC-MVP.md) — the first release, step by step
- [`docs/PLAN.md`](docs/PLAN.md) — stages, gates, risks
- [`docs/DECISIONS.md`](docs/DECISIONS.md) — decided and open
- [`docs/MARKETPLACE.md`](docs/MARKETPLACE.md) — the peer-to-peer market

## Credits

PQSB is by Espresso Systems, building on Binohash (Robin Linus), QSB (Avihu Levy, StarkWare) and PQB (Oren Yomtov, Fireblocks). The first inscription in a PQSB lock was made by ZK_shark on 4 December 2026.

## License

Apache License 2.0, see [`LICENSE`](LICENSE). This covers Reliquary only; PQSB is not part of this repository (on its license, see `docs/DECISIONS.md`).
