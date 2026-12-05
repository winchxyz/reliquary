# Reliquary

Move Bitcoin inscriptions and runes into quantum-resistant PQSB locks, and back out.

**Status: Stage 1 (MVP CLI), regtest only so far.** The five regtest tests pass; no mainnet round trip has been made yet. See [`docs/PLAN.md`](docs/PLAN.md).

## Warning

This is experimental software on top of an experimental, unaudited scheme. Do not use it with anything you cannot afford to lose. A lost lock file or passphrase means a lost asset, permanently.

## What it does

A [PQSB](https://github.com/EspressoSystems/PQSB) lock is an ordinary P2WSH address whose coins can only be spent with a hash-based one-time signature. No public key is on chain while the asset sits there.

Reliquary handles the parts PQSB does not: which sat or rune balance is in the lock, how much fee reserve it needs, whether the asset survives the spend, where it is afterwards, and keeping the lock's secrets encrypted and backed up.

```
reliq in   --asset <inscription id | AMOUNT:RUNE> [--reserve 10000] [--level 80]   # asset -> new lock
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
- BRC-20 and Alkanes are not supported yet.

## Install

Everything runs on Linux or macOS (on Windows, inside WSL2).

1. Python 3.12+ and `pip install cryptography` (or `pip install .` in this folder, which also gives you the `reliq` command; otherwise use `python3 -m reliq`).
2. Bitcoin Core with `-txindex`, and `ord` with `--index-runes`, its server running, and an ord wallet holding the asset.
3. PQSB from [Espresso Systems](https://github.com/EspressoSystems/PQSB), with its solver built (`solver/build.sh`). Tested at commit `944bc932`.
4. A config file at `~/.reliquary/config.json` (or `$RELIQ_HOME/config.json`) that says where those are. See [`reliq/config.py`](reliq/config.py) for every key; `scripts/regtest-stand.sh` writes one for a local regtest stand.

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
RELIQ_TEST_STAND=~/.reliquary-stand/config.json python3 -m unittest tests.test_regtest -v
```

## Docs

- [`docs/RESEARCH.md`](docs/RESEARCH.md) — how PQSB works and what follows from it
- [`docs/STAGE0-RESULTS.md`](docs/STAGE0-RESULTS.md) — the regtest proof
- [`docs/SPEC-MVP.md`](docs/SPEC-MVP.md) — the first release, step by step
- [`docs/PLAN.md`](docs/PLAN.md) — stages, gates, risks
- [`docs/DECISIONS.md`](docs/DECISIONS.md) — decided and open

## Credits

PQSB is by Espresso Systems, building on Binohash (Robin Linus), QSB (Avihu Levy, StarkWare) and PQB (Oren Yomtov, Fireblocks). The first inscription in a PQSB lock was made by ZK_shark on 4 December 2026.

## License

Apache License 2.0, see [`LICENSE`](LICENSE). This covers Reliquary only; PQSB is not part of this repository (on its license, see `docs/DECISIONS.md`).
