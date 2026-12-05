# Stage 0 results

PQSB commit: `944bc932151ea61bfd4774b6855a36a2b96b62bb` (Fri Dec 4 15:38:30 2026 +0100), cloned to `~/pqsb`
Bitcoin Core version: v32.1.0, `~/opt/bitcoin-32.1/bin` (tarball checked against bitcoincore.org `SHA256SUMS`; the GPG signatures on that file were not checked)
ord version: 0.29.1, `~/opt/ord/ord-0.29.1/ord` (sha256 matches the GitHub release digest)
Rust: rustc 1.100.1 via rustup
Machine: Windows 11, WSL2 Ubuntu 24.04.4, 20 logical CPUs with SHA-NI, 15 GB RAM, NVIDIA GeForce RTX 4070 Laptop GPU (driver supports CUDA 13.5)

## Setup

- Done without root: Bitcoin Core, ord, rustup, PQSB clone.
- Blocked on root: `build-essential` (no C compiler, so neither `solver/build.sh` nor the verifier build can run) and `cuda-toolkit-13-3` from NVIDIA's WSL-Ubuntu repository (for the GPU solver).

## Runbook flag check (2026-12-04)

Every flag `STAGE0.md` uses exists in the installed versions:

- `bitcoind`: `-regtest`, `-txindex`, `-fallbackfee`, `-daemon`.
- `ord` 0.29.1: global `--regtest` and `--index-runes`; `server`; `wallet create|receive|inscribe|send|batch|inscriptions`; `wallet send --fee-rate --postage <ADDRESS> <ASSET>`; `wallet inscribe --fee-rate --file`; `wallet batch --fee-rate --batch`.
- PQSB: `p2wsh new FILE [--level] [--network {main,regtest,signet,test}]`; `p2wsh spend FILE --outpoint --amount --to --fee [--funding] [--solver | --python] [--low-fee]`; `p2wsh demo`; `p2wsh rate`.

Not yet confirmed: whether `--postage` accepts `10000sat` without a space. ord's help writes amounts as `DECIMAL UNIT`.

Correction to `STAGE0.md`: `ord server` listens on port 80 by default and `ord wallet` talks to `http://localhost:80`. On regtest run the server with `--address 127.0.0.1 --http-port 8080` and give wallet commands `--server-url http://127.0.0.1:8080`.

## Setup, continued

- `build-essential` (gcc 13.3) and `cuda-toolkit-13-3` (nvcc 13.3.73) installed by Winch.
- `solver/build.sh` built `search` (CUDA), `search_cpu`, `search_shani_cpu` in 65 s; `verifier` built with `cargo build --release` in 14 s.

## E0

command: `tests/run.py`, `tests/pins.py`, `BITCOIN_BIN=... python3 -m qsb2 p2wsh demo --level 64 --real`, `python3 -m qsb2 p2wsh rate`
result:
- `tests/run.py`: 0 failed, 0 skipped (55 s). `tests/pins.py`: 0 failed (30 s).
- demo, level 64: lock of 1,985 bytes; search found the spend in 65,536 tries, under 1 s; spend vsize 1,061; model and consensus library accepted; mempool accepted under default relay rules; mined. The same witness paying 1 sat less was refused by the consensus library.
- rate, GPU solver `search` on the RTX 4070 Laptop: 597,851,795 tries/s. Expected signing time: level 64 and 72 under 1 s, 80 about 6 s, 87 about 7 min, 88 about 26 min, 95 about 28.2 h.
pass/fail: PASS
notes: Level 87 or 88 is practical on this machine (open decision 4 in `DECISIONS.md`). Spend vsize 1,061 to P2WPKH matches `RESEARCH.md`; `pins.py` reports 1,060 to 1,077 vB across levels, 12 more to P2WSH or Taproot.

## Regtest setup

