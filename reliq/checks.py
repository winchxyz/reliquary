"""The hard rules, as pure functions that raise Refusal.

Nothing here touches the network or the disk, so every rule has an offline unit test.
Figures come from docs/STAGE0-RESULTS.md.
"""
import math

DUST_SAT = 330            # PQSB refuses an output under 330 sat (E5.3)
# PQSB's tests/pins.py: a spend is 1,060 to 1,077 vB to P2WPKH by level, 12 more to P2WSH or Taproot.
# We price every spend at the upper bound.
SPEND_VSIZE_MAX = 1077 + 12
LEVELS = (64, 72, 80, 87, 88, 95)
NETWORKS = ("regtest", "signet", "testnet", "mainnet")
MIN_FEE_RATE = 1.0        # sat/vB; PQSB and default relay policy refuse less

MAINNET_WARNING = (
    "WARNING: mainnet. Reliquary and PQSB are unaudited, experimental software.\n"
    "A lost lock file or passphrase loses the asset permanently. Use only assets you can afford to lose."
)


class Refusal(Exception):
    """A rule says no. The message says why, in words a user can act on."""


def spend_fee(rate):
    """Fee in sat for one lock spend at `rate` sat/vB, priced at the largest spend size."""
    if rate <= 0:
        raise Refusal(f"fee rate must be positive, got {rate}")
    return math.ceil(rate * SPEND_VSIZE_MAX)


def check_network(network, mainnet_ok):
    if network not in NETWORKS:
        raise Refusal(f"unknown network {network!r}; one of {', '.join(NETWORKS)}")
    if network == "mainnet" and not mainnet_ok:
        raise Refusal("mainnet needs --mainnet-i-understand. " + MAINNET_WARNING)


def check_level(level):
    if level not in LEVELS:
        raise Refusal(f"level must be one of {', '.join(map(str, LEVELS))}, got {level}")


def check_reserve(reserve, rate):
    """The deposit's value must pay at least one spend at `rate` and leave 330 sat."""
    need = spend_fee(rate) + DUST_SAT
    if reserve < need:
        raise Refusal(f"reserve {reserve:,} sat is below one spend at {rate:g} sat/vB plus {DUST_SAT} sat "
                      f"({need:,} sat). Use --reserve {need:,} or more.")


def usable_reserve(value, offset):
    """Sats that can go to fees before the asset's sat would fall into the fee: value - offset - 1 (E5.4)."""
    return value - offset - 1


