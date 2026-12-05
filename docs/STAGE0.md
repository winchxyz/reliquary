# Stage 0: prove it on regtest

Goal: move one inscription and one rune into a PQSB lock, from that lock to a second lock, and back to an ordinary address, with ord confirming the asset's location after every step.

Gate: experiments E1 to E4 pass. Target: one day.

Write results to `docs/STAGE0-RESULTS.md` as you go: the command, the output that matters, pass or fail.

The `ord` and `bitcoin-cli` commands below were written from memory. Check each with `--help` on the installed version before running it and correct this file if a flag differs.

## Setup

1. **Environment.** Linux or macOS. On Windows use WSL2 with Ubuntu 24.04 or later.
2. **Packages.** Python 3.12+, git, a C compiler (`sudo apt install git build-essential`), Rust via rustup.
3. **Bitcoin Core.** Install a current release. Note the folder that holds `bitcoind`; PQSB wants it in `BITCOIN_BIN`.
4. **ord.** Install a current release.
5. **PQSB.** Clone outside this repo and build:

   ```sh
   git clone https://github.com/EspressoSystems/PQSB.git ~/pqsb
   cd ~/pqsb && git log -1 --format=%H        # record this commit in the results file
   cd pqai-btc-everything/implementation-app
   solver/build.sh
   (cd verifier && cargo build --release)
   export PQSB_HOME=$PWD
   ```

   With an NVIDIA GPU, install the CUDA toolkit first (PQSB README, "With an NVIDIA GPU") so `solver/build.sh` also builds the GPU solver.

## E0. PQSB builds and its own tests pass

```sh
cd $PQSB_HOME
python3 tests/run.py
python3 tests/pins.py
export BITCOIN_BIN=/path/to/bitcoin/bin
python3 -m qsb2 p2wsh demo --level 64 --real
python3 -m qsb2 p2wsh rate
```

Pass: both test scripts report 0 failed; the demo funds, spends and mines a lock on its own regtest node. Record the rate and the expected signing time per level on this machine.

Stop here if E0 fails. Nothing else is meaningful until it passes.

## Regtest node and ord

```sh
bitcoind -regtest -txindex -fallbackfee=0.0001 -daemon
ord --regtest --index-runes server &          # leave running; note its HTTP port
ord --regtest wallet create
ADDR=$(ord --regtest wallet receive | python3 -c 'import sys,json; print(json.load(sys.stdin)["addresses"][0])')
bitcoin-cli -regtest generatetoaddress 101 "$ADDR"
```

ord answers JSON when asked with `Accept: application/json`:

```sh
curl -s -H 'Accept: application/json' http://127.0.0.1:<port>/inscription/<id>
curl -s -H 'Accept: application/json' http://127.0.0.1:<port>/output/<txid>:<vout>
```

## E1. Inscription into a lock

```sh
echo 'reliquary stage 0' > note.txt
ord --regtest wallet inscribe --fee-rate 1 --file note.txt     # record the inscription id
bitcoin-cli -regtest generatetoaddress 1 "$ADDR"

mkdir -p ~/s0/lock1 && cd ~/s0/lock1
(cd $PQSB_HOME && python3 -m qsb2 p2wsh new ~/s0/lock1/lock.json --level 64 --network regtest)   # prints the lock address
ord --regtest wallet send --fee-rate 1 --postage 10000sat <LOCK1_ADDRESS> <INSCRIPTION_ID>
bitcoin-cli -regtest generatetoaddress 1 "$ADDR"
```

Pass:

- ord's `/inscription/<id>` reports the lock address.
- The output holding it has value 10,000 sat and the inscription's offset in that output is 0.

Record the funding txid, vout and the raw funding transaction (`bitcoin-cli -regtest getrawtransaction <txid>` into `fund.hex`).

## E2. Lock to lock

```sh
mkdir -p ~/s0/lock2
(cd $PQSB_HOME && python3 -m qsb2 p2wsh new ~/s0/lock2/lock.json --level 64 --network regtest)
(cd $PQSB_HOME && python3 -m qsb2 p2wsh spend ~/s0/lock1/lock.json \
   --outpoint <FUND_TXID>:<VOUT> --amount 10000 --to <LOCK2_ADDRESS> --fee 1100 --funding ~/s0/lock1/fund.hex)
bitcoin-cli -regtest sendrawtransaction $(cat ~/s0/lock1/lock.spend.hex)
bitcoin-cli -regtest generatetoaddress 1 "$ADDR"
```

Pass:

- The spend is accepted by the mempool under default relay rules (`testmempoolaccept` first).
- ord reports the inscription at the second lock's address, offset 0, value 8,900 sat.

Record the spend's vsize and the time the solver took.

## E3. Lock back to an ordinary address

Spend lock2 to a fresh `ord --regtest wallet receive` address the same way.

Pass: `ord --regtest wallet inscriptions` lists the inscription again.

**E1 to E3 passing is the core proof.** If any fails, stop and write up why before going on.

## E4. Rune through a lock

1. Etch a rune on regtest with `ord --regtest wallet batch` and an etching in the batch file. Etching needs a commit that matures over several blocks, and regtest enforces a minimum name length, so use a name of 13 or more letters. Mine blocks until the etching confirms.
2. Make lock3. Send part of the rune balance to it: `ord --regtest wallet send --fee-rate 1 --postage 10000sat <LOCK3_ADDRESS> <AMOUNT>:<RUNE_NAME>`.
3. Check `/output/<txid>:<vout>` shows the rune balance on the lock output.
4. Spend lock3 to a wallet address with the plain single-output spend. No runestone.
5. Check the rune balance arrived at the destination output in full.

Pass: step 3 and step 5 both show the full amount. This confirms the "no runestone, single output" assumption in `RESEARCH.md`.

## E5. The failure cases

Run each and record exactly what happens. These become the tool's refusals.

1. Send a second UTXO to an already funded lock address. What does ord show? Confirm PQSB can still spend the first. Do not try to spend both.
2. Run `p2wsh spend` a second time on a spent lock with a different destination. Expect PQSB to refuse.
3. Spend with a fee that leaves less than 330 sat. Expect PQSB to refuse.
4. Make a deposit where the inscription is not at offset 0 of the lock output (for example a larger UTXO with the inscribed sat in the middle). Work out what a spend would do to it. Do not broadcast if it would burn the inscription; just document the arithmetic.

## E6. Can the spend carry more than one output?

Read `qsb2/cli.py` (`p2wsh_build_spend`), `qsb2/p2wsh_pins.py` (`try_tx`, `witness`) and `qsb2/solver.py` (the job format).

Answer in the results file:

1. Does the search take an arbitrary transaction object, or does the solver's job format assume one input and one output?
2. If arbitrary: build a two-output spend (destination plus an OP_RETURN) in a scratch script that imports their modules, at test limits with the Python search, and check it against their verifier and on regtest.
3. Same question for a second input signed by an ordinary key after the search.

This decides how hard partial rune sends (Stage 3) and sales (Stage 4) will be. It does not block Stage 1.

## E7. Can the search be outsourced without the secrets?

Read `qsb2/solver.py`. The job file sent to the solver holds transaction preimages and "the openings' scalars". Work out whether a party holding only the job file could spend the lock or learn anything that helps a forger. Write the answer down; it decides whether "signing on a rented GPU" can ever be a service.

## Results template

```
# Stage 0 results

PQSB commit:
Bitcoin Core version:
ord version:
Machine:

## E0
command:
result:
pass/fail:
notes:
```

## When Stage 0 is done

Update `RESEARCH.md`: change every "not tested" that was tested. Then start `SPEC-MVP.md`.