- Own data dir and ports so nothing clashes with PQSB's demo node: `bitcoind -regtest -datadir=~/s0/btc -rpcport=18543 -port=18544 -txindex -fallbackfee=0.0001 -deprecatedrpc=bip125 -daemon`.
- `ord --regtest --index-runes --bitcoin-rpc-url 127.0.0.1:18543 --cookie-file ~/s0/btc/regtest/.cookie --data-dir ~/s0/ord server --address 127.0.0.1 --http-port 8080 --polling-interval 1s`, started with `setsid` so it outlives the `wsl` call.
- Corrections to `STAGE0.md`:
  - **ord 0.29.1 needs `-deprecatedrpc=bip125` on Bitcoin Core 32.1.** Without it `ord wallet batch` fails while waiting for an etching commit: `JSON decode error: missing field bip125-replaceable`. Inscribe and send were not affected. `ord wallet resume` finished the etching after the restart.
  - **ord's `/blockcount` is height + 1.** Use `/blockheight` to wait for the index.
  - **ord's batch file needs `turbo:`** in the etching (`missing field turbo`).
  - `--postage 10000sat` (no space) is accepted.
- All locks at level 64, as the runbook says. Fee 1,100 sat for every spend.

## E1

command: `ord wallet inscribe --fee-rate 1 --file note.txt`; `qsb2 p2wsh new lock1/lock.json --level 64 --network regtest`; `ord wallet send --fee-rate 1 --postage 10000sat <LOCK1> <ID>`
result:
- inscription `7ca5014f0a3baf0df841634d081423f8384c4f12543345e1dbd92f3a23d0a4abi0`
- lock1 `bcrt1ql8kkr8ehf3ynxjfpvam4dw2dyfan5qztacgc759yxt2glm5cxh2q3sujgc`
- ord `/inscription`: address lock1, satpoint `c96907445008b3a6972c8f8dbd071f1e2296ee0c78de9075bfd4e11bd98afdd1:0:0`, value 10,000
pass/fail: PASS

## E2

command: `qsb2 p2wsh spend lock1/lock.json --outpoint c969…fdd1:0 --amount 10000 --to <LOCK2> --fee 1100 --funding lock1/fund.hex`; `testmempoolaccept`; `sendrawtransaction`
result:
- lock2 `bcrt1qmptwaz6ykqak8p69yxgy0dzxgdz0leup4nynymrxx2ua55wq5crqrvqsxk`
- search: 196,608 tries, under 1 s on the GPU; whole `p2wsh spend` command 0.9 s
- PQSB: model accepted, consensus library accepted, relay rules all hold; vsize 1,073 (to P2WSH)
- `testmempoolaccept`: allowed, vsize 1,073
- spend `dadc7ee2160b1c7e7074381ec6da1129cdccd46599130f781bd1b67a77c75808`
- ord: address lock2, satpoint `dadc…5808:0:0`, value 8,900
pass/fail: PASS

## E3

command: same spend from lock2 to a fresh `ord wallet receive` address (Taproot)
result:
- spend `70b77bedfbc344e45881176c80aa2d5260e16db73f9d289d066c745fa1b155a9`, vsize 1,073 (to Taproot), 1.4 s
- ord: wallet address, satpoint `70b7…55a9:0:0`, value 7,800
- `ord wallet inscriptions` lists the inscription again
pass/fail: PASS

## E4

command: `ord wallet batch` with an etching of `RELIQUARYSTAGEZERO` (premine 1,000, divisibility 0); lock3; `ord wallet send --fee-rate 1 --postage 10000sat <LOCK3> 400:RELIQUARYSTAGEZERO`; plain single-output spend of lock3 to a wallet address
result:
- lock3 `bcrt1qgk7e2lxvtrsftmvlpdf3f7xjgc9w8leeja7w7t3ww4ady5vf8cxskgge9u`
- step 3: lock output `54a332ee97d37239f23388ee808aa81b134737a0feb5c2b04c51233955d2e58a:2` holds 400 RELIQUARYSTAGEZERO, value 10,000. Note the lock output was **vout 2**, not 0: the tool must find the lock's output by address, not assume an index.
- step 5: spend `9f74a9ff37fe6fef6c9d7f01b9329b26ba01781999cf47280423cf8232cdea03` has one output (Taproot), no OP_RETURN. Output 0 holds 400 RELIQUARYSTAGEZERO, value 8,900. Wallet total back to 1,000.
pass/fail: PASS. Confirms the "no runestone, single output moves all runes" assumption in `RESEARCH.md`.