def hops_left(value, offset, rate):
    """How many more single-output spends this output pays for at `rate`, keeping the asset and >= 330 sat."""
    fee = spend_fee(rate)
    budget = min(usable_reserve(value, offset), value - DUST_SAT)
    return max(0, budget // fee)


def check_asset_survives(value, offset, fee):
    """Rule 3: the output after the fee must be >= 330 sat and still hold the asset's sat."""
    out = value - fee
    if out < DUST_SAT:
        raise Refusal(f"a fee of {fee:,} sat leaves {out:,} sat of {value:,}, under {DUST_SAT}. "
                      f"The spend would not be valid; lower --fee-rate (with --allow-slow) or leave the asset here.")
    if offset >= out:
        raise Refusal(f"a fee of {fee:,} sat would burn the inscribed sat: it sits at offset {offset:,} "
                      f"and the output after the fee is {out:,} sat.")


def check_fee_rate(rate, estimate, allow_slow):
    """rate >= 1 sat/vB always; rate >= next-block estimate unless allow_slow."""
    if rate < MIN_FEE_RATE:
        raise Refusal(f"fee rate {rate:g} sat/vB is under {MIN_FEE_RATE:g}; nodes would not relay the spend.")
    if estimate is not None and rate < estimate and not allow_slow:
        raise Refusal(f"fee rate {rate:g} sat/vB is under the node's next-block estimate {estimate:g}. "
                      "A slow confirmation keeps the spend's secrets public for longer, which lengthens the "
                      "forgery window. Pass --allow-slow to do it anyway.")


def check_can_build_spend(meta):
    """Rule 1. Our meta.json is the one-spend guard, not PQSB's spent_by (E5.2)."""
    state = meta.get("state")
    if meta.get("spend_txid"):
        raise Refusal(f"vault {meta['id']} already has a spend ({meta['spend_txid']}, state {state}). "
                      "A lock is spent once; a second, different spend would reveal more of its secrets.")
    if state != "funded":
        raise Refusal(f"vault {meta['id']} is {state}, not funded; nothing to spend.")


def check_lock_file_unspent(lock_spent_by, meta):
    """The decrypted lock file says it was spent but our vault records no spend: refuse, something is off."""
    if lock_spent_by and not meta.get("spend_txid"):
        raise Refusal(f"the lock file of vault {meta['id']} says it already signed spend {lock_spent_by}, "
                      "but the vault records none. Not building another. Check where that spend came from.")


def check_resume_matches(meta, txid_of_hex, to=None):
    """A spent-pending vault re-broadcasts exactly the recorded spend."""
    if txid_of_hex != meta.get("spend_txid"):
        raise Refusal(f"spend.hex of vault {meta['id']} has txid {txid_of_hex}, the vault records "
                      f"{meta.get('spend_txid')}. Not broadcasting either; investigate.")
    if to is not None and to != meta.get("spend_to") and not (to == "new-lock" and meta.get("spend_to_vault")):
        raise Refusal(f"vault {meta['id']} already has a spend built to {meta.get('spend_to')}; "
                      "it can only be re-broadcast to that destination.")


def check_address_unused(address, utxos, mempool_hit=False):
    """Before a deposit, the lock address must hold nothing (one lock, one deposit)."""
    if utxos or mempool_hit:
        raise Refusal(f"lock address {address} already holds {len(utxos) or 'an unconfirmed'} output(s). "
                      "A lock takes one deposit; not sending another.")


def extra_utxos(utxos, outpoint):
    """UTXOs at a lock address other than the recorded one (stranded after the spend, E5.1)."""
    return [u for u in utxos if f"{u['txid']}:{u['vout']}" != outpoint]


def check_no_force(argv):
    """We never pass PQSB's hidden --force, which skips its own one-spend check."""
    if any(a == "--force" or a.startswith("--force=") for a in argv):
        raise Refusal("refusing to call PQSB with --force")


def check_spend_tx(decoded, outpoint, to_address, expected_value):
    """The transaction PQSB built: one input (our outpoint), one output (to_address, value - fee)."""
    vin = decoded.get("vin", [])
    vout = decoded.get("vout", [])
    txid, n = outpoint.split(":")
    if len(vin) != 1 or vin[0].get("txid") != txid or vin[0].get("vout") != int(n):
        raise Refusal("PQSB's spend does not have exactly one input spending the lock's outpoint")
    if len(vout) != 1:
        raise Refusal(f"PQSB's spend has {len(vout)} outputs, expected 1")
    o = vout[0]
    addr = o.get("scriptPubKey", {}).get("address")
    sats = round(o.get("value", 0) * 100_000_000)
    if addr != to_address:
        raise Refusal("PQSB's spend pays a different address than asked")
    if sats != expected_value:
        raise Refusal(f"PQSB's spend pays {sats:,} sat, expected {expected_value:,}")


def check_destination_not_a_used_lock(to_address, vaults):
    """Never pay into one of our own lock addresses by hand: a used one would strand the output (E5.1), and an
    unused one belongs to a vault that expects its own deposit. Moving to a lock is --to new-lock."""
    for m in vaults:
        if m.get("address") == to_address:
            raise Refusal(f"{to_address} is the lock address of vault {m['id']} ({m.get('state')}). "
                          "A lock takes one deposit, made by reliq itself. Use --to new-lock.")
