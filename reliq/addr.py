"""Segwit addresses (BIP 173 bech32 for v0, BIP 350 bech32m for v1+) and the P2WSH address of a script.

Small and self-contained so the backup check does not depend on PQSB's code.
"""
import hashlib

CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BECH32_CONST = 1
BECH32M_CONST = 0x2BC830A3

# network name -> human-readable part
HRP = {"mainnet": "bc", "testnet": "tb", "signet": "tb", "regtest": "bcrt"}


class AddressError(ValueError):
    pass


def _polymod(values):
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((top >> i) & 1) else 0
    return chk


def _hrp_expand(hrp):
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _create_checksum(hrp, data, const):
    values = _hrp_expand(hrp) + data
    polymod = _polymod(values + [0] * 6) ^ const
    return [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]


def _convertbits(data, frombits, tobits, pad=True):
    acc = 0
    bits = 0
    ret = []
    maxv = (1 << tobits) - 1
    for value in data:
        if value < 0 or (value >> frombits):
            raise AddressError("bad data")
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad:
        if bits:
            ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        raise AddressError("bad padding")
    return ret


def encode_segwit(hrp, witver, program):
    const = BECH32_CONST if witver == 0 else BECH32M_CONST
    data = [witver] + _convertbits(program, 8, 5)
    combined = data + _create_checksum(hrp, data, const)
    return hrp + "1" + "".join(CHARSET[d] for d in combined)


def decode_segwit(addr):
    """Return (hrp, witness version, program bytes). Raise AddressError if it is not a valid segwit address."""
    if any(ord(x) < 33 or ord(x) > 126 for x in addr):
        raise AddressError("bad characters")
    if addr.lower() != addr and addr.upper() != addr:
        raise AddressError("mixed case")
    addr = addr.lower()
    pos = addr.rfind("1")
    if pos < 1 or pos + 7 > len(addr) or len(addr) > 90:
        raise AddressError("bad separator or length")
    hrp = addr[:pos]
    try:
        data = [CHARSET.index(x) for x in addr[pos + 1:]]
    except ValueError:
        raise AddressError("bad characters") from None
    const = _polymod(_hrp_expand(hrp) + data)
    if const not in (BECH32_CONST, BECH32M_CONST):
        raise AddressError("bad checksum")
    data = data[:-6]
    if not data:
        raise AddressError("empty data")
    witver = data[0]
    prog = bytes(_convertbits(data[1:], 5, 8, False))
    if witver > 16 or len(prog) < 2 or len(prog) > 40:
        raise AddressError("bad program")
    if witver == 0 and len(prog) not in (20, 32):
        raise AddressError("bad v0 program length")
    if (witver == 0) != (const == BECH32_CONST):
        raise AddressError("wrong checksum variant for this version")
    return hrp, witver, prog


def p2wsh_address(script_hex, network):
    """The P2WSH address of a witness script given as hex."""
    script = bytes.fromhex(script_hex)
    return encode_segwit(HRP[network], 0, hashlib.sha256(script).digest())


def check_network_address(addr, network):
    """Raise AddressError unless addr is a segwit address of this network. Returns the decoded tuple."""
    hrp, ver, prog = decode_segwit(addr)
    if hrp != HRP[network]:
        raise AddressError(f"address is for another network (prefix {hrp}, expected {HRP[network]})")
    return hrp, ver, prog
