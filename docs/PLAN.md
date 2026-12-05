# Plan: MVP to product

Five stages. Each ends at a gate that can be checked. The next stage does not start until the gate is met. Durations are estimates for one developer, counted from the start day.

| Stage | When | What ships | Gate |
|---|---|---|---|
| 0. Proof | Day 1 | Inscription and rune through a lock on regtest | ord shows the asset at the right place after every step |
| 1. MVP | Days 2–4 | `reliq in`, `out`, `list`; encrypted secrets; mainnet with cheap assets | 10 mainnet round trips without loss; an outsider repeats one from the README |
| 2. Interface | Week 2 | Local page; browser-wallet deposits; public explorer of locked assets | A person who does not use a terminal completes a round trip unaided |
| 3. Tokens and collections | Weeks 3–4 | BRC-20, Alkanes, partial rune sends, batch moves, next-lock announcements | One small collection moved in full, together with its team |
| 4. Product | Month 2 | Audit, wallet and indexer integrations, GPU signing if possible, sale format | Audit report published; first sale out of a lock |

## Stage 0. Proof on regtest

See `STAGE0.md`.

## Stage 1. MVP

See `SPEC-MVP.md`.

Two "firsts" are available along the way if nobody takes them sooner: the first public lock-to-lock transfer of an inscription, and the first rune held in a lock. Check before claiming either.

## Stage 2. Interface

- A local page that runs the same commands. Xverse or UniSat signs the deposit; the spend is computed on the user's machine.
- A public explorer listing assets held in PQSB locks. Espresso's scanner (`python3 -m qsb2 scan`) finds PQSB transactions; we add what asset sits in each.
- Level picker that shows the expected signing time on the user's hardware.
- A public-API fallback for verification when the user has no ord server.

## Stage 3. Tokens and collections

- **BRC-20** with one transfer inscription for the whole balance. First confirm indexers accept a P2WSH sender.
- **Alkanes** after reading the protocol properly.
- **Partial rune sends**: spends with several outputs. Depends on Stage 0 experiment E6.
- **Batch moves**: hundreds of locks from one set of secrets. Deriving lock secrets from a seed is our own design and needs outside review before anyone relies on it.
- **Next-lock announcement**: a record that tells a sender the owner's current lock address, since every lock is used once. This is the first piece that is a protocol of our own. Write it up as a short spec before coding.

Do not start this stage without at least one collection that wants it.

## Stage 4. Product

- **Audit** of our code and secret handling. The PQSB scheme itself is Espresso's to audit; until it is, no expensive assets.
- **Integrations**: wallets and indexers show assets held in locks.
- **GPU signing** for levels 87–88, only if Stage 0 experiment E7 shows it can be done without handing over secrets.
- **Sale format**: selling an asset straight out of a lock. The signature covers the whole transaction, so buyer and seller can settle in one transaction, but the seller's signature is visible to the buyer before confirmation; this needs a higher level and a careful protocol. The marketplace builds on this.

## Money

The core stays open and free. Candidates for revenue: a small fee in the hosted interface, paid batch moves for collections, GPU signing, marketplace fees. None has proven demand yet. Take no money before the audit.

## Risks

| Risk | Why it is real | Response |
|---|---|---|
| A flaw in PQSB | No audit; forgery bounds rest on the authors' arguments | Cheap assets only until audited; warning on every move |
| Lost secrets | A lock file cannot be recovered | Encrypted copy, verified before funding |
| Slow confirmation | The forgery window stays open until the block | Next-block fee by default; higher level for valuable assets |
| Reserve too small | The spend cannot add an input | 10,000 sat default; show hops left; receiver can bump with a child transaction |
| Asset not visible in wallets | Wallets do not know about locks | Our explorer and `reliq list --check` |
| Demand fades | The cryptographic finding behind this week's news is not public | Short stages; Stage 3 needs a real collection |
| Someone ships first | ZK_shark in January; Espresso's Bunker Mode | Open code, speed, offer to work together |
| A soft fork makes locks unnecessary | Bitcoin developers have made post-quantum signatures their top priority | Moving assets into a new address type will still need a tool; the core carries over |
| A user loses an asset through our code | The tool moves other people's valuables | No custody of secrets, conservative defaults, audit in Stage 4 |
| No license on Espresso's code | Their repository has no license file | See `DECISIONS.md` |
