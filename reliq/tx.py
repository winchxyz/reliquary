"""Parse a raw Bitcoin transaction (legacy or segwit serialization) without a node.

Used to check PQSB's spend and to read funding transactions fetched from a public API.
"""
import hashlib

from .addr import HRP, encode_segwit

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
P2PKH_VER = {"mainnet": 0x00, "testnet": 0x6F, "signet": 0x6F, "regtest": 0x6F}
P2SH_VER = {"mainnet": 0x05, "testnet": 0xC4, "signet": 0xC4, "regtest": 0xC4}


class TxError(ValueError):
    pass


def _dsha(b):
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def b58check(payload):
    data = payload + _dsha(payload)[:4]
    n = int.from_bytes(data, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    pad = len(data) - len(data.lstrip(b"\0"))
    return "1" * pad + out


class _Reader:
    def __init__(self, b):
        self.b = b
        self.i = 0

    def take(self, n):
        if self.i + n > len(self.b):
            raise TxError("transaction ends early")
        out = self.b[self.i:self.i + n]
        self.i += n
        return out

    def u32(self):
        return int.from_bytes(self.take(4), "little")

    def u64(self):
        return int.from_bytes(self.take(8), "little")

    def varint(self):
        n = self.take(1)[0]
        if n < 0xFD:
            return n
        return int.from_bytes(self.take({0xFD: 2, 0xFE: 4, 0xFF: 8}[n]), "little")


def script_address(spk, network):
    """Address of a scriptPubKey, or None for scripts without one (OP_RETURN, bare)."""
    if len(spk) >= 4 and spk[0] in (0x00, *range(0x51, 0x61)) and spk[1] == len(spk) - 2 and 2 <= spk[1] <= 40:
        ver = 0 if spk[0] == 0 else spk[0] - 0x50
        return encode_segwit(HRP[network], ver, spk[2:])
    if len(spk) == 25 and spk[:3] == b"\x76\xa9\x14" and spk[23:] == b"\x88\xac":
        return b58check(bytes([P2PKH_VER[network]]) + spk[3:23])
    if len(spk) == 23 and spk[:2] == b"\xa9\x14" and spk[22] == 0x87:
        return b58check(bytes([P2SH_VER[network]]) + spk[2:22])
    return None


def parse(raw_hex, network):
    """{txid, vin: [{txid, vout}], vout: [{n, sats, address, script}]}"""
    try:
        b = bytes.fromhex(raw_hex.strip())
    except ValueError:
        raise TxError("not hex") from None
    r = _Reader(b)
    version = r.take(4)
    segwit = False
    if b[4:6] == b"\x00\x01":
        r.take(2)
        segwit = True
    start_ins = r.i
    vin = []
    for _ in range(r.varint()):
        prev = r.take(32)[::-1].hex()
        n = r.u32()
        r.take(r.varint())                       # scriptSig
        r.u32()                                  # sequence
        vin.append({"txid": prev, "vout": n})
    vout = []
    for n in range(r.varint()):
        sats = r.u64()
        spk = r.take(r.varint())
        vout.append({"n": n, "sats": sats, "address": script_address(spk, network), "script": spk.hex()})
    end_outs = r.i
    if segwit:
        for _ in vin:
            for _ in range(r.varint()):
                r.take(r.varint())
    locktime = r.take(4)
    if r.i != len(b):
        raise TxError("trailing bytes after the transaction")
    if not vin or not vout:
        raise TxError("a transaction needs inputs and outputs")
    stripped = version + b[start_ins:end_outs] + locktime
    return {"txid": _dsha(stripped)[::-1].hex(), "vin": vin, "vout": vout}