## Gate

E1 to E4 pass on regtest, 4 December 2026. Stage 0 gate met.

## E5. Failure cases

### E5.1 Second UTXO to a funded lock

command: lock4 funded with an inscription (10,000 sat); then `ord wallet send --fee-rate 1 <LOCK4> 5000sat`
result:
- Nothing stops the second deposit. The node shows two UTXOs at lock4 (`8951…cfac:0` 10,000 sat with the inscription, `070c…cbfe:0` 5,000 sat). ord shows the second output at the lock address with no inscriptions and gives no warning.
- PQSB spent the first UTXO normally (`67a7a52b88f0a79c61e4e122b7ca9136933ad71e42b23ac5bc1c9fe3d4c05ac2`, vsize 1,073); the inscription arrived at the wallet, offset 0, 8,900 sat.
- The 5,000 sat UTXO stays at lock4. Spending it would be a second spend of the lock (see E5.2), so it is stranded. The second UTXO was not spent, as the runbook says.
pass/fail: as expected. The tool must warn before the first spend when the lock address holds more than one UTXO (SPEC `reliq out` step 2), and should tell users plainly that a lock address is not reusable.

### E5.2 Second spend of a spent lock

command: `qsb2 p2wsh spend lock1/lock.json` again, same outpoint, a different destination
result: refused, exit 1: `this lock already has a spend, <txid>: a second would show more openings`. Nothing written.
How PQSB knows: after it writes a spend, `cmd_p2wsh_spend` stores `spent_by = <txid>` **inside `lock.json`** (`qsb2/cli.py` line 191) and refuses when it is set (line 177). A fresh lock has `spent_by: null`. A hidden flag `--force` (`argparse.SUPPRESS`, lines 463, 482) skips the check.
pass/fail: as expected, with consequences for Reliquary:
- A backup of `lock.json` taken before funding holds `spent_by: null`. Restored after a spend, PQSB would build a second spend without complaint. Our vault state must be the guard, not PQSB.
- After `p2wsh spend`, the decrypted temp `lock.json` has changed. `lock.enc` must be re-encrypted from it before the plaintext is removed.
- Reliquary must never pass `--force`.

### E5.3 Output under 330 sat

command: lock5 funded with 1,500 sat; `p2wsh spend --amount 1500 --fee 1200`
result: refused, exit 1: `the fee leaves too little to pay out` (`p2wsh_build_spend`, `out < 330`). No spend written, `spent_by` stays null, lock5 is still spendable.
pass/fail: as expected.

### E5.4 Inscription not at offset 0

command: a raw deposit with two inputs, a 5,000 sat wallet UTXO first and the inscription's 10,000 sat UTXO second, one output of 14,800 sat to lock6 (signed by the ord wallet in Bitcoin Core)
result:
- ord after the deposit: lock6, satpoint `09e357f6…12a5:0:5000`, value 14,800.
- Spend with fee 1,100 to a wallet address (`32e2e3a032c016d5335bdd66db1f862a4cec3ec789a956f5446582bcaef254d0`): ord shows the inscription at offset 5,000 of a 13,700 sat output.
- Arithmetic: a single-output spend keeps every sat's offset and takes the fee off the end. The inscribed sat survives while `offset < value - fee`. Here it would burn only at a fee of 9,800 sat (about 9.1 sat/vB at 1,073 vB).
pass/fail: as expected. The useful reserve of a lock is `value - offset - 1`, not `value`. `reliq list` should show hops left from that figure, and `reliq in` should prefer deposits with offset 0.

## E6. More than one output, more than one input

Reading (`qsb2/cli.py` `p2wsh_build_spend`, `qsb2/p2wsh_pins.py` `try_tx`/`witness`, `qsb2/solver.py` `job`/`search`, `qsb2/tx.py` `bip143_preimage`):

1. The search works on an arbitrary `Tx`. The solver's job holds the BIP 143 preimages of **input 0** of the whole transaction (`tx.bip143_preimage(0, …)`), which hash all inputs' outpoints, all sequence numbers and all outputs (SIGHASH_ALL). The solver varies only input 0's locktime and sequence number. The one-input, one-output shape is only in `p2wsh_build_spend` and in `PinLock.spend_vsize`, which estimates the size of a single-output spend for the fee check.
2. Two outputs: confirmed on regtest. A scratch script outside this repo that imports PQSB's modules built lock7's spend to `[8,800 sat to a wallet address, OP_RETURN "reliquary e6"]`: search 131,072 tries, 0.8 s on the GPU; model accepted; consensus library accepted; relay rules all hold; vsize 1,096; `testmempoolaccept` allowed; mined as `c140c15b19486ed13f400f259eef9402f55a2def2c4a029e914eced802125b09`. The inscription is at output 0, offset 0.
3. A second input signed after the search: confirmed on regtest. lock8's spend with a 20,000 sat ord-wallet UTXO as input 1, outputs `[8,000, 19,500]`: search 196,608 tries, 1.1 s; then `signrawtransactionwithwallet` signed input 1 (complete, no errors) and left input 0's witness intact; vsize 1,173; `testmempoolaccept` allowed; mined. The second input's outpoint and sequence number and every output must be fixed before the search, because the lock's signature covers them; the second signature must come after the search, because it covers the locktime the search picks.

Consequences:
- Partial rune sends (Stage 3) are feasible: `[destination, change to a new lock, OP_RETURN runestone]` is a transaction PQSB's signer already handles.
- But PQSB's CLI builds only one output, and we call PQSB as a program because its code has no license. Multi-output spends therefore need either a PQSB CLI option (ask Espresso) or a license that lets us import `qsb2`. Add this to the license question in `OUTREACH.md`.
- Sales (Stage 4) can be built: the buyer fixes its input and the outputs, the seller searches and signs, the buyer signs last. The seller's lock signature is still visible to the buyer before broadcast.

## E7. Outsourcing the search

Reading (`qsb2/solver.py` `job`, `qsb2/p2wsh.py` `Lock`):

- A job holds the preimages (public once the spend is broadcast) **and every secret scalar of the lock**: `_limbs(x) for x in lock.s` and the sorted table of `±s_j`. The openings are `DER(r, s_j)` and the commitments are `hash160` of them (`p2wsh.Lock.__init__`), so the job holds the whole hash-based secret: all N openings, where a broadcast spend shows only the h it uses.
- The job does not hold `key`, the lock's ordinary ECDSA key. A classical party holding only the job can run the search for any transaction it likes (as cheaply as the owner) but cannot finish the witness, whose last item is an ECDSA signature by `key`.
- So outsourcing with this job format reduces the lock to its ECDSA key. That key's public half is in the script, revealed by the spend; a quantum attacker who recovers it, together with anyone holding the job, can make a competing spend with no forgery work at all. That is exactly the case PQSB exists to cover.

Answer: signing on a rented GPU with PQSB's job format cannot be a service: the GPU host learns every secret of the hash-based part. A design that sends only partial information (for example only the prefixes of `±s_j` that the strictest position's filter needs, `predicate.near_keys`) might work, but that is new cryptography and needs outside review before anyone relies on it. Not a Stage 4 plan without that review.

On this machine the question matters less: the RTX 4070 signs level 88 in about 26 minutes locally.
